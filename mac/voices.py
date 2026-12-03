"""Speaker diarization and incremental voiceprint learning (optional `--speakers` feature).

Sortformer splits a clip into speaker turns; each turn and each Sortformer cluster gets a
WeSpeaker voiceprint. Every line is scored against named people; confident matches use
their name and uncertain lines fall back to an unnamed "Voice N" group. A line that has its
own voiceprint keeps a name only if that voiceprint resembles the person too, and naming a
"Voice N" group teaches the person without naming the group's other lines. Background (TV or
room) is not one voice, so a group marked as Background keeps that label.

Checked lines are ground truth: once a person has TRUST_CHECKED checked lines, only checked
lines vote, preventing a misnamed cluster from drifting. Every correction relabels all
unchecked lines and rewrites affected daily journal files.

`lines.json` holds each clip's lines and `prints.f32` holds the voiceprints, one row each;
a line or cluster refers to its voiceprint by row number. Rows are only ever added, so the
undo copy of `lines.json` stays valid.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import Counter
from pathlib import Path

import numpy as np

import children
import config
import journal

RATE = 16000
BACKGROUND = "Background"
NAME_MATCH = 0.35
NAME_MARGIN = 0.08
OWN_MATCH = 0.2
VOICE_MATCH = 0.5
MIN_PRINT_SECONDS = 1.5
MIN_LINE_SECONDS = 1.0
TRUST_CHECKED = 5
SURE_MARGIN = 0.15
TIDY_PER_DAY = 3
TOP = 5
VOICE_PRINTS = 10
UNKNOWN = re.compile(r"^Voice \d+$")
# Non-call Mac audio clips (e.g. 143000-chrome.opus, 143000-mac.opus) exclude the wearer as a speaker.
MAC_ONLY = re.compile(r"\d{6}-(?!call(?:-\d+)?\.opus$)[a-z][a-z0-9]*(?:-\d+)?\.opus$")
FROM_MAC = re.compile(r"\d{6}-[a-z][a-z0-9]*(?:-\d+)?\.opus$")

PRINTS_MAGIC = b"PVP1"

_models: dict = {}
_extractor_lock = threading.Lock()
_display_lock = threading.Lock()
_display: tuple | None = None
_prints_lock = threading.Lock()
_prints: tuple | None = None


def _store_path() -> Path:
    return config.VOICES_DIR / "voices.json"


def _lines_path() -> Path:
    return config.VOICES_DIR / "lines.json"


def _prints_path() -> Path:
    return config.VOICES_DIR / "prints.f32"


def _undo_dir() -> Path:
    return config.VOICES_DIR / "undo"


def available() -> bool:
    return (
        config.SORTFORMER_MODEL.exists()
        and config.EMBEDDING_MODEL.exists()
        and config.TRANSCRIBE_CLI.exists()
    )


def locked():
    """Shared lock across the sync pipeline, speaker edits, and journal rewrites."""
    return journal.locked()


def _extractor():
    import sherpa_onnx as so
    if "extractor" not in _models:
        _models["extractor"] = so.SpeakerEmbeddingExtractor(
            so.SpeakerEmbeddingExtractorConfig(model=str(config.EMBEDDING_MODEL), num_threads=8)
        )
    return _models["extractor"]


def voiceprint(audio) -> list[float]:
    with _extractor_lock:
        ext = _extractor()
        stream = ext.create_stream()
        stream.accept_waveform(RATE, audio[: RATE * 60])
        stream.input_finished()
        v = np.array(ext.compute(stream), dtype=np.float32)
    norm = float(np.linalg.norm(v))
    if norm:
        v = v / norm
    return [round(float(x), 5) for x in v]


def _read(path: Path, empty):
    return json.loads(path.read_text()) if path.exists() else empty


def _write(path: Path, data) -> None:
    journal.atomic_write(path, json.dumps(data))


def load_store() -> dict:
    store = _read(_store_path(), {})
    for key, empty in (
        ("next", 1),
        ("people", {}),
        ("voices", {}),
        ("aliases", {}),
        ("checks", []),
        ("channel", {"sum": None, "count": 0}),
    ):
        store.setdefault(key, empty)
    for name, entry in list(store["people"].items()):
        if isinstance(entry, list):
            store["people"][name] = {"seed": entry, "checked": []}
    return store


def load_lines() -> dict:
    all_lines = _read(_lines_path(), {})
    if _prints_inside(all_lines):
        with locked():
            _move_prints_out([_lines_path(), _undo_dir() / _lines_path().name])
            all_lines = _read(_lines_path(), {})
    return all_lines


def prepare() -> None:
    """Convert a lines file written by an earlier version before anything else reads it."""
    load_lines()


def _prints_inside(all_lines: dict) -> bool:
    """Whether the voiceprints are still written out inside the lines, as earlier versions stored them."""
    for clip in all_lines.values():
        for held in [*clip["clusters"].values(), *(line.get("print") for line in clip["lines"])]:
            if held is not None:
                return isinstance(held, list)
    return False


def _move_prints_out(paths: list[Path]) -> None:
    """Rewrite lines files so they refer to rows of the print file. Call inside `locked()`.

    A voiceprint already in the print file keeps its row, so converting twice adds nothing.
    """
    rows: dict[bytes, int] | None = None
    for path in paths:
        all_lines = _read(path, {})
        if not _prints_inside(all_lines):
            continue
        if rows is None:
            rows = {row.tobytes(): i for i, row in enumerate(_print_rows())}
        fresh: dict[bytes, list[float]] = {}

        def key(print_: list[float]) -> bytes:
            packed = np.asarray(print_, dtype="<f4").tobytes()
            if packed not in rows:
                fresh.setdefault(packed, print_)
            return packed

        for clip in all_lines.values():
            clip["clusters"] = {c: key(p) for c, p in clip["clusters"].items()}
            for line in clip["lines"]:
                if line.get("print") is not None:
                    line["print"] = key(line["print"])
        rows.update(zip(fresh, _keep_prints(list(fresh.values()))))
        for clip in all_lines.values():
            clip["clusters"] = {c: rows[k] for c, k in clip["clusters"].items()}
            for line in clip["lines"]:
                if line.get("print") is not None:
                    line["print"] = rows[line["print"]]
        _write(path, all_lines)


def _print_rows() -> np.ndarray:
    """Every stored voiceprint, one row each. Shared between callers, so they must not alter it."""
    global _prints
    path = _prints_path()
    with _prints_lock:
        try:
            stat = path.stat()
        except OSError:
            return np.zeros((0, 0), dtype=np.float32)
        version = str(path), stat.st_mtime_ns, stat.st_size
        if _prints is None or _prints[0] != version:
            with path.open("rb") as f:
                size = _print_size(f.read(len(PRINTS_MAGIC) + 4))
                values = np.fromfile(f, dtype="<f4")
            _prints = (version, values[: len(values) // size * size].reshape(-1, size))
        return _prints[1]


def _print_size(head: bytes) -> int:
    if head[: len(PRINTS_MAGIC)] != PRINTS_MAGIC:
        raise ValueError("the voiceprint file cannot be read")
    return int.from_bytes(head[len(PRINTS_MAGIC):], "little")


def _keep_prints(prints: list[list[float]]) -> list[int]:
    """Add voiceprints to the print file and return their row numbers. Call inside `locked()`."""
    if not prints:
        return []
    path = _prints_path()
    size = len(prints[0])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PRINTS_MAGIC + size.to_bytes(4, "little"))
    with path.open("r+b") as f:
        head = f.read(len(PRINTS_MAGIC) + 4)
        if _print_size(head) != size:
            raise ValueError("the stored voiceprints come from a different voice model")
        first = (f.seek(0, os.SEEK_END) - len(head)) // (4 * size)
        f.seek(len(head) + first * 4 * size)
        f.truncate()
        f.write(np.asarray(prints, dtype="<f4").tobytes())
    return list(range(first, first + len(prints)))


def _print(row: int | None) -> list[float] | None:
    """A stored voiceprint as the numbers it was saved from."""
    rows = _print_rows()
    if row is None or not 0 <= row < len(rows):
        return None
    return [round(float(x), 5) for x in rows[row]]


def _voice_of(clip: dict, line: dict) -> list[float] | None:
    """The line's own voiceprint, or failing that its cluster's."""
    row = line.get("print")
    return _print(clip["clusters"].get(line["cluster"]) if row is None else row)


def _lines_version() -> tuple | None:
    path = _lines_path()
    try:
        stat = path.stat()
    except OSError:
        return None
    return str(path), stat.st_mtime_ns, stat.st_size


def _for_display(all_lines: dict) -> dict:
    return {
        rel: {"lines": [{k: v for k, v in line.items() if k != "print"} for line in clip["lines"]]}
        for rel, clip in all_lines.items()
    }


def display_lines() -> dict:
    """Every clip's lines without their voiceprints, for anything that only shows them.

    Held in memory until `lines.json` changes: the voiceprints make that file take seconds to
    parse on a long archive. The result is shared between requests, so callers must not alter it.
    """
    global _display
    with _display_lock:
        version = _lines_version()
        if _display is None or _display[0] != version:
            _display = (version, _for_display(load_lines()))
        return _display[1]


def _save_lines(all_lines: dict) -> None:
    """Write `lines.json` and refresh the display copy from what was written. Call inside `locked()`."""
    global _display
    _write(_lines_path(), all_lines)
    with _display_lock:
        _display = (_lines_version(), _for_display(all_lines))


def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _channel_mean(store):
    ch = store["channel"]
    if not ch["count"] or not ch["sum"]:
        return None
    return np.asarray(ch["sum"], dtype=np.float32) / ch["count"]


def _centered(v, mean):
    """Subtract the Pendant's average voiceprint so microphone/room coloration drops out."""
    v = np.asarray(v, dtype=np.float32)
    return _unit(v - mean if mean is not None else v)


