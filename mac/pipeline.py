#!/usr/bin/env python3
"""Receive captures from the iPhone, decode them, and append local transcripts to the journal.

Each decoded batch gets a `plan.json` in its run folder that is ticked off one recording at a
time, so a sync that is stopped or fails part-way continues from that recording next time.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

import audio as audio_mod
import children
import config
import events
import journal

CAPTURE_NAME_RE = re.compile(r"^[0-9A-Za-z._-]{1,80}\.bin$")
MIN_SECONDS = 3.0          # skip blips shorter than this
KEEP_RUNS_DAYS = 14        # wire-fidelity .bin captures kept this long
MAX_ATTEMPTS = 3           # syncs that may fail on one recording before its raw capture is set aside
PLAN = "plan.json"

FILLER = {"oh", "okay", "ok", "ah", "hmm", "hm", "mm", "mmm", "mhm", "wow", "um", "uh", "yeah", "huh"}
# What the models write for noise: (mumbling), [BLANK_AUDIO], *music*.
SOUND_LABEL = re.compile(r"[\*\[\(][^\*\]\)]*[\*\]\)]")
SPEAKER_PREFIX = re.compile(r"^\*\*[^*]+:\*\* ")
# Whisper's stock outputs for silence; never worth writing to the journal.
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching!",
    "bye.", "okay.", "[blank_audio]", "(silence)",
}

_log_lock = threading.Lock()
_receipt_lock = threading.Lock()
_status_lock = threading.Lock()
_sync_lock = threading.Lock()


def _log(filename: str, msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with _log_lock:
        print(line, flush=True)
        path = config.LOGS_DIR / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")


def log_sync(msg: str) -> None:
    _log("sync.log", msg)


def log_receiver(msg: str) -> None:
    _log("receiver.log", msg)


def _read_json(path: Path, default: dict) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return dict(default)


def load_status() -> dict:
    return _read_json(config.STATUS_JSON, {"recent": [], "days": {}})


def save_status(st: dict) -> None:
    journal.atomic_write(config.STATUS_JSON, json.dumps(st, indent=1))


def current_status(syncing: bool = False) -> dict:
    """Merged status for the Mac UI: sync summary overlaid with live phone and Mac recorder telemetry."""
    import mac_audio

    st = _read_json(config.STATUS_JSON, {})
    st["syncing"] = syncing
    phone = _read_json(config.PHONE_STATUS, {}) if config.PHONE_STATUS.exists() else None
    st["phone"] = phone
    if phone:
        if "connected" in phone:
            st["connected"] = phone["connected"]
        if phone.get("battery") is not None:
            st["battery"] = phone["battery"]
        if phone.get("firmware"):
            st["firmware"] = phone["firmware"]
        if phone.get("updated"):
            st["phone_updated"] = phone["updated"]
    st["mac"] = mac_audio.read_mac_status()
    return st


def _last_recording_state() -> str | None:
    try:
        lines = config.RECORDING_STATES.read_text().splitlines()
        return json.loads(lines[-1]).get("recording") if lines else None
    except (OSError, ValueError, IndexError):
        return None


def update_phone_status(body: bytes) -> bool:
    """Persist the phone's status payload and append recording-switch transitions.

    Returns True when the recording switch changed state (so events should refresh).
    """
    config.PHONE_STATUS.parent.mkdir(parents=True, exist_ok=True)
    with _status_lock:
        fd, tmp_name = tempfile.mkstemp(dir=config.PHONE_STATUS.parent, prefix=".phone-status.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with open(fd, "wb") as f:
                f.write(body)
                f.flush()
            tmp.replace(config.PHONE_STATUS)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        now = _read_json(config.PHONE_STATUS, {})
        state = now.get("recording")
        if not state or state == _last_recording_state():
            return False
        config.RECORDING_STATES.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": now.get("updated") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "recording": state,
        }
        with config.RECORDING_STATES.open("a") as f:
            f.write(json.dumps(entry) + "\n")
    log_receiver(f"recording is now {state}")
    return True


def _format_lag(upload_path: str | None, closed_at: str | None) -> str:
    if not upload_path or not closed_at:
        return ""
    try:
        seconds = time.time() - dt.datetime.fromisoformat(closed_at.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return f" ({upload_path})"
    return f" ({upload_path}, {seconds:.0f} s after it closed)"


def receive_capture(
    name: str,
    body: bytes,
    expected_sha256: str,
    upload_path: str | None = None,
    closed_at: str | None = None,
) -> tuple[int, bool]:
    """Verify, fsync, and record an uploaded capture file.

    Returns `(http_status, is_new)` so the caller knows whether to schedule a sync.
    """
    expected = expected_sha256.strip().lower()
    if not CAPTURE_NAME_RE.match(name) or not expected or not body:
        return 400, False
    if hashlib.sha256(body).hexdigest() != expected:
        log_receiver(f"{name}: checksum mismatch, asking the phone to retry")
        return 422, False

    with _receipt_lock:
        entry = f"{name} {expected}"
        receipts = config.LEDGER.read_text().splitlines() if config.LEDGER.exists() else []
        if entry in receipts:
            log_receiver(f"{name}: already received, confirming again")
            return 201, False
        if any(line.partition(" ")[0] == name for line in receipts):
            return 409, False
        config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
        part = config.INBOX_DIR / f".{name}.part"
        with part.open("wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        part.replace(config.INBOX_DIR / name)
        config.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with config.LEDGER.open("a") as f:
            f.write(entry + "\n")
            f.flush()
            os.fsync(f.fileno())
    log_receiver(f"{name}: {len(body)} bytes received{_format_lag(upload_path, closed_at)}")
    return 201, True


def recording_start(rec: dict, seconds: float) -> dt.datetime:
    """Fall back to last_chunk minus duration when the Pendant clock was unset after a reset."""
    first = rec.get("first_chunk", {}).get("absolute_timestamp_ms") or 0
    if first > 1_600_000_000_000:
        return dt.datetime.fromtimestamp(first / 1000)
    last = rec.get("last_chunk", {}).get("absolute_timestamp_ms") or 0
    if last > 1_600_000_000_000:
        return dt.datetime.fromtimestamp(last / 1000 - seconds)
    return dt.datetime.now()


def qwen(wav: Path) -> tuple[str, bool]:
    """Return (transcript, stopped_early_on_repeat) from Qwen3-ASR if installed."""
    if not config.QWEN_MODEL.exists() or not config.TRANSCRIBE_CLI.exists():
        return "", False
    out = children.run([config.TRANSCRIBE_CLI, "-q", "-l", "en", "-m", config.QWEN_MODEL, wav], timeout=600)
    found = re.search(r"^text: ?(.*)$", out.stdout, re.M)
    text = found.group(1).strip() if found else ""
    return ("" if text == "(empty)" else text), "may be incomplete" in (out.stdout + out.stderr)


def qwen_in_pieces(wav: Path, seconds: int = 30) -> str:
    pieces = wav.with_name(wav.stem + "-pieces")
    pieces.mkdir(exist_ok=True)
    try:
        children.run([config.FFMPEG, "-loglevel", "quiet", "-y", "-i", wav, "-f", "segment",
                      "-segment_time", seconds, "-c", "copy", pieces / "%03d.wav"])
        texts = [qwen(piece)[0] for piece in sorted(pieces.glob("*.wav"))]
        return " ".join(t for t in texts if heard_words(t))
    finally:
        shutil.rmtree(pieces, ignore_errors=True)


def qwen_files(paths: list[Path]) -> list[str]:
    with tempfile.NamedTemporaryFile("w", suffix=".list", delete=False) as f:
        f.write("\n".join(str(p) for p in paths))
        list_path = Path(f.name)
    try:
        out = children.run(
            [config.TRANSCRIBE_CLI, "-q", "-l", "en", "-m", config.QWEN_MODEL, "--batch", list_path, "--batch-jsonl"],
            timeout=1800,
        )
    finally:
        list_path.unlink(missing_ok=True)
    texts = {}
    for line in out.stdout.splitlines():
        row = json.loads(line) if line.startswith("{") else {}
        if "file" in row:
            txt = row.get("text", "").strip()
            texts[row["file"]] = "" if txt == "(empty)" else txt
    return [texts.get(str(p), "") for p in paths]


def with_speakers(wav: Path, opus: Path, text: str) -> str:
    try:
        import voices
        if not voices.available():
            return text
        return voices.label_clip(wav, text, qwen_files, heard_words, f"data/audio/{opus.parent.name}/{opus.name}")
    except Exception as e:  # a speaker problem must never cost the transcript
        log_sync(f"{opus.name}: speaker labels skipped ({e})")
        return text


def whisper(wav: Path) -> str:
    out = children.run(
        [config.WHISPER_CLI, "-m", config.WHISPER_MODEL, "-f", wav, "-l", "en", "-nt", "-np"],
        timeout=600,
        check=True,
    )
    return " ".join(out.stdout.split()).strip()


def without_speakers(text: str) -> str:
    return " ".join(SPEAKER_PREFIX.sub("", line) for line in text.splitlines() if line.strip())


def heard_words(text: str) -> bool:
    words = re.findall(r"[a-z']+", SOUND_LABEL.sub(" ", text.lower()))
    return sum(w not in FILLER for w in words) >= 2


def transcribe(opus: Path) -> str:
    """Use Qwen3-ASR when installed; fall back to Silero VAD + Whisper on English speech."""
    wav = opus.with_suffix(".wav")
    # The last Ogg packet of a drained recording is often truncated; ffmpeg still writes everything before it.
    children.run([config.FFMPEG, "-loglevel", "quiet", "-y", "-i", opus, "-ar", "16000", "-ac", "1", wav])
    if not wav.exists() or wav.stat().st_size < 16000:
        return ""
    try:
        text, stopped_early = qwen(wav)
        if stopped_early:
            text = qwen_in_pieces(wav)
        if heard_words(text):
            return with_speakers(wav, opus, text)
        if re.search(r"[^\x00-\x7F]", text) or not text:
            if audio_mod.has_speech(wav):
                text = whisper(wav)
                return with_speakers(wav, opus, text) if heard_words(text) else ""
        return ""
    finally:
        wav.unlink(missing_ok=True)


def relabel_journal(missing_only: bool = False) -> None:
    """Re-run speaker labeling over existing journal entries while preserving their words."""
    import voices
    known = voices.load_lines() if missing_only else {}
    for day in sorted(journal.day_files()):
        for entry in journal.parse_entries(day.read_text()):
            rel = entry["audio"]
            if rel in known:
                continue
            whole = without_speakers(entry["text"])
            opus = config.resolve_audio(rel)
            if not heard_words(whole) or not opus:
                continue
            wav = opus.with_suffix(".wav")
            children.run([config.FFMPEG, "-loglevel", "quiet", "-y", "-i", opus, "-ar", "16000", "-ac", "1", wav])
            try:
                text = with_speakers(wav, opus, whole)
            finally:
                wav.unlink(missing_ok=True)
            with journal.locked():
                journal.rewrite_entries({rel: text})
            print(rel, text.count("**") // 2, "lines", flush=True)


def cleanup_runs() -> None:
    if not config.RUNS_DIR.exists():
        return
    cutoff = time.time() - KEEP_RUNS_DAYS * 86400
    for d in config.RUNS_DIR.glob("*"):
        if d.is_dir() and not d.name.endswith("-KEEP") and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def _captured_audio(run_dir: Path) -> bool:
    bin_path = run_dir / "cap.bin"
    return (run_dir / "incoming").exists() or (bin_path.exists() and bin_path.stat().st_size > 0)


def _keep_or_discard(run_dir: Path, why: str) -> None:
    if _captured_audio(run_dir):
        kept = run_dir.with_name(run_dir.name + "-KEEP")
        run_dir.rename(kept)
        log_sync(f"{why}: kept raw capture in {kept} (recover with `pendant decode`)")
    else:
        shutil.rmtree(run_dir, ignore_errors=True)


def _duration(src: Path) -> float | None:
    """The real Ogg duration; the decoder manifest can overestimate it."""
    probe = children.run([config.FFPROBE, "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", src])
    try:
        return float(probe.stdout)
    except ValueError:
        return None


def _save_plan(run_dir: Path, plan: dict) -> None:
    journal.atomic_write(run_dir / PLAN, json.dumps(plan, indent=1))


def _plan(run_dir: Path) -> None:
    """Fix each decoded recording's start time and file name once, so a later attempt journals it identically."""
    recs = json.loads((run_dir / "cap.opus.manifest.json").read_text()).get("recordings", [])
    planned = []
    for rec in recs:
        src = run_dir / rec["file"]
        if not src.exists():
            continue
        seconds = _duration(src)
        if seconds is None:
            log_sync(f"{src.name}: cannot read duration, raw capture retained")
            continue
        if seconds < MIN_SECONDS:
            continue
        start = recording_start(rec, seconds)
        planned.append({
            "file": rec["file"],
            "index": rec["recording_index"],
            "start": start.isoformat(),
            "seconds": seconds,
            "day": f"{start:%Y-%m-%d}",
            "name": f"{start:%H%M%S}.opus",
        })
    _save_plan(run_dir, {"decoded": len(recs), "recordings": planned})


