"""Transcribe optional Mac audio recordings and track Chrome playing-tab context.

When the optional Pendant Mac menu bar app (`macos/`) has "Record Mac audio" turned on,
it writes per-app recordings (plus the microphone during calls) to `data/mac/<stamp>-<app>.recording`
and removes `.recording` once the app goes quiet. This module mixes those tracks, splits long
recordings at quiet moments into <=5-minute pieces, optionally skips music using the local CED
audio tagger, and transcribes + journals each piece using the same `pipeline` and `journal` code
as the Pendant itself. The raw tracks are deleted once a recording is in the journal.

Browser tab events are logged only while recording is on and are dropped after a day.
"""
import collections
import csv
import datetime as dt
import fcntl
import functools
import json
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

import children
import config
import journal
import pipeline

BROWSERS_TELLING = {
    "com.google.Chrome",
    "com.google.Chrome.canary",
    "com.brave.Browser",
    "com.microsoft.edgemac",
    "company.thebrowser.Browser",
}
RATE = 16000
PIECE_SECONDS = 300
MUSIC_SHARE = 0.6
MAX_TRIES = 3
STATUS_FRESH_SECONDS = 120
PLAYING_KEEP_SECONDS = 24 * 3600
PLAYING_FRESH_SECONDS = 150
PLAYBACK_REPORT_SECONDS = 7
PLAYBACK_SHARE = 0.5

_log_lock = threading.Lock()
_playing_lock = threading.Lock()
_status_lock = threading.Lock()
_mac_lock = threading.Lock()
_playback: collections.deque[float] = collections.deque(maxlen=20000)


def log_mac(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    with _log_lock:
        print(line, flush=True)
        path = config.LOGS_DIR / "mac.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")


def recording_on() -> bool:
    """Whether Pendant.app has reported, within the last two minutes, that Mac recording is switched on."""
    status = read_mac_status() or {}
    try:
        age = time.time() - config.MAC_STATUS.stat().st_mtime
    except OSError:
        return False
    return bool(status.get("running", True) and status.get("enabled")) and age <= STATUS_FRESH_SECONDS


def _tab_event(raw: str) -> dict | None:
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(event, dict) or isinstance(event.get("t"), bool) or not isinstance(event.get("t"), (int, float)):
        return None
    tab = event.get("tab")
    return event if isinstance(tab, int) and not isinstance(tab, bool) else None


def record_playing(body: dict) -> bool:
    """Log one browser tab audible-state event to `data/playing.jsonl`. Nothing is kept while Mac recording is off."""
    if not isinstance(body, dict) or isinstance(body.get("tab"), bool) or not isinstance(body.get("tab"), int):
        raise ValueError("expected a tab event")
    if not recording_on():
        forget_old_playing()
        return False
    event = {"t": round(time.time(), 2), "tab": body["tab"], "audible": bool(body.get("audible"))}
    if event["audible"]:
        event |= {"title": str(body.get("title", ""))[:300], "url": str(body.get("url", ""))[:1000]}
    with _playing_lock:
        config.PLAYING_LOG.parent.mkdir(parents=True, exist_ok=True)
        with config.PLAYING_LOG.open("a") as f:
            f.write(json.dumps(event) + "\n")
    return True


def forget_old_playing() -> None:
    """Drop tab events older than a day: they only label recordings made around the same time."""
    cutoff = time.time() - PLAYING_KEEP_SECONDS
    with _playing_lock:
        if not config.PLAYING_LOG.exists():
            return
        lines = config.PLAYING_LOG.read_text().splitlines()
        kept = [line for line in lines if (_tab_event(line) or {"t": 0})["t"] >= cutoff]
        if len(kept) == len(lines):
            return
        if kept:
            journal.atomic_write(config.PLAYING_LOG, "\n".join(kept) + "\n")
        else:
            config.PLAYING_LOG.unlink()