def _matrix(prints, mean):
    return np.stack([_centered(p, mean) for p in prints])


def _top_mean_dot(mat, v, k: int) -> float:
    return float(np.mean(np.sort(mat @ v)[::-1][:k]))


def _top_means(scores: np.ndarray, k: int) -> np.ndarray:
    """`_top_mean_dot` for many voiceprints at once: the mean of each row's k highest scores."""
    if scores.shape[1] > k:
        scores = np.partition(scores, scores.shape[1] - k, axis=1)[:, -k:]
    return scores.mean(axis=1)


def _centered_rows(rows: np.ndarray, mean) -> np.ndarray:
    """`_centered` for many voiceprints at once."""
    rows = rows - mean if mean is not None else rows.astype(np.float32)
    norms = np.linalg.norm(rows, axis=1, keepdims=True)
    return np.divide(rows, norms, out=rows, where=norms > 0)


def _classes(store, mean) -> dict:
    out = {}
    for name, e in store["people"].items():
        prints = e["checked"] if len(e["checked"]) >= TRUST_CHECKED else e["seed"] + e["checked"]
        if prints:
            out[name] = _matrix(prints, mean)
    return out


def _voice_for(store, clip, line, mean) -> str:
    """Assign an unnamed 'Voice N' group to a Sortformer cluster without letting groups drift."""
    cprint = _print(clip["clusters"][line["cluster"]])
    v = _centered(cprint, mean)
    best = max(
        ((_top_mean_dot(_matrix(e["prints"], mean), v, 3), n) for n, e in store["voices"].items()),
        default=(-1.0, None),
    )
    if best[1] and best[0] >= VOICE_MATCH:
        e = store["voices"][best[1]]
        if len(e["prints"]) < VOICE_PRINTS:
            e["prints"].append(cprint)
        return best[1]
    name = f"Voice {store['next']}"
    store["next"] += 1
    store["voices"][name] = {"prints": [cprint]}
    return name