def _drain_inbox(run_dir: Path, st: dict) -> bool:
    """Concatenate pending inbox captures and decode them into Ogg/Opus recordings."""
    files = sorted(f for f in config.INBOX_DIR.glob("*.bin") if not f.name.startswith(".")) if config.INBOX_DIR.exists() else []
    phone = _read_json(config.PHONE_STATUS, {})
    if phone:
        st.update(
            connected=phone.get("connected"),
            battery=phone.get("battery"),
            firmware=phone.get("firmware"),
            phone_updated=phone.get("updated"),
        )
    if not files:
        shutil.rmtree(run_dir, ignore_errors=True)
        log_sync("inbox: no new captures")
        return False
    incoming = run_dir / "incoming"
    incoming.mkdir()
    for f in files:
        shutil.move(str(f), incoming / f.name)
    with (run_dir / "cap.bin").open("wb") as out:
        for f in sorted(incoming.iterdir()):
            out.write(f.read_bytes())
    proc = children.run([config.PENDANT_CLI, "decode", run_dir / "cap.bin", "-o", run_dir / "cap.opus"])
    if proc.returncode != 0 or not (run_dir / "cap.opus.manifest.json").exists():
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["unknown"]
        st["last_error"] = f"decode failed: {tail[0][:200]}"
        log_sync(f"inbox: decode failed: {tail[0][:200]}")
        _keep_or_discard(run_dir, "decode failed")
        return False
    # `incoming` goes only once the plan exists: until then a restart hands these captures back to the inbox.
    _plan(run_dir)
    shutil.rmtree(incoming)
    log_sync(f"inbox: {len(files)} capture(s) from the iPhone")
    return True


