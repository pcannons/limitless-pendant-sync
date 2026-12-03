#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["qwen-asr", "numpy", "torch"]
# ///
"""Word times for the journal, so the iPhone can light up each word as it is heard.

Qwen3-ForcedAligner-0.6B (the word-timing sibling of the Qwen3-ASR model that writes the transcripts)
lines each transcribed line up with its slice of the recording. Results go to
data/words/<day>/<HHMMSS>.json as {"lines": [{"i", "text", "words": [[token, start, end], ...]}]}, where
token is the line's own word with its punctuation, and start/end are seconds into the recording.

A line is aligned again only when its text changed (a speaker fix rewrites lines), so running this
often is cheap. server.py must be running: lines come from its /api/lines, the same lines the pages show.

    ./align.py                 # today and yesterday
    ./align.py --recent 120    # recordings that arrived in the last two hours
    ./align.py --days 30       # backfill
"""
import argparse
import datetime as dt
import fcntl
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parent
WORDS = HOME / "data/words"
from config import UI_URL as UI
RATE = 16000
PAD = 0.3


def log(msg):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} align: {msg}", flush=True)


def norm(s: str) -> str:
    return re.sub(r"[^\w']", "", s.lower())


def tokens_with_times(text: str, items, offset: float) -> list:
    """Puts the aligner's bare words back onto the line's own tokens, punctuation and all."""
    out, k = [], 0
    last = offset
    for tok in text.split():
        want = norm(tok)
        if not want or k >= len(items):
            out.append([tok, round(last, 2), round(last, 2)])
            continue
        start = items[k].start_time + offset
        got = norm(items[k].text)
        end = items[k].end_time + offset
        k += 1
        while got != want and want.startswith(got) and k < len(items):
            got += norm(items[k].text)
            end = items[k].end_time + offset
            k += 1
        out.append([tok, round(start, 2), round(end, 2)])
        last = end
    return out


def lines_of(audio: str) -> list:
    """The recording's transcribed lines; none for a recording the journal left out (silence, too short)."""
    try:
        with urllib.request.urlopen(f"{UI}/api/lines?" + urllib.parse.urlencode({"audio": audio}), timeout=120) as r:
            return json.load(r) or []
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise


def samples(audio: str):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-loglevel", "quiet", "-i", str(HOME / audio), "-ar", str(RATE), "-ac", "1",
                          "-f", "f32le", "pipe:1"], capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def target(audio: str) -> Path:
    p = Path(audio)
    return WORDS / p.parent.name / f"{p.stem}.json"


def align_one(aligner, audio: str) -> int:
    lines = [l for l in lines_of(audio) if l.get("text", "").strip()]
    out = target(audio)
    have = {}
    if out.exists():
        have = {(l["i"], l["text"]): l for l in json.loads(out.read_text()).get("lines", [])}
    todo = [l for l in lines if (l["i"], l["text"]) not in have]
    if not todo and len(have) == len(lines) and out.exists():
        return 0
    if todo:
        x = samples(audio)
        clips, offsets = [], []
        for l in todo:
            a = max(0.0, l["start"] - PAD)
            clips.append((x[int(a * RATE):int((l["end"] + PAD) * RATE)], RATE))
            offsets.append(a)
        results = aligner.align(audio=clips, text=[l["text"] for l in todo], language=["English"] * len(todo))
        for l, r, a in zip(todo, results, offsets):
            have[(l["i"], l["text"])] = {"i": l["i"], "text": l["text"], "words": tokens_with_times(l["text"], r.items, a)}
    kept = [have[(l["i"], l["text"])] for l in lines if (l["i"], l["text"]) in have]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"lines": kept}))
    tmp.replace(out)
    return len(todo)


def recordings(days: int) -> list[str]:
    today = dt.date.today()
    out = []
    for n in range(days):
        d = today - dt.timedelta(days=n)
        folder = HOME / "data/audio" / f"{d:%Y-%m-%d}"
        out += [f"data/audio/{folder.name}/{f.name}" for f in sorted(folder.glob("*.opus"))]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", nargs="*")
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--recent", type=int, help="only recordings written in the last N minutes")
    args = ap.parse_args()

    WORDS.mkdir(parents=True, exist_ok=True)
    lock = open(WORDS / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another run is aligning; leaving it to that one")
        return

    audios = args.audio or recordings(args.days)
    if args.recent:
        cutoff = time.time() - args.recent * 60
        audios = [a for a in audios if (HOME / a).stat().st_mtime >= cutoff]
    waiting = []
    for a in audios:
        out = target(a)
        if not out.exists() or out.stat().st_mtime < (HOME / a).stat().st_mtime:
            waiting.append(a)
            continue
        cached = {(l["i"], l["text"]) for l in json.loads(out.read_text()).get("lines", [])}
        try:
            current = {(l["i"], l["text"]) for l in lines_of(a) if l.get("text", "").strip()}
        except OSError:
            continue
        if current != cached:
            waiting.append(a)
    if not waiting:
        return
    import torch
    from qwen_asr import Qwen3ForcedAligner
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    t0 = time.time()
    aligner = Qwen3ForcedAligner.from_pretrained("Qwen/Qwen3-ForcedAligner-0.6B",
                                                 dtype=torch.float16 if device == "mps" else torch.float32,
                                                 device_map=device)
    log(f"{len(waiting)} recordings to align on {device} (model loaded in {time.time() - t0:.0f} s)")
    lines = 0
    for n, a in enumerate(waiting, 1):
        try:
            lines += align_one(aligner, a)
        except Exception as e:
            log(f"{a}: {e}")
        if n % 25 == 0:
            log(f"{n}/{len(waiting)} recordings, {lines} lines")
    log(f"done: {len(waiting)} recordings, {lines} lines in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