def _name_lines(store: dict, clips, mean) -> None:
    """Name every unchecked line of `clips`, given as (audio path, clip) pairs.

    A line takes the name of the person its voice matches by a clear margin, as long as its own
    voiceprint resembles that person too; otherwise it falls back to its cluster's "Voice N" group.
    The wearer is left out for Mac audio that is not a call, so podcasts and videos are not named You.
    """
    todo = [(rel, clip, line) for rel, clip in clips for line in clip["lines"] if not line.get("checked")]
    classes = _classes(store, mean)
    # Sorting (score, name) pairs gave a tie to the later name; argmax gives it to the first column.
    names = sorted(classes, reverse=True)
    prints = _print_rows()

    def rows_of(held) -> np.ndarray:
        rows = np.array([-1 if row is None else row for row in held], dtype=np.int64)
        rows[rows >= len(prints)] = -1
        return rows

    own = rows_of(line.get("print") for _, _, line in todo)
    cluster = rows_of(clip["clusters"].get(line["cluster"]) for _, clip, line in todo)
    used = np.unique(np.concatenate([own[own >= 0], cluster[cluster >= 0]]))

    allowed = np.ones((len(todo), len(names)), dtype=bool)
    allowed[(own < 0) & (cluster < 0)] = False
    wearer = me(store)
    if wearer in classes:
        allowed[[bool(MAC_ONLY.search(rel)) for rel, _, _ in todo], names.index(wearer)] = False
    scores = np.full(allowed.shape, -np.inf, dtype=np.float32)
    own_scores = np.zeros(allowed.shape, dtype=np.float32)
    if len(used):
        centered = _centered_rows(prints[used], mean)

        def vectors_of(rows: np.ndarray) -> np.ndarray:
            out = np.zeros((len(rows), centered.shape[1]), dtype=np.float32)
            out[rows >= 0] = centered[np.searchsorted(used, rows[rows >= 0])]
            return out

        own_vectors = vectors_of(own)
        vectors = own_vectors + vectors_of(cluster)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        np.divide(vectors, norms, out=vectors, where=norms > 0)
        for column, name in enumerate(names):
            scores[:, column] = _top_means(vectors @ classes[name].T, TOP)
            own_scores[:, column] = _top_means(own_vectors @ classes[name].T, TOP)
    scores[~allowed] = -np.inf
    best = scores.argmax(axis=1).tolist() if names else [0] * len(todo)
    ranked = np.sort(scores, axis=1).tolist()
    candidates = allowed.sum(axis=1).tolist()
    own_fits = ((own < 0)[:, None] | (own_scores >= OWN_MATCH)).tolist()

    for i, (_, clip, line) in enumerate(todo):
        name, top, margin = None, -1.0, 0.0
        if candidates[i]:
            top = ranked[i][-1]
            margin = top - (ranked[i][-2] if candidates[i] > 1 else -1.0)
            if top >= NAME_MATCH and margin >= NAME_MARGIN:
                name = names[best[i]]
        line["score"], line["margin"] = round(top, 3), round(margin, 3)
        if name and own_fits[i][best[i]]:
            line["name"] = name
            continue
        voice = clip["voices"].get(line["cluster"])
        if not voice:
            voice = clip["voices"][line["cluster"]] = _voice_for(store, clip, line, mean)
        line["name"] = BACKGROUND if store["aliases"].get(voice) == BACKGROUND else voice