def _unfinished_runs() -> list[Path]:
    if not config.RUNS_DIR.exists():
        return []
    return sorted(
        d for d in config.RUNS_DIR.iterdir()
        if d.is_dir() and not d.name.endswith("-KEEP") and ((d / PLAN).exists() or (d / "incoming").exists())
    )


def pending_work() -> bool:
    waiting = config.INBOX_DIR.exists() and any(config.INBOX_DIR.glob("*.bin"))
    return waiting or bool(_unfinished_runs())


def _resume(run_dir: Path) -> bool:
    """Ready an interrupted run to continue; False when it stopped before decoding and its captures went back to the inbox."""
    incoming = run_dir / "incoming"
    if (run_dir / PLAN).exists():
        shutil.rmtree(incoming, ignore_errors=True)
        log_sync(f"{run_dir.name}: picking up an interrupted sync")
        return True
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    for f in incoming.iterdir():
        shutil.move(str(f), config.INBOX_DIR / f.name)
    shutil.rmtree(run_dir, ignore_errors=True)
    log_sync(f"{run_dir.name}: stopped before decoding, captures are back in the inbox")
    return False


def _journal_recording(run_dir: Path, item: dict, plan: dict, st: dict) -> bool:
    """Move one planned recording into the audio folder, transcribe it, and add it to the journal.

    Repeating it is harmless: the move happens once, and the journal refuses a second entry for the same audio.
    """
    src = run_dir / item["file"]
    dest = config.AUDIO_DIR / item["day"] / item["name"]
    if src.exists():
        if dest.exists():
            item["name"] = f"{dest.stem}-{run_dir.name}-{item['index']}.opus"
            _save_plan(run_dir, plan)
            dest = dest.with_name(item["name"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), dest)
    start, seconds = dt.datetime.fromisoformat(item["start"]), item["seconds"]
    text = transcribe(dest)
    day = st["days"].setdefault(item["day"], {"recordings": 0, "seconds": 0, "transcribed": 0})
    day["recordings"] += 1
    day["seconds"] += round(seconds)
    said = without_speakers(text)
    if said.lower() in HALLUCINATIONS or not heard_words(said):
        log_sync(f"{dest.name}: {seconds:.0f}s, no speech")
        return False
    audio_rel = f"data/audio/{item['day']}/{item['name']}"
    if not journal.append_entry(start, seconds, text, audio_rel):
        log_sync(f"{audio_rel}: already in {item['day']}.md, not adding it again")
        return False
    day["transcribed"] += 1
    st["recent"] = (
        [{"at": start.isoformat(timespec="minutes"), "seconds": round(seconds), "text": text[:400]}]
        + st["recent"]
    )[:15]
    log_sync(f"{dest.name}: {seconds:.0f}s -> {len(text)} chars")
    return True


