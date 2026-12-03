"""Unit and integration tests for the Mac backend.

Run from `mac/` after setup.sh: `.venv/bin/python -m unittest discover -s tests`.
"""
import datetime as dt
import hashlib
import http.client
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MAC_DIR = Path(__file__).resolve().parents[1]
if str(MAC_DIR) not in sys.path:
    sys.path.insert(0, str(MAC_DIR))

import audio as audio_mod
import children
import config
import events
import journal
import pipeline
import server
import subprocess
import threading
import time
import voices


class MacTempCase(unittest.TestCase):
    """Redirect all `config` paths into an isolated temp directory per test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig = {}
        overrides = {
            "HOME": self.root,
            "DATA_DIR": self.root / "data",
            "JOURNAL_DIR": self.root / "data/journal",
            "AUDIO_DIR": self.root / "data/audio",
            "PLAYED_DIR": self.root / "data/played",
            "INBOX_DIR": self.root / "data/inbox",
            "RUNS_DIR": self.root / "data/runs",
            "EVENTS_DIR": self.root / "data/events",
            "WORDS_DIR": self.root / "data/words",
            "VOICES_DIR": self.root / "data/voices",
            "MODELS_DIR": self.root / "models",
            "LOGS_DIR": self.root / "logs",
            "STATUS_JSON": self.root / "status.json",
            "PHONE_STATUS": self.root / "data/phone-status.json",
            "RECORDING_STATES": self.root / "data/recording-state.jsonl",
            "LEDGER": self.root / "data/received.txt",
            "SYNC_LOCK": self.root / ".sync.lock",
            "JOURNAL_LOCK": self.root / "data/.journal.lock",
            "EVENTS_LOCK": self.root / "data/.events.lock",
        }
        for k, v in overrides.items():
            self._orig[k] = getattr(config, k)
            setattr(config, k, v)
        shutil.copyfile(MAC_DIR / "ui.html", self.root / "ui.html")
        audio_mod.whole_wav.cache_clear()
        audio_mod.clip_wav.cache_clear()

    def tearDown(self) -> None:
        for k, v in self._orig.items():
            setattr(config, k, v)
        self._tmp.cleanup()


class ConfigPathTests(MacTempCase):
    def test_resolve_audio_handles_symlinks_and_blocks_traversal(self) -> None:
        real_home = self.root / "real"
        link_home = self.root / "symlink"
        clip = real_home / "data/audio/2026-12-01/120000.opus"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b"OggS-fake")
        link_home.symlink_to(real_home)

        config.HOME = link_home
        config.AUDIO_DIR = link_home / "data/audio"

        resolved = config.resolve_audio("data/audio/2026-12-01/120000.opus")
        self.assertEqual(resolved, clip.resolve())
        self.assertIsNone(config.resolve_audio("data/audio/../../etc/passwd"))
        self.assertIsNone(config.resolve_audio("data/audio/2026-12-01/120000.txt"))

    def test_whisper_model_can_be_set_from_the_environment(self) -> None:
        def configured(extra: dict) -> str:
            env = {k: v for k, v in os.environ.items() if k != "PENDANT_WHISPER_MODEL"} | {"HOME": str(self.root)} | extra
            shown = subprocess.run(
                [sys.executable, "-c", "import config; print(config.WHISPER_MODEL)"],
                cwd=MAC_DIR, env=env, capture_output=True, text=True, check=True,
            )
            return shown.stdout.strip()

        self.assertEqual(configured({}), str(MAC_DIR / "models/ggml-base.en.bin"))
        self.assertEqual(
            configured({"PENDANT_WHISPER_MODEL": "~/whisper/ggml-small.en.bin"}),
            str(self.root.resolve() / "whisper/ggml-small.en.bin"),
        )


class JournalTests(MacTempCase):
    def test_append_list_search_and_rewrite(self) -> None:
        t1 = dt.datetime(2026, 12, 1, 9, 15, 0)
        t2 = dt.datetime(2026, 12, 1, 14, 30, 0)
        self.assertTrue(journal.append_entry(t1, 42.4, "Have you read A Psalm for the Wild-Built?", "data/audio/2026-12-01/091500.opus"))
        # Duplicate marker must be ignored
        self.assertFalse(journal.append_entry(t1, 42.4, "Duplicate", "data/audio/2026-12-01/091500.opus"))
        self.assertTrue(journal.append_entry(t2, 18.0, "Let's grab coffee later.", "data/audio/2026-12-01/143000.opus"))
        # Unrelated markdown file in journal folder should be ignored
        (config.JOURNAL_DIR / "README.md").write_text("# Notes\n")

        days = journal.list_days()
        self.assertEqual(days, [{"day": "2026-12-01", "count": 2, "seconds": 60}])

        hits = journal.search("psalm")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["day"], "2026-12-01")
        self.assertEqual(hits[0]["audio"], "data/audio/2026-12-01/091500.opus")

        hits_with_lines = journal.search("psalm", with_lines=True)
        self.assertEqual(len(hits_with_lines), 1)
        self.assertIn("lines", hits_with_lines[0])

        with journal.locked():
            touched = journal.rewrite_entries({"data/audio/2026-12-01/091500.opus": "**Sam:** Have you read A Psalm for the Wild-Built?"})
        self.assertEqual(touched, 1)
        entries = journal.read_day("2026-12-01")
        self.assertEqual(entries[0]["text"], "**Sam:** Have you read A Psalm for the Wild-Built?")
        self.assertEqual(entries[1]["text"], "Let's grab coffee later.")


class AudioTests(MacTempCase):
    def test_compute_pauses(self) -> None:
        # 10s clip with speech at [0.5, 1.5] and [7.0, 9.0]:
        # word pad=0.5 keeps [0.0, 2.0] and [6.5, 9.5], leaving one 4.5s quiet stretch -> [2.25, 6.25]
        pauses = audio_mod.compute_pauses(10.0, words=[(0.5, 1.5), (7.0, 9.0)], voice=[])
        self.assertEqual(len(pauses), 1)
        start, end = pauses[0]
        self.assertGreater(start, 2.1)
        self.assertLess(end, 6.4)
        self.assertGreater(end - start, 3.5)

        # A voice span in the middle splits/removes the pause
        split = audio_mod.compute_pauses(10.0, words=[(0.5, 1.5), (7.0, 9.0)], voice=[(4.0, 4.5)])
        self.assertEqual(len(split), 2)

    def test_m4a_bytes_caches_cleaned_transcode(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        orig = config.AUDIO_DIR / "2026-12-01/100000.opus"
        cleaned = config.PLAYED_DIR / "2026-12-01/100000.opus"
        orig.parent.mkdir(parents=True)
        cleaned.parent.mkdir(parents=True)
        # Generate a tiny valid 0.5s opus clip using ffmpeg
        res = subprocess.run(
            [config.FFMPEG, "-loglevel", "quiet", "-y", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
             "-t", "0.5", "-c:a", "libopus", str(orig)],
            capture_output=True,
        )
        self.assertEqual(res.returncode, 0)
        shutil.copyfile(orig, cleaned)

        first = audio_mod.m4a_bytes(rel)
        self.assertIsNotNone(first)
        self.assertIn(b"ftyp", first[:32])
        cached = cleaned.with_suffix(".m4a")
        self.assertTrue(cached.exists())

        # Second call serves from cache without invoking ffmpeg
        with mock.patch("subprocess.run") as run_mock:
            second = audio_mod.m4a_bytes(rel)
            self.assertEqual(first, second)
            run_mock.assert_not_called()

    def test_word_times_reads_aligned_json(self) -> None:
        words_file = config.WORDS_DIR / "2026-12-01/091500.json"
        words_file.parent.mkdir(parents=True)
        payload = {"lines": [{"i": 0, "text": "Hello world", "words": [["Hello", 0.1, 0.4], ["world", 0.5, 0.8]]}]}
        words_file.write_text(json.dumps(payload))
        self.assertEqual(audio_mod.word_times("data/audio/2026-12-01/091500.opus"), payload["lines"])
        self.assertEqual(audio_mod.word_times("data/audio/2026-12-01/missing.opus"), [])


class EventsTests(MacTempCase):
    def test_gravity_decoder(self) -> None:
        inner = (
            bytes([0x0D]) + struct.pack("<f", 0.1)
            + bytes([0x15]) + struct.pack("<f", -0.2)
            + bytes([0x1D]) + struct.pack("<f", 0.98)
        )
        raw = bytes([0x0A, len(inner)]) + inner
        g = events.gravity(raw)
        self.assertIsNotNone(g)
        self.assertAlmostEqual(g[0], 0.1, places=5)
        self.assertAlmostEqual(g[1], -0.2, places=5)
        self.assertAlmostEqual(g[2], 0.98, places=5)
        self.assertIsNone(events.gravity(b"\x00"))

    def test_off_spans_preserve_aged_out_history(self) -> None:
        # Simulate a day >14 days ago whose raw run folder was pruned, leaving only events/<day>.json
        day = "2026-10-10"
        star_ms = int(dt.datetime(2026, 10, 10, 10, 0, 0).timestamp() * 1000)
        batt_row = [star_ms, 78, -40, 27, False]
        motion_row = [star_ms // 60_000 * 60_000, 0.42]
        config.EVENTS_DIR.mkdir(parents=True)
        (config.EVENTS_DIR / f"{day}.json").write_text(json.dumps({
            "day": day,
            "stars": [star_ms],
            "battery": [batt_row],
            "motion": [motion_row],
            "off": [],
        }))

        # Recording switch turned off and back on during that historical day
        off_start = dt.datetime(2026, 10, 10, 14, 0, 0, tzinfo=dt.timezone.utc)
        off_end = dt.datetime(2026, 10, 10, 14, 30, 0, tzinfo=dt.timezone.utc)
        config.RECORDING_STATES.parent.mkdir(parents=True, exist_ok=True)
        config.RECORDING_STATES.write_text(
            json.dumps({"at": off_start.isoformat().replace("+00:00", "Z"), "recording": "off"}) + "\n"
            + json.dumps({"at": off_end.isoformat().replace("+00:00", "Z"), "recording": "on"}) + "\n"
        )

        events.update_events()
        merged = events.read_day_events(day)
        self.assertEqual(merged["stars"], [star_ms])
        self.assertEqual(merged["battery"], [batt_row])
        self.assertEqual(merged["motion"], [motion_row])
        self.assertEqual(len(merged["off"]), 1)


class VoicesTests(MacTempCase):
    def _seed_clip(self, audio_rel: str) -> None:
        config.VOICES_DIR.mkdir(parents=True, exist_ok=True)
        p_alice = [1.0, 0.0, 0.0, 0.0]
        p_bob = [0.0, 1.0, 0.0, 0.0]
        store = {
            "next": 3,
            "people": {},
            "voices": {
                "Voice 1": {"prints": [p_alice]},
                "Voice 2": {"prints": [p_bob]},
            },
            "aliases": {},
            "checks": [],
            "channel": {"sum": None, "count": 0},
        }
        all_lines = {
            audio_rel: {
                "clusters": {"S1": p_alice, "S2": p_bob},
                "voices": {"S1": "Voice 1", "S2": "Voice 2"},
                "lines": [
                    {"start": 0.0, "end": 4.0, "cluster": "S1", "text": "Hello from Alice", "print": p_alice, "name": "Voice 1"},
                    {"start": 5.0, "end": 9.0, "cluster": "S2", "text": "Hello from Bob", "print": p_bob, "name": "Voice 2"},
                ],
            }
        }
        (config.VOICES_DIR / "voices.json").write_text(json.dumps(store))
        (config.VOICES_DIR / "lines.json").write_text(json.dumps(all_lines))
        journal.append_entry(
            dt.datetime(2026, 12, 1, 10, 0, 0),
            12.0,
            "**Voice 1:** Hello from Alice\n**Voice 2:** Hello from Bob",
            audio_rel,
        )

    def test_name_voice_set_me_and_undo(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)

        voices.name_voice("Voice 1", "Alice")
        voices.name_voice("Voice 2", "Bob")
        entries = journal.read_day("2026-12-01")
        self.assertIn("**Alice:** Hello from Alice", entries[0]["text"])
        self.assertIn("**Bob:** Hello from Bob", entries[0]["text"])

        # Setting `me` puts Bob first in cast
        voices.set_me("Bob")
        self.assertEqual(voices.me(), "Bob")
        self.assertEqual(voices.cast()[0], "Bob")

        # Checking a line then undoing restores the previous label in both lines.json and Markdown
        voices.check_lines(rel, [0], "Charlie")
        self.assertIn("**Charlie:** Hello from Alice", journal.read_day("2026-12-01")[0]["text"])
        voices.undo()
        self.assertIn("**Alice:** Hello from Alice", journal.read_day("2026-12-01")[0]["text"])

    def test_day_views_reuse_the_parsed_lines_until_they_change(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)

        with mock.patch.object(voices, "load_lines", wraps=voices.load_lines) as parsed:
            first = journal.read_day("2026-12-01", with_lines=True)
            journal.read_day("2026-12-01", with_lines=True)
            voices.cast()
            voices.tidy()
            self.assertEqual(parsed.call_count, 1)
        self.assertEqual([line["name"] for line in first[0]["lines"]], ["Voice 1", "Voice 2"])
        self.assertNotIn("print", voices.display_lines()[rel]["lines"][0])

        voices.name_voice("Voice 1", "Alice")
        with mock.patch.object(voices, "load_lines", wraps=voices.load_lines) as parsed:
            renamed = journal.read_day("2026-12-01", with_lines=True)
            self.assertEqual(parsed.call_count, 0)
        self.assertEqual(renamed[0]["lines"][0]["name"], "Alice")

        edited = json.loads((config.VOICES_DIR / "lines.json").read_text())
        edited[rel]["lines"][1]["text"] = "Hello again from Bob"
        (config.VOICES_DIR / "lines.json").write_text(json.dumps(edited))
        self.assertEqual(voices.clip_lines(rel)[1]["text"], "Hello again from Bob")


class PipelineTests(MacTempCase):
    def test_receive_capture_verification_and_ledger(self) -> None:
        blob = b"\x0a\x03abc"
        digest = hashlib.sha256(blob).hexdigest()

        # Bad filename
        self.assertEqual(pipeline.receive_capture("../evil.bin", blob, digest), (400, False))
        # Bad checksum
        self.assertEqual(pipeline.receive_capture("cap1.bin", blob, "0" * 64), (422, False))
        # Valid first upload
        self.assertEqual(pipeline.receive_capture("cap1.bin", blob, digest), (201, True))
        self.assertEqual((config.INBOX_DIR / "cap1.bin").read_bytes(), blob)
        # Idempotent replay
        self.assertEqual(pipeline.receive_capture("cap1.bin", blob, digest), (201, False))
        # Same filename with different bytes -> conflict
        other = b"\x0a\x03xyz"
        self.assertEqual(pipeline.receive_capture("cap1.bin", other, hashlib.sha256(other).hexdigest()), (409, False))

    def test_phone_status_and_recording_state_dedup(self) -> None:
        changed = pipeline.update_phone_status(json.dumps({
            "updated": "2026-12-01T10:00:00Z", "connected": True, "battery": 88, "recording": "on"
        }).encode())
        self.assertTrue(changed)
        # Repeating same state should not append a second line
        changed_again = pipeline.update_phone_status(json.dumps({
            "updated": "2026-12-01T10:01:00Z", "connected": True, "battery": 87, "recording": "on"
        }).encode())
        self.assertFalse(changed_again)
        # Flipping off appends and signals events refresh
        flipped = pipeline.update_phone_status(json.dumps({
            "updated": "2026-12-01T10:05:00Z", "connected": True, "battery": 86, "recording": "off"
        }).encode())
        self.assertTrue(flipped)
        self.assertEqual(len(config.RECORDING_STATES.read_text().splitlines()), 2)

        st = pipeline.current_status(syncing=True)
        self.assertTrue(st["syncing"])
        self.assertTrue(st["connected"])
        self.assertEqual(st["battery"], 86)


    def test_sound_labels_are_not_speech(self) -> None:
        for noise in (
            "(mumbling) (mumbling) (mumbling) (machine whirring)",
            "[BLANK_AUDIO]",
            "*Dramatic Music*",
            "(keyboard clicking) um, okay",
        ):
            self.assertFalse(pipeline.heard_words(noise), noise)
        self.assertTrue(pipeline.heard_words("(mumbling) I'll call you tomorrow"))
        self.assertTrue(pipeline.heard_words("Let's grab coffee later."))

    def test_speaker_names_are_not_spoken_words(self) -> None:
        labelled = "**Alex Kim:** We should book the train.\n**Sam:** Before Friday."
        self.assertEqual(pipeline.without_speakers(labelled), "We should book the train. Before Friday.")
        self.assertFalse(pipeline.heard_words(pipeline.without_speakers("**Alex Kim:** (mumbling)")))


class SyncRunTests(MacTempCase):
    """`run_sync` against a stand-in decoder, with the transcriber replaced per test."""

    SPOKEN = "We should book the train before Friday."

    def setUp(self) -> None:
        super().setUp()
        children.allow()
        self.decoded: list[dt.datetime] = []
        patcher = mock.patch.object(children, "run", side_effect=self._helper)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _helper(self, cmd, timeout=None, check=False):
        args = [str(part) for part in cmd]
        if "decode" in args:
            run_dir = Path(args[-1]).parent
            recordings = []
            for i, start in enumerate(self.decoded):
                (run_dir / f"cap.{i}.opus").write_bytes(b"OggS")
                recordings.append({
                    "file": f"cap.{i}.opus",
                    "recording_index": i,
                    "first_chunk": {"absolute_timestamp_ms": int(start.timestamp() * 1000)},
                })
            (run_dir / "cap.opus.manifest.json").write_text(json.dumps({"recordings": recordings}))
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == str(config.FFPROBE):
            return subprocess.CompletedProcess(args, 0, "12.0\n", "")
        raise AssertionError(f"unexpected helper: {args}")

    def _upload(self, name: str, *starts: dt.datetime) -> None:
        self.decoded = list(starts)
        blob = name.encode()
        self.assertEqual(pipeline.receive_capture(name, blob, hashlib.sha256(blob).hexdigest()), (201, True))

    def _journaled(self, day: str = "2026-12-01") -> list[str]:
        return [entry["audio"] for entry in journal.read_day(day)]

    def _runs(self) -> list[str]:
        return sorted(d.name for d in config.RUNS_DIR.iterdir())

    def test_skips_noise_and_journals_speech(self) -> None:
        self._upload("a.bin", dt.datetime(2026, 12, 1, 9, 0, 0), dt.datetime(2026, 12, 1, 9, 5, 0))
        heard = iter(["(mumbling) (mumbling) (machine whirring)", self.SPOKEN])
        with mock.patch.object(pipeline, "transcribe", side_effect=lambda _opus: next(heard)):
            self.assertTrue(pipeline.run_sync())

        self.assertEqual(self._journaled(), ["data/audio/2026-12-01/090500.opus"])
        self.assertTrue((config.AUDIO_DIR / "2026-12-01/090000.opus").exists())
        self.assertFalse(pipeline.pending_work())
        self.assertIsNone(pipeline.load_status()["last_error"])

    def test_stopped_sync_continues_where_it_left_off(self) -> None:
        self._upload(
            "a.bin",
            dt.datetime(2026, 12, 1, 9, 0, 0),
            dt.datetime(2026, 12, 1, 9, 5, 0),
            dt.datetime(2026, 12, 1, 9, 10, 0),
        )

        def stopped_on_second(opus: Path) -> str:
            if opus.name == "090500.opus":
                raise children.Stopped
            return self.SPOKEN

        with mock.patch.object(pipeline, "transcribe", side_effect=stopped_on_second):
            self.assertFalse(pipeline.run_sync())
        self.assertEqual(self._journaled(), ["data/audio/2026-12-01/090000.opus"])
        self.assertTrue((config.AUDIO_DIR / "2026-12-01/090500.opus").exists())
        self.assertTrue(pipeline.pending_work())

        with mock.patch.object(pipeline, "transcribe", return_value=self.SPOKEN) as transcribe:
            self.assertTrue(pipeline.run_sync())
        self.assertEqual([call.args[0].name for call in transcribe.call_args_list], ["090500.opus", "091000.opus"])
        self.assertEqual(
            self._journaled(),
            [f"data/audio/2026-12-01/{name}.opus" for name in ("090000", "090500", "091000")],
        )
        self.assertFalse(pipeline.pending_work())

    def test_captures_return_to_the_inbox_when_stopped_before_decoding(self) -> None:
        stranded = config.RUNS_DIR / "20261201-090000-000000/incoming"
        stranded.mkdir(parents=True)
        (stranded / "a.bin").write_bytes(b"a.bin")
        self.decoded = [dt.datetime(2026, 12, 1, 9, 0, 0)]
        self.assertTrue(pipeline.pending_work())

        with mock.patch.object(pipeline, "transcribe", return_value=self.SPOKEN):
            self.assertTrue(pipeline.run_sync())
        self.assertEqual(self._journaled(), ["data/audio/2026-12-01/090000.opus"])
        self.assertFalse(stranded.parent.exists())
        self.assertFalse(pipeline.pending_work())

    def test_one_failing_recording_is_retried_then_set_aside(self) -> None:
        self._upload("a.bin", dt.datetime(2026, 12, 1, 9, 0, 0), dt.datetime(2026, 12, 1, 9, 5, 0))

        def broken_first(opus: Path) -> str:
            if opus.name == "090000.opus":
                raise RuntimeError("transcriber crashed")
            return self.SPOKEN

        with mock.patch.object(pipeline, "transcribe", side_effect=broken_first) as transcribe:
            self.assertTrue(pipeline.run_sync())
            self.assertEqual(self._journaled(), ["data/audio/2026-12-01/090500.opus"])
            self.assertIn("trying again", pipeline.load_status()["last_error"])
            self.assertTrue(pipeline.pending_work())

            for _ in range(pipeline.MAX_ATTEMPTS - 1):
                self.assertTrue(pipeline.run_sync())
            self.assertEqual(transcribe.call_count, pipeline.MAX_ATTEMPTS + 1)

        self.assertFalse(pipeline.pending_work())
        self.assertIn("could not be transcribed", pipeline.load_status()["last_error"])
        kept = self._runs()
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].endswith("-KEEP"))
        self.assertTrue((config.RUNS_DIR / kept[0] / "cap.bin").exists())
        self.assertEqual(self._journaled(), ["data/audio/2026-12-01/090500.opus"])

    def test_labelled_noise_and_stock_phrases_are_skipped(self) -> None:
        self._upload("a.bin", dt.datetime(2026, 12, 1, 9, 0, 0), dt.datetime(2026, 12, 1, 9, 5, 0))
        heard = iter(["**Alex Kim:** (mumbling)", "**Voice 1:** Thank you."])
        with mock.patch.object(pipeline, "transcribe", side_effect=lambda _opus: next(heard)):
            self.assertTrue(pipeline.run_sync())
        self.assertEqual(self._journaled(), [])

    def test_same_second_recordings_keep_separate_files(self) -> None:
        at = dt.datetime(2026, 12, 1, 9, 0, 0)
        self._upload("a.bin", at, at)
        with mock.patch.object(pipeline, "transcribe", return_value=self.SPOKEN):
            self.assertTrue(pipeline.run_sync())
        audio = sorted(f.name for f in (config.AUDIO_DIR / "2026-12-01").iterdir())
        self.assertEqual(len(audio), 2)
        self.assertEqual(len(self._journaled()), 2)


class ChildrenTests(unittest.TestCase):
    def setUp(self) -> None:
        children.allow()
        self.addCleanup(children.allow)

    def test_helpers_leave_the_terminal_process_group(self) -> None:
        out = children.run(["/bin/sh", "-c", "ps -o pgid= -p $$"], timeout=10, check=True)
        self.assertNotEqual(int(out.stdout), os.getpgrp())

    def test_stop_all_ends_a_running_helper_and_refuses_new_ones(self) -> None:
        outcome: list[object] = []

        def long_helper() -> None:
            try:
                outcome.append(children.run(["/bin/sleep", "30"]))
            except children.Stopped as stopped:
                outcome.append(stopped)

        worker = threading.Thread(target=long_helper)
        worker.start()
        deadline = time.monotonic() + 5
        while not children._running and time.monotonic() < deadline:
            time.sleep(0.01)
        children.stop_all()
        worker.join(timeout=5)

        self.assertFalse(worker.is_alive())
        self.assertIsInstance(outcome[0], children.Stopped)
        with self.assertRaises(children.Stopped):
            children.run(["/bin/echo", "hello"])
        children.allow()
        self.assertEqual(children.run(["/bin/echo", "hello"]).stdout, "hello\n")

    def test_stop_all_kills_a_helper_that_ignores_the_request(self) -> None:
        stopped = threading.Event()

        def stubborn_helper() -> None:
            try:
                children.run(["/bin/sh", "-c", 'trap "" TERM; /bin/sleep 30'])
            except children.Stopped:
                stopped.set()

        worker = threading.Thread(target=stubborn_helper)
        worker.start()
        deadline = time.monotonic() + 5
        while not children._running and time.monotonic() < deadline:
            time.sleep(0.01)
        group = next(iter(children._running)).pid
        time.sleep(0.2)
        children.stop_all(grace=0.3)
        worker.join(timeout=5)

        self.assertTrue(stopped.is_set())
        with self.assertRaises(ProcessLookupError):
            os.killpg(group, 0)


class SyncCoordinatorTests(MacTempCase):
    def test_debounces_sync_and_reports_live_syncing_state(self) -> None:
        started = threading.Event()
        release = threading.Event()
        done = threading.Event()
        events_called = threading.Event()

        def fake_sync():
            started.set()
            release.wait(timeout=2)
            return True

        def fake_events():
            events_called.set()
            done.set()
            return 0

        coord = server.SyncCoordinator(debounce_seconds=0.05)
        coord.start()
        try:
            with mock.patch.object(pipeline, "run_sync", side_effect=fake_sync) as sync_mock, \
                 mock.patch.object(events, "update_events", side_effect=fake_events):
                coord.schedule_sync()
                coord.schedule_sync()
                self.assertTrue(started.wait(timeout=2))
                self.assertTrue(coord.syncing)
                release.set()
                self.assertTrue(done.wait(timeout=2))
                deadline = time.monotonic() + 1.0
                while coord.syncing and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertFalse(coord.syncing)
                self.assertEqual(sync_mock.call_count, 1)
                self.assertTrue(events_called.is_set())
        finally:
            coord.stop()


class ServerStartTests(MacTempCase):
    def test_start_picks_up_an_interrupted_sync(self) -> None:
        unfinished = config.RUNS_DIR / "20261201-090000-000000"
        unfinished.mkdir(parents=True)
        (unfinished / pipeline.PLAN).write_text(json.dumps({"decoded": 1, "recordings": []}))
        synced = threading.Event()

        with mock.patch.object(pipeline, "run_sync", side_effect=lambda: synced.set()), \
             mock.patch.object(events, "update_events"):
            srv = server.PendantServer(ui_port=0, receiver_port=0, allowed_logins={"owner@example.com"})
            srv.start()
            try:
                self.assertTrue(synced.wait(timeout=2))
            finally:
                srv.stop()


class ServerIntegrationTests(MacTempCase):
    def setUp(self) -> None:
        super().setUp()
        self.srv = server.PendantServer(
            ui_port=0,
            receiver_port=0,
            allowed_logins={"owner@example.com"},
            debounce_seconds=0.05,
        )
        self.srv.start()

    def tearDown(self) -> None:
        self.srv.stop()
        super().tearDown()

    def _req(self, port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def test_receiver_auth_health_upload_and_journal(self) -> None:
        # Health is unauthenticated
        code, _, data = self._req(self.srv.receiver_port, "GET", "/health")
        self.assertEqual((code, data), (200, b"ok"))

        # Missing or wrong Tailscale login is rejected
        code, _, _ = self._req(self.srv.receiver_port, "GET", "/journal/days")
        self.assertEqual(code, 403)
        code, _, _ = self._req(self.srv.receiver_port, "GET", "/journal/days", headers={"Tailscale-User-Login": "other@example.com"})
        self.assertEqual(code, 403)

        auth = {"Tailscale-User-Login": "owner@example.com"}

        # Seed a journal entry and verify direct in-process journal reads
        journal.append_entry(dt.datetime(2026, 12, 1, 11, 20, 0), 25.0, "Testing the unified server.", "data/audio/2026-12-01/112000.opus")
        code, _, data = self._req(self.srv.receiver_port, "GET", "/journal/days", headers=auth)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data), [{"day": "2026-12-01", "count": 1, "seconds": 25}])

        code, _, data = self._req(self.srv.receiver_port, "GET", "/journal/search?q=unified", headers=auth)
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(data)), 1)

        # PUT /status immediately surfaces in UI /api/status
        payload = json.dumps({"updated": "2026-12-01T11:25:00Z", "connected": True, "battery": 74, "recording": "on"}).encode()
        code, _, _ = self._req(self.srv.receiver_port, "PUT", "/status", body=payload, headers=auth)
        self.assertEqual(code, 204)

        code, _, data = self._req(self.srv.ui_port, "GET", "/api/status")
        self.assertEqual(code, 200)
        st = json.loads(data)
        self.assertTrue(st["connected"])
        self.assertEqual(st["battery"], 74)
        self.assertEqual(st["phone"]["battery"], 74)

        # Capture upload triggers verification & ledger
        blob = b"fake-capture-bytes"
        digest = hashlib.sha256(blob).hexdigest()
        with mock.patch.object(self.srv.coordinator, "schedule_sync") as sched:
            code, _, _ = self._req(
                self.srv.receiver_port,
                "PUT",
                "/captures/test-capture.bin",
                body=blob,
                headers={**auth, "X-Sha256": digest},
            )
            self.assertEqual(code, 201)
            sched.assert_called_once()

    def test_ui_security_ranges_and_me_endpoint(self) -> None:
        # Host spoofing & cross-origin POST are rejected
        code, _, _ = self._req(self.srv.ui_port, "GET", "/api/days", headers={"Host": "evil.example"})
        self.assertEqual(code, 403)
        code, _, _ = self._req(
            self.srv.ui_port,
            "POST",
            "/api/sync",
            body=b"{}",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(code, 403)

        # Local UI serves HTML
        code, _, data = self._req(self.srv.ui_port, "GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"<title>Pendant</title>", data)

        # Byte Range handling on /audio/...
        clip = config.AUDIO_DIR / "2026-12-01/112000.opus"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b"0123456789")
        code, headers, data = self._req(self.srv.ui_port, "GET", "/audio/data/audio/2026-12-01/112000.opus", headers={"Range": "bytes=2-5"})
        self.assertEqual(code, 206)
        self.assertEqual(data, b"2345")
        self.assertEqual(headers.get("Content-Range"), "bytes 2-5/10")

        code, _, _ = self._req(self.srv.ui_port, "GET", "/audio/data/audio/2026-12-01/112000.opus", headers={"Range": "bytes=99-120"})
        self.assertEqual(code, 416)

        # POST /api/voices/me persists and reflects on both UI and Receiver
        code, _, data = self._req(self.srv.ui_port, "POST", "/api/voices/me", body=json.dumps({"name": "Alex"}).encode())
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data), {"me": "Alex"})

        code, _, data = self._req(self.srv.receiver_port, "GET", "/journal/voices", headers={"Tailscale-User-Login": "owner@example.com"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)["me"], "Alex")


if __name__ == "__main__":
    unittest.main()