def body(clip: dict) -> str:
    joined: list[list[str]] = []
    for line in clip["lines"]:
        if not line["text"]:
            continue
        if joined and joined[-1][0] == line["name"]:
            joined[-1][1] += " " + line["text"]
        else:
            joined.append([line["name"], line["text"]])
    return "\n".join(f"**{name}:** {text}" for name, text in joined)


def _turns(wav: Path) -> list[tuple[float, float, str]]:
    """Speaker turns from NVIDIA Sortformer (up to 4 speakers), merging short same-speaker gaps."""
    run = children.run([config.TRANSCRIBE_CLI, "-q", "-m", config.SORTFORMER_MODEL, wav], timeout=600)
    found = sorted(
        (float(a), float(b), spk)
        for a, b, spk in re.findall(r"\[\s*([\d.]+) ->\s*([\d.]+)\] (S\d+)", run.stdout)
    )
    out: list[tuple[float, float, str]] = []
    for start, end, speaker in found:
        if out and out[-1][2] == speaker and start - out[-1][1] < 1.0:
            out[-1] = (out[-1][0], end, speaker)
        else:
            out.append((start, end, speaker))
    return out


def _cut(audio, start: float, end: float, pad: float = 0.2):
    return audio[max(0, int((start - pad) * RATE)): int((end + pad) * RATE)]


def label_clip(wav: Path, whole_text: str, transcribe_files, heard_words, audio_rel: str) -> str:
    """Return the clip's transcript prefixed with **Speaker:** turns."""
    import soundfile as sf

    audio, _ = sf.read(str(wav), dtype="float32")
    turns = _turns(wav)
    clusters: dict[str, list[tuple[float, float]]] = {}
    for s, e, c in turns:
        clusters.setdefault(c, []).append((s, e))
    printable = {
        c: spans for c, spans in clusters.items()
        if sum(e - s for s, e in spans) >= MIN_PRINT_SECONDS
    }
    short = not printable
    if short:
        spans = [(s, e) for s, e, _ in turns]
        if sum(e - s for s, e in spans) < 0.5:
            spans = [(0.0, len(audio) / RATE)]
        printable = {"S1": spans}
    cprints = {
        c: voiceprint(np.concatenate([audio[int(s * RATE): int(e * RATE)] for s, e in spans]))
        for c, spans in printable.items()
    }

    def home(c: str, start: float) -> str:
        if c in printable:
            return c
        return min(printable, key=lambda k: min(abs(start - s) for s, _ in printable[k]))

    lines = []
    if len(printable) > 1:
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, (s, e, _) in enumerate(turns):
                p = Path(tmp) / f"{i:03d}.wav"
                sf.write(str(p), _cut(audio, s, e), RATE)
                paths.append(p)
            texts = transcribe_files(paths)
        lines = [
            {
                "start": round(s, 2),
                "end": round(e, 2),
                "cluster": home(c, s),
                "text": t,
                "print": voiceprint(_cut(audio, s, e, 0)) if e - s >= MIN_LINE_SECONDS else None,
            }
            for (s, e, c), t in zip(turns, texts)
            if heard_words(t)
        ]
    if not lines:
        main = max(printable, key=lambda c: sum(e - s for s, e in printable[c]))
        spans = sorted(sp for c in printable.values() for sp in c)
        lines = [{
            "start": round(spans[0][0], 2),
            "end": round(spans[-1][1], 2),
            "cluster": main,
            "text": whole_text,
            "print": None,
        }]
    clip = {"clusters": cprints, "voices": {}, "lines": lines}

    with locked():
        store, all_lines = load_store(), load_lines()
        ch = store["channel"]
        for p in ([] if short or FROM_MAC.search(audio_rel) else cprints.values()):
            if ch["count"] < 500:
                ch["sum"] = (np.array(ch["sum"]) + p).tolist() if ch["sum"] else list(p)
                ch["count"] += 1
        rows = iter(_keep_prints([*cprints.values(), *(line["print"] for line in lines if line["print"])]))
        clip["clusters"] = {c: next(rows) for c in cprints}
        for line in lines:
            if line["print"]:
                line["print"] = next(rows)
        _name_lines(store, [(audio_rel, clip)], _channel_mean(store))
        all_lines[audio_rel] = clip
        _write(_store_path(), store)
        _save_lines(all_lines)
    return body(clip)