def _finish_run(run_dir: Path, st: dict) -> None:
    """Journal every recording the plan still lists, ticking each one off as it lands."""
    plan = _read_json(run_dir / PLAN, {})
    if "recordings" not in plan:
        (run_dir / PLAN).unlink(missing_ok=True)
        _keep_or_discard(run_dir, "sync plan unreadable")
        return

    def attempts(item: dict) -> int:
        return item.get("attempts", 0)

    kept = 0
    for item in plan["recordings"]:
        if item.get("done") or attempts(item) >= MAX_ATTEMPTS:
            continue
        try:
            kept += _journal_recording(run_dir, item, plan, st)
            item["done"] = True
        except Exception as e:
            item["attempts"] = attempts(item) + 1
            what_next = "giving up" if attempts(item) >= MAX_ATTEMPTS else "will try again on the next sync"
            log_sync(f"{item['name']}: {type(e).__name__}: {str(e)[:200]}; {what_next}")
        _save_plan(run_dir, plan)
        save_status(st)

    open_items = [item for item in plan["recordings"] if not item.get("done")]
    retrying = sum(attempts(item) < MAX_ATTEMPTS for item in open_items)
    if retrying:
        st["last_error"] = f"{retrying} recording(s) not transcribed yet, trying again on the next sync"
        log_sync(f"{run_dir.name}: {retrying} recording(s) left for the next sync")
        return
    (run_dir / PLAN).unlink()
    if open_items:
        st["last_error"] = f"{len(open_items)} recording(s) could not be transcribed, see logs/sync.log"
        _keep_or_discard(run_dir, f"{len(open_items)} recording(s) could not be transcribed")
    elif not plan["decoded"]:
        _keep_or_discard(run_dir, "no recordings decoded")
    outcome = "incomplete" if open_items else "ok"
    log_sync(f"sync {outcome} (inbox): battery={st.get('battery')}% recordings={plan['decoded']} transcribed={kept}")


