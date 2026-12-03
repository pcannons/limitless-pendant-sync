#!/usr/bin/env python3
"""Extract non-audio telemetry from Pendant captures into per-day event files.

Each sync run keeps raw pages (`data/runs/<run>/cap.bin`) for 14 days. This parses each run
once into `data/runs/<run>/extras.json`, then merges runs and `data/recording-state.jsonl`
into `data/events/<YYYY-MM-DD>.json`:

    stars    [ms, ...]                                    short button presses ("star a moment")
    battery  [[ms, percent, mA, celsius, charging], ...]  one reading every ~5 minutes
    motion   [[ms, moving 0..1], ...]                     one per minute from gravity-vector wobble
    off      [[start_ms, end_ms or null], ...]            recording turned off, as reported by phone

Existing stars/battery/motion for older days whose raw runs have aged out are preserved when
updating off-spans.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import json
import math
import struct
import sys
import threading
from collections import defaultdict
from pathlib import Path

import config
import journal

VERSION = 1
SANE_MS = 1_700_000_000_000
EMPTY_DAY = {"stars": [], "battery": [], "motion": [], "off": []}

_thread_lock = threading.Lock()


@contextlib.contextmanager
def _locked():
    config.EVENTS_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with _thread_lock:
        with open(config.EVENTS_LOCK, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def gravity(raw: bytes) -> tuple[float, float, float] | None:
    """ImuData is undocumented; on firmware 1.1.20 it holds one message with float32 x, y, z in g."""
    pos, out = 0, {}
    try:
        tag = raw[pos]
        pos += 1
        if tag != 0x0A:
            return None
        n = raw[pos]
        pos += 1
        body = raw[pos:pos + n]
        i = 0
        while i + 5 <= len(body):
            key = body[i]
            if key & 7 != 5:
                return None
            out[key >> 3] = struct.unpack("<f", body[i + 1:i + 5])[0]
            i += 5
    except IndexError:
        return None
    if not all(k in out for k in (1, 2, 3)):
        return None
    return out[1], out[2], out[3]


def read_run(run: Path) -> dict:
    from pendant_client.decode import iter_messages_from_bin
    from pendant_client.proto import flash_page_pb2, server_pb2, shared_pb2

    stars, battery, imu = [], [], []
    for payload in iter_messages_from_bin(run / "cap.bin"):
        msg = server_pb2.PendantAllMsg()
        try:
            msg.ParseFromString(payload)
        except Exception:
            continue
        if msg.WhichOneof("content") != "storage_buffer":
            continue
        page = flash_page_pb2.FlashPage()
        try:
            page.ParseFromString(bytes(msg.storage_buffer.flash_page))
        except Exception:
            continue
        for c in page.chunks:
            t = page.absolute_timestamp_ms + c.time_offset_ms
            if c.HasField("button_status") and c.button_status.button_event == shared_pb2.BUTTON_SHORT_PRESS:
                stars.append(c.button_status.button_event_absolute_timestamp_ms or t)
            if c.HasField("battery_status"):
                b = shared_pb2.BatteryStatus()
                b.ParseFromString(c.battery_status.SerializeToString())
                if b.soc:
                    battery.append([t, b.soc, b.current, b.temperature, b.state != shared_pb2.DISCHARGING])
            if c.HasField("imu_data"):
                g = gravity(c.imu_data.SerializeToString())
                if g:
                    imu.append([t, *(round(v, 4) for v in g)])
    return {"version": VERSION, "stars": sorted(set(stars)), "battery": battery, "imu": imu}


def extras(run: Path, rebuild: bool = False) -> dict | None:
    out = run / "extras.json"
    if out.exists() and not rebuild:
        try:
            data = json.loads(out.read_text())
            if data.get("version") == VERSION:
                return data
        except (OSError, ValueError):
            pass
    if not (run / "cap.bin").exists():
        return None
    data = read_run(run)
    journal.atomic_write(out, json.dumps(data))
    return data


def day_of(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d")


def motion(imu: list) -> list:
    """Per minute: share of readings whose gravity vector turned more than 8 degrees."""
    imu = sorted(imu)
    buckets = defaultdict(lambda: [0, 0])
    for (t0, *a), (t1, *b) in zip(imu, imu[1:]):
        if t1 - t0 > 30_000:
            continue
        na, nb = math.dist(a, (0, 0, 0)), math.dist(b, (0, 0, 0))
        if not na or not nb:
            continue
        cos = max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)) / (na * nb)))
        minute = t1 // 60_000 * 60_000
        buckets[minute][0] += math.degrees(math.acos(cos)) > 8
        buckets[minute][1] += 1
    return [[m, round(moved / n, 2)] for m, (moved, n) in sorted(buckets.items()) if n >= 3]


def thin(battery: list, every_ms: int = 300_000) -> list:
    by_ts = {row[0]: row for row in battery}
    out, last = [], -every_ms
    for ts in sorted(by_ts):
        if ts - last >= every_ms:
            out.append(by_ts[ts])
            last = ts
    return out


def off_spans() -> list:
    if not config.RECORDING_STATES.exists():
        return []
    spans, start = [], None
    for line in config.RECORDING_STATES.read_text().splitlines():
        try:
            row = json.loads(line)
            ms = int(dt.datetime.fromisoformat(row["at"].replace("Z", "+00:00")).timestamp() * 1000)
        except (ValueError, KeyError, TypeError):
            continue
        if row.get("recording") == "off" and start is None:
            start = ms
        elif row.get("recording") in ("on", "listening", "recording") and start is not None:
            spans.append([start, ms])
            start = None
    if start is not None:
        spans.append([start, None])
    return spans


def read_day_events(day: str) -> dict:
    if not journal.DAY_FILE_RE.match(day):
        return dict(EMPTY_DAY)
    path = config.EVENTS_DIR / f"{day}.json"
    if not path.exists():
        return dict(EMPTY_DAY)
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return dict(EMPTY_DAY)


def _merge_day(day: str, fresh: dict, spans: list, rebuild: bool) -> dict:
    existing = read_day_events(day)
    has_run_data = bool(fresh["stars"] or fresh["battery"] or fresh["imu"])
    fresh_motion = motion(fresh["imu"])

    if rebuild and has_run_data:
        stars = sorted(set(fresh["stars"]))
        battery = thin(fresh["battery"])
        merged_motion = fresh_motion
    else:
        stars = sorted(set(existing.get("stars", [])) | set(fresh["stars"]))
        battery = thin(existing.get("battery", []) + fresh["battery"])
        motion_map = {row[0]: row[1] for row in existing.get("motion", [])}
        motion_map.update({row[0]: row[1] for row in fresh_motion})
        merged_motion = [[m, v] for m, v in sorted(motion_map.items())]

    day_dt = dt.datetime.strptime(day, "%Y-%m-%d")
    start_ms = int(day_dt.timestamp() * 1000)
    end_ms = int((day_dt + dt.timedelta(days=1)).timestamp() * 1000)
    return {
        "day": day,
        "stars": stars,
        "battery": battery,
        "motion": merged_motion,
        "off": [s for s in spans if s[0] < end_ms and (s[1] is None or s[1] > start_ms)],
    }


def update_events(rebuild: bool = False) -> int:
    """Refresh per-day event files from runs and recording-state logs. Returns days written."""
    with _locked():
        per_day = defaultdict(lambda: {"stars": [], "battery": [], "imu": []})
        if config.RUNS_DIR.exists():
            for run in sorted(p for p in config.RUNS_DIR.glob("*") if p.is_dir()):
                try:
                    data = extras(run, rebuild=rebuild)
                except Exception as e:
                    print(f"events {run.name}: {e}", file=sys.stderr, flush=True)
                    continue
                if not data:
                    continue
                for key in ("stars", "battery", "imu"):
                    for row in data[key]:
                        ts = row if key == "stars" else row[0]
                        if ts < SANE_MS:
                            continue
                        per_day[day_of(ts)][key].append(row)

        spans = off_spans()
        for span in spans:
            if span[0] >= SANE_MS:
                per_day[day_of(span[0])]
                if span[1] is not None and span[1] >= SANE_MS:
                    per_day[day_of(span[1])]

        config.EVENTS_DIR.mkdir(parents=True, exist_ok=True)
        for day, fresh in sorted(per_day.items()):
            out = _merge_day(day, fresh, spans, rebuild=rebuild)
            journal.atomic_write(config.EVENTS_DIR / f"{day}.json", json.dumps(out))
        return len(per_day)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--all", action="store_true", help="re-read every retained run")
    args = ap.parse_args()
    written = update_events(rebuild=args.all)
    print(f"{written} days written")


if __name__ == "__main__":
    main()