def playing_tab(start: float, end: float) -> str:
    """Return 'title · url' for the browser tab audible longest during [start, end].

    The extension repeats what is playing every minute, and a tab counts as audible only for
    PLAYING_FRESH_SECONDS after its last report, so a "stopped" event that never arrived cannot
    put that tab's name on later recordings.
    """
    if not config.PLAYING_LOG.exists():
        return ""
    heard: dict[tuple[str, str], float] = {}
    on: dict[int, tuple[tuple[str, str], float]] = {}

    def credit(page: tuple[str, str], since: float, until: float) -> None:
        length = min(until, since + PLAYING_FRESH_SECONDS, end) - max(since, start)
        if length > 0:
            heard[page] = heard.get(page, 0.0) + length

    with config.PLAYING_LOG.open() as f:
        for raw in f:
            e = _tab_event(raw)
            if not e:
                continue
            if e["t"] > end:
                break
            was = on.pop(e["tab"], None)
            if was:
                credit(*was, e["t"])
            if e.get("audible"):
                on[e["tab"]] = ((str(e.get("title", "")), str(e.get("url", ""))), float(e["t"]))
    for page, since in on.values():
        credit(page, since, end)
    best = max(heard.items(), key=lambda kv: kv[1], default=None)
    return " · ".join(x for x in best[0] if x) if best else ""


def note_playback() -> None:
    """The journal page reports, every few seconds while it plays a recording, that this Mac is playing it."""
    _playback.append(time.time())


def playback_share(start: float, end: float) -> float:
    """Share of [start, end] during which the journal page was playing a recording on this Mac."""
    covered, reached = 0.0, start
    for t in list(_playback):
        until = min(t + PLAYBACK_REPORT_SECONDS, end)
        if until > max(t, reached):
            covered += until - max(t, reached)
            reached = until
    return covered / (end - start) if end > start else 0.0


def update_mac_status(body: bytes) -> dict:
    """Persist live Mac recorder state pushed by Pendant.app."""
    raw = json.loads(body)
    if not isinstance(raw, dict):
        raise ValueError("expected JSON object")
    recording = [str(x)[:120] for x in (raw.get("recording") or []) if isinstance(x, str)][:20]
    call_app = raw.get("call_app")
    error = raw.get("error")
    payload = {
        "running": bool(raw.get("running", True)),
        "enabled": bool(raw.get("enabled", False)),
        "recording": recording,
        "call_app": str(call_app)[:120] if isinstance(call_app, str) and call_app else None,
        "error": str(error)[:240] if isinstance(error, str) and error else None,
        "updated": str(raw.get("updated") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))[:40],
    }
    with _status_lock:
        journal.atomic_write(config.MAC_STATUS, json.dumps(payload))
    return payload