def run_sync() -> bool:
    """Finish interrupted runs, then drain `data/inbox/`: decode, transcribe, append to the journal, prune old runs."""
    config.SYNC_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with _sync_lock:
        with open(config.SYNC_LOCK, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                return _run_sync_locked()
            except children.Stopped:
                log_sync("sync stopped part-way; it picks up from here on the next start")
                return False
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


def _run_sync_locked() -> bool:
    st = load_status()
    st["last_attempt"] = dt.datetime.now().isoformat(timespec="seconds")
    st["source"] = "inbox"
    runs = [d for d in _unfinished_runs() if _resume(d)]
    run_dir = config.RUNS_DIR / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True, exist_ok=True)
    if _drain_inbox(run_dir, st):
        runs.append(run_dir)
    if not runs:
        save_status(st)
        return False
    st.update(last_error=None, last_success=st["last_attempt"])
    for run in runs:
        _finish_run(run, st)
    cleanup_runs()
    save_status(st)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relabel", action="store_true", help="label speakers again in every journal entry")
    parser.add_argument("--relabel-missing", action="store_true", help="label only entries that have no speaker lines yet")
    args = parser.parse_args()
    if args.relabel or args.relabel_missing:
        with open(config.SYNC_LOCK, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            relabel_journal(missing_only=args.relabel_missing)
        return
    if run_sync():
        events.update_events()


if __name__ == "__main__":
    main()