def _relabel(store: dict, all_lines: dict, answered: str | None = None) -> int:
    before = {rel: body(clip) for rel, clip in all_lines.items()}
    _name_lines(store, all_lines.items(), _channel_mean(store))
    changed = {rel: text for rel, clip in all_lines.items() if (text := body(clip)) != before[rel]}
    if answered:
        changed[answered] = body(all_lines[answered])
    _write(_store_path(), store)
    _save_lines(all_lines)
    journal.rewrite_entries(changed)
    return len(changed)


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or UNKNOWN.match(name):
        raise ValueError("pick a real name")
    return name


def _snapshot() -> None:
    """Keep the previous store/lines snapshot for one-step undo. Call inside `locked()`."""
    undo_dir = _undo_dir()
    undo_dir.mkdir(parents=True, exist_ok=True)
    for f in (_store_path(), _lines_path()):
        if f.exists():
            shutil.copyfile(f, undo_dir / f.name)


def undo() -> dict:
    with locked():
        undo_dir = _undo_dir()
        if not (undo_dir / _lines_path().name).exists():
            raise ValueError("nothing to undo")
        for f in (_store_path(), _lines_path()):
            src = undo_dir / f.name
            if src.exists():
                tmp = f.with_suffix(".tmp")
                shutil.copyfile(src, tmp)
                tmp.replace(f)
        shutil.rmtree(undo_dir)
        all_lines = load_lines()
        journal.rewrite_entries({rel: body(clip) for rel, clip in all_lines.items()})
    return {"undone": True}


def _teach(store: dict, clip: dict, audio_rel: str, index: int, name: str) -> None:
    line = clip["lines"][index]
    print_ = _voice_of(clip, line)
    if not print_:
        raise ValueError("this line has no voiceprint to learn from")
    auto = line["name"]
    if line.get("checked"):
        earlier = next(
            (c for c in reversed(store["checks"]) if c.get("audio") == audio_rel and c.get("i") == index),
            None,
        )
        if earlier:
            store["checks"].remove(earlier)
            auto = earlier["auto"]
        person = store["people"].get(line["name"])
        if person and print_ in person["checked"]:
            person["checked"].remove(print_)
    store["checks"].append({"auto": auto, "answer": name, "audio": audio_rel, "i": index})
    line.update(name=name, checked=True)
    store["people"].setdefault(name, {"seed": [], "checked": []})["checked"].append(print_)


def check_lines(audio_rel: str, indices: list[int], name: str) -> dict:
    """Record confirmed speaker labels for lines in one clip and relabel unchecked lines."""
    skip = name == "skip"
    name = name if skip else _clean_name(name)
    with locked():
        store, all_lines = load_store(), load_lines()
        clip = all_lines[audio_rel]
        if skip:
            for i in indices:
                clip["lines"][int(i)]["skipped"] = True
            _save_lines(all_lines)
            return {"changed": 0}
        _snapshot()
        for i in indices:
            _teach(store, clip, audio_rel, int(i), name)
        changed = _relabel(store, all_lines, audio_rel) - 1
        return {"changed": changed}