def read_mac_status() -> dict | None:
    if not config.MAC_STATUS.exists():
        return None
    try:
        data = json.loads(config.MAC_STATUS.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_wav(wav: Path, start: int = 0, stop: int | None = None) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf
        audio, rate = sf.read(str(wav), dtype="float32", start=start, stop=stop)
        return audio, rate
    except ImportError:
        import wave
        with wave.open(str(wav), "rb") as w:
            rate = w.getframerate()
            if start:
                w.setpos(min(start, w.getnframes()))
            count = w.getnframes() - w.tell() if stop is None else max(0, stop - start)
            raw = np.frombuffer(w.readframes(count), dtype=np.int16).astype(np.float32) / 32768.0
            if w.getnchannels() > 1:
                raw = raw.reshape(-1, w.getnchannels()).mean(axis=1)
            return raw, rate


def mix_tracks(folder: Path, wav: Path, first: dict) -> float:
    """Mix a recording's tracks (app audio, and mic during a call) into one 16 kHz mono WAV.

    Returns the earliest track's Unix timestamp, or 0.0 when no usable track exists.
    """
    tracks = [
        (next((p for p in sorted(folder.glob(f"{name}.*")) if p.stat().st_size > 4096), None), float(at))
        for name, at in first.items()
    ]
    tracks = [(path, at) for path, at in tracks if path]
    if not tracks:
        return 0.0
    start = min(at for _, at in tracks)
    inputs, chains = [], []
    for i, (path, at) in enumerate(tracks):
        inputs += ["-i", str(path)]
        delay_ms = max(0, round((at - start) * 1000))
        chains.append(
            f"[{i}:a]aformat=sample_rates={RATE}:channel_layouts=mono,adelay={delay_ms}[a{i}]"
        )
    mixed = "".join(f"[a{i}]" for i in range(len(tracks)))
    graph = ";".join(chains) + f";{mixed}amix=inputs={len(tracks)}:normalize=0:duration=longest[out]"
    children.run(
        [
            config.FFMPEG, "-loglevel", "error", "-y", *inputs,
            "-filter_complex", graph, "-map", "[out]",
            "-ar", str(RATE), "-ac", "1", wav,
        ],
        timeout=600,
        check=True,
    )
    return start


def pieces(wav: Path) -> list[tuple[float, float]]:
    """Split a long recording into <=PIECE_SECONDS pieces, cutting at quiet moments."""
    audio, rate = _read_wav(wav)
    total = len(audio) / rate if rate else 0.0
    hop = max(1, rate // 4)
    if total <= PIECE_SECONDS or len(audio) < hop:
        return [(0.0, total)] if total > 0 else []
    energy = np.sqrt(np.mean(audio[: len(audio) // hop * hop].reshape(-1, hop) ** 2, axis=1))
    out, cursor = [], 0.0
    while total - cursor > PIECE_SECONDS:
        lo = int((cursor + PIECE_SECONDS * 0.6) * 4)
        hi = min(len(energy), int((cursor + PIECE_SECONDS) * 4))
        if hi <= lo:
            break
        cut = (lo + int(np.argmin(energy[lo:hi]))) / 4
        out.append((cursor, cut))
        cursor = cut
    out.append((cursor, total))
    return out


@functools.cache
def _music_tagger(model_dir: str):
    import sherpa_onnx
    ced = Path(model_dir)
    labels = ced / "class_labels_indices.csv"
    tagger = sherpa_onnx.AudioTagging(
        sherpa_onnx.AudioTaggingConfig(
            model=sherpa_onnx.AudioTaggingModelConfig(ced=str(ced / "model.onnx"), num_threads=4),
            labels=str(labels),
            top_k=527,
        )
    )
    with open(labels) as f:
        names = [row["display_name"] for row in csv.DictReader(f)]
    return tagger, names.index("Music"), names.index("Speech")


def mostly_music(wav: Path, a: float, b: float) -> bool:
    """Return True if the optional CED audio tagger flags >=60% of windows as music."""
    if not (config.CED_MODEL_DIR / "model.onnx").exists() or not (config.CED_MODEL_DIR / "class_labels_indices.csv").exists():
        return False
    tagger, music, speech = _music_tagger(str(config.CED_MODEL_DIR))
    audio, rate = _read_wav(wav, start=int(a * RATE), stop=int(b * RATE))
    if len(audio) == 0:
        return False
    window = 10 * rate
    starts = range(0, max(1, len(audio) - window + 1), window // 2)
    musical = 0
    for s in starts:
        chunk = audio[s: s + window]
        level = float(np.sqrt(np.mean(chunk ** 2))) or 1e-9
        stream = tagger.create_stream()
        stream.accept_waveform(rate, np.clip(chunk * (0.1 / level), -1, 1))
        probs = {e.index: e.prob for e in tagger.compute(stream)}
        m, sp = probs.get(music, 0.0), probs.get(speech, 0.0)
        musical += m >= 0.4 and m > sp
    return musical / len(starts) >= MUSIC_SHARE


def _slug_for(app: str, call: bool) -> str:
    if call:
        return "call"
    raw = re.sub(r"[^a-z0-9]+", "", app.split(".")[-1].lower())[:20]
    if not raw:
        return "mac"
    return raw if raw[0].isalpha() else f"mac{raw}"[:20]


def journal_recording(folder: Path) -> int:
    """Mix, split, transcribe, and journal one closed Mac recording folder."""
    info = json.loads((folder / "segment.json").read_text())
    app = str(info.get("app", ""))
    name = str(info.get("name") or app or "Mac")
    first = info.get("first", {})
    call = "mic" in first
    slug = _slug_for(app, call)
    kept = 0
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "mix.wav"
        began = mix_tracks(folder, wav, first)
        for a, b in (pieces(wav) if began else []):
            start = dt.datetime.fromtimestamp(began + a)
            seconds = b - a
            if seconds < pipeline.MIN_SECONDS:
                continue
            if not call and playback_share(began + a, began + b) >= PLAYBACK_SHARE:
                log_mac(f"{start:%H%M%S}: {seconds:.0f}s from {name} is the journal playing back, left out")
                continue
            if not call and mostly_music(wav, a, b):
                log_mac(f"{start:%H%M%S}: {seconds:.0f}s from {name} is music, left out")
                continue
            day_str = f"{start:%Y-%m-%d}"
            dest = config.AUDIO_DIR / day_str / f"{start:%H%M%S}-{slug}.opus"
            audio_rel = f"data/audio/{day_str}/{dest.name}"
            day_file = config.JOURNAL_DIR / f"{day_str}.md"
            if day_file.exists() and f"<!-- audio: {audio_rel} -->" in day_file.read_text():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            children.run(
                [
                    config.FFMPEG, "-loglevel", "error", "-y",
                    "-ss", f"{a:.2f}", "-to", f"{b:.2f}",
                    "-i", wav, "-c:a", "libopus", "-b:a", "32k", dest,
                ],
                timeout=300,
                check=True,
            )
            text = pipeline.transcribe(dest)
            said = pipeline.without_speakers(text)
            if said.lower() in pipeline.HALLUCINATIONS or not pipeline.heard_words(said):
                log_mac(f"{dest.name}: {seconds:.0f}s from {name}, no speech")
                dest.unlink(missing_ok=True)
                continue
            window = playing_tab(began + a, began + b) if app in BROWSERS_TELLING else ""
            source = " · ".join(x for x in ("Mac", ("call in " if call else "") + name, window) if x)
            if journal.append_entry(start, seconds, text, audio_rel, source=source):
                kept += 1
                log_mac(f"{dest.name}: {seconds:.0f}s from {name} -> {len(text)} chars")
    shutil.rmtree(folder)
    return kept


def _note_failure(folder: Path, error: Exception) -> None:
    tries = folder / "tries"
    count = int(tries.read_text()) + 1 if tries.exists() else 1
    why = f"{type(error).__name__}: {str(error)[:160]}"
    if count < MAX_TRIES:
        tries.write_text(str(count))
        log_mac(f"{folder.name}: failed, will try again with the next recording ({why})")
    else:
        folder.rename(folder.with_name(folder.name + ".failed"))
        log_mac(f"{folder.name}: failed {count} times, set aside as .failed ({why})")


def closed_recordings() -> list[Path]:
    """Pendant.app names folders *.recording while active; *.failed could not be transcribed and are kept."""
    if not config.MAC_DIR.exists():
        return []
    return sorted(
        p for p in config.MAC_DIR.glob("*")
        if p.is_dir() and "." not in p.name and (p / "segment.json").exists()
    )


def pending_mac_work() -> bool:
    return bool(closed_recordings())


def transcribe_closed() -> int:
    """Transcribe all closed Mac recordings in `data/mac/`. Safe to call concurrently."""
    if not pending_mac_work():
        forget_old_playing()
        return 0
    config.MAC_LOCK.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with _mac_lock:
        with open(config.MAC_LOCK, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                for folder in closed_recordings():
                    try:
                        count = journal_recording(folder)
                        total += count
                        log_mac(f"{folder.name}: {count} pieces in the journal")
                    except children.Stopped:
                        log_mac("mac transcription stopped part-way; it picks up on the next start")
                        break
                    except Exception as error:
                        _note_failure(folder, error)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    forget_old_playing()
    return total


if __name__ == "__main__":
    transcribe_closed()