def assign_recording(audio_rel: str, name: str) -> dict:
    """Assign an entire recording to one speaker (or Background), using up to 4 longest lines to teach."""
    name = _clean_name(name)
    with locked():
        store, all_lines = load_store(), load_lines()
        clip = all_lines[audio_rel]
        _snapshot()
        counted = Counter(l["name"] for l in clip["lines"])
        person = store["people"].setdefault(name, {"seed": [], "checked": []})
        longest = sorted(clip["lines"], key=lambda l: l["start"] - l["end"])[:4]
        for line in longest:
            print_ = _voice_of(clip, line)
            if print_ and print_ not in person["checked"]:
                person["checked"].append(print_)
        for line in clip["lines"]:
            line.update(name=name, checked=True)
        store["checks"].append({
            "auto": counted.most_common(1)[0][0] if counted else name,
            "answer": name,
            "audio": audio_rel,
            "whole": True,
        })
        changed = _relabel(store, all_lines, audio_rel) - 1
    return {"changed": changed}


def assign_range(audio_rel: str, start: float, end: float, name: str, transcribe_files) -> list[dict]:
    """Split/trim overlapping lines around a user-selected waveform range and re-transcribe the pieces.

    The pieces are transcribed before the shared lock is taken, so a sync is not held up meanwhile.
    """
    import soundfile as sf

    name = _clean_name(name)
    start, end = round(max(0.0, start), 2), round(end, 2)
    if end - start < 0.3:
        raise ValueError("select at least a third of a second")
    audio_path = config.resolve_audio(audio_rel)
    if not audio_path:
        raise ValueError("recording not found")
    heard = load_lines().get(audio_rel)
    if not heard:
        raise ValueError("this recording has no speaker data yet")
    overlap: dict[tuple, float] = {}
    pieces, redo = [], []
    for line in heard["lines"]:
        cut = min(line["end"], end) - max(line["start"], start)
        if cut <= 0:
            pieces.append(line)
            continue
        overlap[(line["cluster"], line["name"])] = overlap.get((line["cluster"], line["name"]), 0) + cut
        for s, e in ((line["start"], start), (end, line["end"])):
            if e - s >= 0.4:
                part = {**line, "start": s, "end": e, "print": None}
                pieces.append(part)
                redo.append(part)
    if overlap:
        (cluster, before), _ = max(overlap.items(), key=lambda x: x[1])
    else:
        cluster, before = next(iter(heard["clusters"]), None), None
    new = {"start": start, "end": end, "cluster": cluster, "name": name, "checked": True, "print": None}
    pieces.append(new)
    redo.append(new)

    prints: dict[int, list[float]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "all.wav"
        subprocess.run(
            [config.FFMPEG, "-loglevel", "quiet", "-y", "-i", str(audio_path), "-ar", str(RATE), "-ac", "1", str(wav)],
            capture_output=True,
        )
        audio, _ = sf.read(str(wav), dtype="float32")
        paths = []
        for i, line in enumerate(redo):
            p = Path(tmp) / f"{i:03d}.wav"
            sf.write(str(p), _cut(audio, line["start"], line["end"], 0.1), RATE)
            paths.append(p)
        for line, text in zip(redo, transcribe_files(paths)):
            line["text"] = text
            if line["end"] - line["start"] >= MIN_LINE_SECONDS:
                prints[id(line)] = voiceprint(_cut(audio, line["start"], line["end"], 0))

    with locked():
        store, all_lines = load_store(), load_lines()
        clip = all_lines.get(audio_rel)
        if not clip or clip["lines"] != heard["lines"]:
            raise ValueError("this recording changed in the meantime; select the range again")
        _snapshot()
        for line, row in zip((l for l in redo if id(l) in prints), _keep_prints(list(prints.values()))):
            line["print"] = row
        redo_ids = {id(r) for r in redo}
        clip["lines"] = sorted(
            (l for l in pieces if l is new or id(l) not in redo_ids or l["text"]),
            key=lambda l: l["start"],
        )
        if id(new) in prints:
            store["people"].setdefault(name, {"seed": [], "checked": []})["checked"].append(prints[id(new)])
        store["checks"].append({
            "auto": before or name,
            "answer": name,
            "audio": audio_rel,
            "range": [start, end],
        })
        _relabel(store, all_lines, audio_rel)
        return clip_lines(audio_rel, all_lines, store) or []


def name_voice(voice: str, name: str, heard: tuple[str, int] | None = None) -> dict:
    """Say who an unnamed 'Voice N' group is, given the line (`heard`) that was listened to.

    The group's voiceprints stand in for the person until checked lines take over, and the line
    listened to counts as checked. The group's other lines are named only by their own match,
    except that a group marked as Background is Background throughout.
    """
    name = _clean_name(name)
    with locked():
        store, all_lines = load_store(), load_lines()
        entry = store["voices"][voice]
        _snapshot()
        store["aliases"][voice] = name
        person = store["people"].setdefault(name, {"seed": [], "checked": []})
        person["seed"] = person["seed"] + entry["prints"]
        answered = None
        if heard:
            audio_rel, index = heard[0], int(heard[1])
            lines = all_lines.get(audio_rel, {}).get("lines", [])
            if 0 <= index < len(lines) and lines[index]["name"] == voice:
                _teach(store, all_lines[audio_rel], audio_rel, index, name)
                answered = audio_rel
        changed = _relabel(store, all_lines, answered)
    return {"name": name, "changed": changed}


def relabel_all() -> dict:
    """Name every unchecked line again under the current rules; one undo step restores the previous names."""
    with locked():
        store, all_lines = load_store(), load_lines()
        _snapshot()
        return {"changed": _relabel(store, all_lines)}


def set_me(name: str | None) -> dict:
    """Set (or clear) which named person is the Pendant wearer ('You' in the UI)."""
    cleaned = _clean_name(name) if name else None
    if cleaned == BACKGROUND:
        raise ValueError("pick a real name")
    with locked():
        store = load_store()
        store["me"] = cleaned
        _write(_store_path(), store)
    return {"me": cleaned}


def _sure(store: dict, line: dict) -> bool:
    return bool(line.get("checked")) or (line["name"] in store["people"] and line.get("margin", 0) >= SURE_MARGIN)


def clip_lines(audio_rel: str, all_lines=None, store=None) -> list[dict] | None:
    clip = (all_lines if all_lines is not None else display_lines()).get(audio_rel)
    if not clip:
        return None
    store = store or load_store()
    return [
        {
            "i": i,
            "name": l["name"],
            "text": l["text"],
            "start": l["start"],
            "end": l["end"],
            "checked": bool(l.get("checked")),
            "sure": _sure(store, l),
            "unnamed": l["name"] in store["voices"],
        }
        for i, l in enumerate(clip["lines"])
    ]


def me(store=None) -> str | None:
    store = store or load_store()
    return store.get("me") or os.environ.get("PENDANT_ME") or None


def cast(store=None, all_lines=None) -> list[str]:
    """Wearer first (if set), then people heard most; Background is excluded."""
    store = store or load_store()
    all_lines = all_lines if all_lines is not None else display_lines()
    wearer = me(store)
    heard = Counter(l["name"] for c in all_lines.values() for l in c["lines"] if l["name"] in store["people"])
    others = [n for n, _ in heard.most_common() if n not in (wearer, BACKGROUND)]
    others += sorted(n for n in store["people"] if n not in others and n not in (wearer, BACKGROUND))
    return ([wearer] if wearer and wearer in store["people"] else []) + others


def teach_candidates(name: str, offset: int = 0, n: int = 6) -> list[dict]:
    """Clips likely spoken by `name`, one per recording, highest confidence first."""
    all_lines = display_lines()
    found = []
    for rel, clip in all_lines.items():
        best = None
        for i, l in enumerate(clip["lines"]):
            d = l["end"] - l["start"]
            if l.get("checked") or l["name"] != name or not 2.5 <= d <= 15 or len(l["text"].split()) < 4:
                continue
            if not best or l.get("score", -1) > best[1].get("score", -1):
                best = (i, l)
        if best:
            found.append((best[1].get("score", -1), rel, best[0], best[1]))
    found.sort(key=lambda x: -x[0])
    return [
        {"audio": rel, "i": i, "start": l["start"], "end": l["end"], "text": l["text"]}
        for _, rel, i, l in found[offset:offset + n]
    ]


def teach(name: str, picks: list[dict]) -> dict:
    name = _clean_name(name)
    with locked():
        store, all_lines = load_store(), load_lines()
        store.setdefault("taught", {})[name] = dt.date.today().isoformat()
        if not picks:
            _write(_store_path(), store)
            return {"changed": 0}
        _snapshot()
        for p in picks:
            _teach(store, all_lines[p["audio"]], p["audio"], int(p["i"]), name)
        changed = _relabel(store, all_lines)
    return {"changed": changed}


def tidy() -> dict:
    """High-leverage speaker review questions for today (up to TIDY_PER_DAY)."""
    store, all_lines = load_store(), display_lines()
    today = dt.date.today().isoformat()
    done = store.get("tidy", {}).get("done", 0) if store.get("tidy", {}).get("date") == today else 0
    learn = [
        n for n in cast(store, all_lines)[:2]
        if len(store["people"].get(n, {}).get("checked", [])) < TRUST_CHECKED
        and store.get("taught", {}).get(n) != today
    ]
    asked = set(store["aliases"]) | set(store.get("skipped_voices", []))
    groups = {}
    for rel, clip in all_lines.items():
        for i, l in enumerate(clip["lines"]):
            if l["name"] in store["voices"] and l["name"] not in asked:
                g = groups.setdefault(
                    l["name"],
                    {
                        "kind": "voice",
                        "voice": l["name"],
                        "recordings": set(),
                        "lines": 0,
                        "audio": rel,
                        "i": i,
                        "start": l["start"],
                        "end": l["end"],
                        "text": l["text"],
                    },
                )
                g["recordings"].add(rel)
                g["lines"] += 1
                if abs(l["end"] - l["start"] - 6) < abs(g["end"] - g["start"] - 6) and len(l["text"].split()) >= 4:
                    g.update(audio=rel, i=i, start=l["start"], end=l["end"], text=l["text"])
    questions = [{**g, "recordings": len(g["recordings"])} for g in groups.values()]
    for rel, clip in all_lines.items():
        for i, l in enumerate(clip["lines"]):
            if (
                l["name"] in store["people"]
                and not l.get("checked")
                and not l.get("skipped")
                and l.get("margin", 1) < SURE_MARGIN
                and l["end"] - l["start"] >= 2
            ):
                questions.append({
                    "kind": "line",
                    "audio": rel,
                    "i": i,
                    "start": l["start"],
                    "end": l["end"],
                    "text": l["text"],
                    "guess": l["name"],
                    "recordings": 1,
                    "lines": 1,
                })
    questions.sort(key=lambda q: (-q["lines"], q["kind"]))
    left = max(0, TIDY_PER_DAY - done)
    recent = [c for c in store["checks"] if not UNKNOWN.match(c["auto"])][-30:]
    return {
        "learn": learn,
        "questions": questions[:left],
        "done": done,
        "agreed": sum(c["auto"] == c["answer"] for c in recent),
        "recent": len(recent),
    }


def tidy_answer(q: dict, name: str) -> dict:
    if name == "skip":
        with locked():
            store = load_store()
            if q.get("kind") == "voice":
                store.setdefault("skipped_voices", []).append(q["voice"])
            _count_tidy(store)
            _write(_store_path(), store)
        if q.get("kind") == "line":
            check_lines(q["audio"], [q["i"]], "skip")
        return {"changed": 0}
    if q.get("kind") == "voice":
        out = name_voice(q["voice"], name, (q["audio"], q["i"]))
    else:
        out = check_lines(q["audio"], [q["i"]], name)
    with locked():
        store = load_store()
        _count_tidy(store)
        _write(_store_path(), store)
    return out


def _count_tidy(store: dict) -> None:
    today = dt.date.today().isoformat()
    t = store.get("tidy", {})
    store["tidy"] = {"date": today, "done": (t.get("done", 0) if t.get("date") == today else 0) + 1}


def people() -> list[dict]:
    store = load_store()
    return [
        {"name": n, "checked": len(e["checked"])}
        for n, e in sorted(store["people"].items(), key=lambda x: (x[0] == BACKGROUND, x[0].lower()))
    ]


def calibrate(clips: list[Path]) -> int:
    """Learn the Pendant's average voiceprint from sample WAV clips."""
    import soundfile as sf

    total, count = None, 0
    for wav in clips:
        audio, _ = sf.read(str(wav), dtype="float32")
        clusters: dict[str, list] = {}
        for s, e, c in _turns(wav):
            clusters.setdefault(c, []).append(audio[int(s * RATE): int(e * RATE)])
        for parts in clusters.values():
            voice_audio = np.concatenate(parts)
            if len(voice_audio) >= MIN_PRINT_SECONDS * RATE:
                p = np.array(voiceprint(voice_audio))
                total = p if total is None else total + p
                count += 1
    with locked():
        store = load_store()
        store["channel"] = {"sum": total.tolist() if total is not None else None, "count": count}
        _write(_store_path(), store)
    return count


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["calibrate"]:
        print("voiceprints:", calibrate([Path(p) for p in sys.argv[2:]]))
    elif sys.argv[1:] == ["relabel"]:
        print("recordings changed:", relabel_all()["changed"])
    elif sys.argv[1:2] == ["me"] and len(sys.argv) == 3:
        print(set_me(sys.argv[2]))
