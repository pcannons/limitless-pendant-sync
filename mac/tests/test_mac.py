"""Unit and integration tests for the Mac backend.

Run from `mac/` after setup.sh: `.venv/bin/python -m unittest discover -s tests`.
"""
import collections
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
import mac_audio
import pipeline
import server
import subprocess
import threading
import time
import voices
import wave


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
            "MAC_DIR": self.root / "data/mac",
            "MODELS_DIR": self.root / "models",
            "CED_MODEL_DIR": self.root / "models/ced",
            "LOGS_DIR": self.root / "logs",
            "STATUS_JSON": self.root / "status.json",
            "PHONE_STATUS": self.root / "data/phone-status.json",
            "MAC_STATUS": self.root / "data/mac-status.json",
            "PLAYING_LOG": self.root / "data/playing.jsonl",
            "RECORDING_STATES": self.root / "data/recording-state.jsonl",
            "LEDGER": self.root / "data/received.txt",
            "SYNC_LOCK": self.root / ".sync.lock",
            "JOURNAL_LOCK": self.root / "data/.journal.lock",
            "EVENTS_LOCK": self.root / "data/.events.lock",
            "MAC_LOCK": self.root / "data/.mac.lock",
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

    def test_source_comment_sanitized_parsed_and_preserved_on_rewrite(self) -> None:
        t1 = dt.datetime(2026, 12, 1, 15, 0, 0)
        rel = "data/audio/2026-12-01/150000-chrome.opus"
        self.assertTrue(
            journal.append_entry(
                t1,
                30.0,
                "Original transcript line.",
                rel,
                source="Mac · Google Chrome · Talk -->\n\n## 23:59 (9s) --!> Part 2 · https://example.com/watch?v=ab--cd",
            )
        )
        entries = journal.read_day("2026-12-01")
        self.assertEqual(len(entries), 1)
        self.assertEqual(
            entries[0]["from"],
            "Mac · Google Chrome · Talk -> ## 23:59 (9s) -!> Part 2 · https://example.com/watch?v=ab--cd",
        )

        with journal.locked():
            touched = journal.rewrite_entries({rel: "**Host:** Original transcript line."})
        self.assertEqual(touched, 1)
        after = journal.read_day("2026-12-01")
        self.assertEqual(after[0]["text"], "**Host:** Original transcript line.")
        self.assertEqual(after[0]["from"], entries[0]["from"])

    def test_a_recording_that_arrives_late_is_written_in_time_order(self) -> None:
        day = lambda h, m, s=0: dt.datetime(2026, 12, 1, h, m, s)
        journal.append_entry(day(15, 2), 240.0, "The call.", "data/audio/2026-12-01/150200-call.opus", source="Mac · call in FaceTime")
        journal.append_entry(day(18, 25), 13.0, "Dinner.", "data/audio/2026-12-01/182500.opus")
        journal.append_entry(day(14, 50), 30.0, "Before the call.", "data/audio/2026-12-01/145000.opus")
        journal.append_entry(day(15, 2, 30), 20.0, "During the call.", "data/audio/2026-12-01/150230.opus")

        entries = journal.read_day("2026-12-01")
        self.assertEqual([e["text"] for e in entries], ["Before the call.", "The call.", "During the call.", "Dinner."])
        self.assertEqual(entries[1]["from"], "Mac · call in FaceTime")
        written = (config.JOURNAL_DIR / "2026-12-01.md").read_text()
        self.assertEqual(written.count("\n\n## "), 4)
        self.assertNotIn("\n\n\n", written)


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
        voices.prepare()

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

    def test_voiceprints_move_out_of_a_lines_file_from_an_earlier_version(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)
        before = json.loads((config.VOICES_DIR / "lines.json").read_text())
        (config.VOICES_DIR / "undo").mkdir()
        shutil.copyfile(config.VOICES_DIR / "lines.json", config.VOICES_DIR / "undo/lines.json")

        voices.prepare()

        for name in ("lines.json", "undo/lines.json"):
            clip = json.loads((config.VOICES_DIR / name).read_text())[rel]
            self.assertEqual(clip["clusters"], {"S1": 0, "S2": 1})
            self.assertEqual([line["print"] for line in clip["lines"]], [0, 1])
            self.assertEqual([line["text"] for line in clip["lines"]], ["Hello from Alice", "Hello from Bob"])
        self.assertEqual(len(voices._print_rows()), 2)
        self.assertEqual(voices._print(1), before[rel]["lines"][1]["print"])
        self.assertIsNone(voices._print(2))

        voices.name_voice("Voice 1", "Alice")
        self.assertEqual([line["name"] for line in voices.clip_lines(rel)], ["Alice", "Voice 2"])

    def test_added_voiceprints_follow_the_last_whole_row(self) -> None:
        config.VOICES_DIR.mkdir(parents=True, exist_ok=True)
        with voices.locked():
            self.assertEqual(voices._keep_prints([[0.5, 0.0, 0.0, 0.25], [0.0, 1.0, 0.0, 0.0]]), [0, 1])
            with (config.VOICES_DIR / "prints.f32").open("ab") as torn:
                torn.write(b"\x00" * 6)
            self.assertEqual(voices._keep_prints([[0.0, 0.0, 0.12345, 0.0]]), [2])
            with self.assertRaises(ValueError):
                voices._keep_prints([[1.0, 0.0]])
        self.assertEqual(voices._print(0), [0.5, 0.0, 0.0, 0.25])
        self.assertEqual(voices._print(2), [0.0, 0.0, 0.12345, 0.0])

    def test_converting_again_reuses_the_stored_voiceprints(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)
        earlier = (config.VOICES_DIR / "lines.json").read_text()
        voices.prepare()
        converted = (config.VOICES_DIR / "lines.json").read_text()

        (config.VOICES_DIR / "lines.json").write_text(earlier)
        voices.prepare()

        self.assertEqual((config.VOICES_DIR / "lines.json").read_text(), converted)
        self.assertEqual(len(voices._print_rows()), 2)

    def test_a_line_without_any_voiceprint_keeps_its_voice_group(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_voices(
            {"next": 2, "people": {"Alice": {"seed": [], "checked": [[1.0, 0.0, 0.0, 0.0]]}}, "voices": {"Voice 1": {"prints": []}}},
            {rel: {
                "clusters": {},
                "voices": {"S1": "Voice 1"},
                "lines": [{"start": 0.0, "end": 0.6, "cluster": "S1", "text": "Okay", "print": None, "name": "Alice"}],
            }},
            {rel: "**Alice:** Okay"},
        )

        self.assertEqual(voices.relabel_all(), {"changed": 1})

        self.assertEqual([line["name"] for line in voices.clip_lines(rel)], ["Voice 1"])

    def _assign_first_seconds(self, rel: str, transcribe_files) -> list[dict]:
        audio = config.HOME / rel
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(b"")
        silence = (voices.np.zeros(voices.RATE * 10, dtype="float32"), voices.RATE)
        with mock.patch.object(voices.subprocess, "run"), \
                mock.patch("soundfile.read", return_value=silence), mock.patch("soundfile.write"), \
                mock.patch.object(voices, "voiceprint", side_effect=[[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]):
            return voices.assign_range(rel, 0.0, 2.0, "Carol", transcribe_files)

    def test_a_selected_range_is_heard_again_before_the_lock_is_taken(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)
        lock_held = []

        def transcribe_files(paths):
            lock_held.append(journal._held)
            return ["from Alice", "Hello"]

        lines = self._assign_first_seconds(rel, transcribe_files)

        self.assertEqual(lock_held, [False])
        self.assertEqual(
            [(line["name"], line["text"], line["checked"]) for line in lines],
            [("Carol", "Hello", True), ("Voice 1", "from Alice", False), ("Voice 2", "Hello from Bob", False)],
        )
        self.assertEqual(voices.load_store()["people"]["Carol"]["checked"], [[0.0, 0.0, 1.0, 0.0]])
        self.assertEqual(
            journal.read_day("2026-12-01")[0]["text"],
            "**Carol:** Hello\n**Voice 1:** from Alice\n**Voice 2:** Hello from Bob",
        )

    def test_a_selected_range_is_refused_if_the_recording_changed_meanwhile(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        self._seed_clip(rel)

        def transcribe_files(paths):
            voices.check_lines(rel, [1], "Bob")
            return ["from Alice", "Hello"]

        with self.assertRaises(ValueError):
            self._assign_first_seconds(rel, transcribe_files)

        self.assertEqual([line["name"] for line in voices.clip_lines(rel)], ["Voice 1", "Bob"])

    def _seed_voices(self, store: dict, all_lines: dict, entries: dict[str, str]) -> None:
        config.VOICES_DIR.mkdir(parents=True, exist_ok=True)
        empty = {"next": 1, "people": {}, "voices": {}, "aliases": {}, "checks": [], "channel": {"sum": None, "count": 0}}
        (config.VOICES_DIR / "voices.json").write_text(json.dumps(empty | store))
        (config.VOICES_DIR / "lines.json").write_text(json.dumps(all_lines))
        for minute, (rel, text) in enumerate(entries.items()):
            journal.append_entry(dt.datetime(2026, 12, 1, 10, minute, 0), 12.0, text, rel)

    def test_a_line_keeps_a_name_only_if_its_own_voice_resembles_the_person(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        alice, like_alice, stranger = [1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]
        self._seed_voices(
            {"people": {"Alice": {"seed": [], "checked": [alice]}}},
            {rel: {
                "clusters": {"S1": alice},
                "voices": {},
                "lines": [
                    {"start": 0.0, "end": 4.0, "cluster": "S1", "text": "Sounds like Alice", "print": like_alice, "name": "Alice"},
                    {"start": 5.0, "end": 9.0, "cluster": "S1", "text": "Someone else speaks", "print": stranger, "name": "Alice"},
                    {"start": 9.2, "end": 9.8, "cluster": "S1", "text": "Okay", "print": None, "name": "Alice"},
                ],
            }},
            {rel: "**Alice:** Sounds like Alice Someone else speaks Okay"},
        )

        self.assertEqual(voices.relabel_all(), {"changed": 1})

        self.assertEqual([line["name"] for line in voices.clip_lines(rel)], ["Alice", "Voice 1", "Alice"])
        self.assertEqual(
            journal.read_day("2026-12-01")[0]["text"],
            "**Alice:** Sounds like Alice\n**Voice 1:** Someone else speaks\n**Alice:** Okay",
        )
        voices.undo()
        self.assertEqual([line["name"] for line in voices.clip_lines(rel)], ["Alice", "Alice", "Alice"])

    def test_naming_a_voice_group_checks_the_line_heard_and_leaves_its_other_lines_unnamed(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        alice, heard, other = [1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]
        group = [0.0, 0.0, 0.70711, 0.70711]
        self._seed_voices(
            {
                "next": 2,
                "people": {"Alice": {"seed": [], "checked": [alice] * voices.TRUST_CHECKED}},
                "voices": {"Voice 1": {"prints": [group]}},
            },
            {rel: {
                "clusters": {"S1": group},
                "voices": {"S1": "Voice 1"},
                "lines": [
                    {"start": 0.0, "end": 6.0, "cluster": "S1", "text": "This one gets played back", "print": heard, "name": "Voice 1"},
                    {"start": 7.0, "end": 10.0, "cluster": "S1", "text": "A different person here", "print": other, "name": "Voice 1"},
                ],
            }},
            {rel: "**Voice 1:** This one gets played back A different person here"},
        )
        question = voices.tidy()["questions"][0]
        self.assertEqual((question["kind"], question["voice"], question["i"]), ("voice", "Voice 1", 0))

        self.assertEqual(voices.tidy_answer(question, "Alice"), {"name": "Alice", "changed": 1})

        lines = voices.clip_lines(rel)
        self.assertEqual([(line["name"], line["checked"]) for line in lines], [("Alice", True), ("Voice 1", False)])
        self.assertEqual(
            journal.read_day("2026-12-01")[0]["text"],
            "**Alice:** This one gets played back\n**Voice 1:** A different person here",
        )
        self.assertEqual(voices.tidy()["questions"], [])

    def test_a_voice_group_marked_as_tv_or_room_keeps_that_label_on_every_line(self) -> None:
        rel = "data/audio/2026-12-01/100000.opus"
        tv, heard, other = [1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]
        group = [0.0, 0.0, 0.70711, 0.70711]
        self._seed_voices(
            {
                "next": 2,
                "people": {voices.BACKGROUND: {"seed": [], "checked": [tv] * voices.TRUST_CHECKED}},
                "voices": {"Voice 1": {"prints": [group]}},
            },
            {rel: {
                "clusters": {"S1": group},
                "voices": {"S1": "Voice 1"},
                "lines": [
                    {"start": 0.0, "end": 6.0, "cluster": "S1", "text": "A presenter reads the news", "print": heard, "name": "Voice 1"},
                    {"start": 7.0, "end": 10.0, "cluster": "S1", "text": "Then a second presenter", "print": other, "name": "Voice 1"},
                ],
            }},
            {rel: "**Voice 1:** A presenter reads the news Then a second presenter"},
        )

        voices.tidy_answer(voices.tidy()["questions"][0], voices.BACKGROUND)

        self.assertEqual(
            [(line["name"], line["checked"]) for line in voices.clip_lines(rel)],
            [(voices.BACKGROUND, True), (voices.BACKGROUND, False)],
        )

    def test_non_call_mac_audio_excludes_wearer_while_calls_keep_wearer(self) -> None:
        config.VOICES_DIR.mkdir(parents=True, exist_ok=True)
        p_me = [1.0, 0.0, 0.0, 0.0]
        p_other = [0.0, 1.0, 0.0, 0.0]
        chrome_rel = "data/audio/2026-12-01/140000-chrome.opus"
        call_rel = "data/audio/2026-12-01/140500-call.opus"
        pendant_dup_rel = "data/audio/2026-12-01/141000-20261201-141000-0.opus"
        store = {
            "next": 1,
            "me": "Alex",
            "people": {
                "Alex": {"seed": [p_me], "checked": []},
                "Sam": {"seed": [p_other], "checked": []},
            },
            "voices": {},
            "aliases": {},
            "checks": [],
            "channel": {"sum": None, "count": 0},
        }
        all_lines = {
            rel: {
                "clusters": {"S1": p_me},
                "voices": {},
                "lines": [{"start": 0.0, "end": 4.0, "cluster": "S1", "text": "Hello there", "print": p_me, "name": "Voice 1"}],
            }
            for rel in (chrome_rel, call_rel, pendant_dup_rel)
        }
        (config.VOICES_DIR / "voices.json").write_text(json.dumps(store))
        (config.VOICES_DIR / "lines.json").write_text(json.dumps(all_lines))

        with voices.locked():
            voices._relabel(voices.load_store(), voices.load_lines())

        self.assertNotEqual(voices.clip_lines(chrome_rel)[0]["name"], "Alex")
        self.assertEqual(voices.clip_lines(call_rel)[0]["name"], "Alex")
        self.assertEqual(voices.clip_lines(pendant_dup_rel)[0]["name"], "Alex")


class MacAudioTests(MacTempCase):
    def test_playing_tab_picks_longest_audible_tab(self) -> None:
        config.PLAYING_LOG.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"t": 100.0, "tab": 1, "audible": True, "title": "Short Clip", "url": "https://example.com/short"},
            {"t": 105.0, "tab": 1, "audible": False, "title": "Short Clip", "url": "https://example.com/short"},
            {"t": 110.0, "tab": 2, "audible": True, "title": "Deep Dive Talk", "url": "https://youtube.com/watch?v=123"},
            {"t": 140.0, "tab": 2, "audible": False, "title": "Deep Dive Talk", "url": "https://youtube.com/watch?v=123"},
        ]
        config.PLAYING_LOG.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.assertEqual(
            mac_audio.playing_tab(100.0, 150.0),
            "Deep Dive Talk · https://youtube.com/watch?v=123",
        )
        self.assertEqual(mac_audio.playing_tab(200.0, 220.0), "")

    def test_pieces_splits_long_wav_at_quiet_moment(self) -> None:
        import numpy as np

        wav_path = self.root / "long.wav"
        rate = 16000
        total_sec = 360
        samples = np.full(rate * total_sec, 12000, dtype=np.int16)
        # Put a 2-second quiet dip right at 240s (inside [180s, 300s] search window)
        samples[240 * rate: 242 * rate] = 0
        with wave.open(str(wav_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(samples.tobytes())

        cuts = mac_audio.pieces(wav_path)
        self.assertEqual(len(cuts), 2)
        self.assertEqual(cuts[0][0], 0.0)
        self.assertGreaterEqual(cuts[0][1], 240.0)
        self.assertLessEqual(cuts[0][1], 242.0)
        self.assertEqual(cuts[1][0], cuts[0][1])
        self.assertAlmostEqual(cuts[1][1], 360.0, places=2)

    def test_transcribe_closed_journals_chrome_recording_with_source(self) -> None:
        children.allow()
        start_ts = dt.datetime(2026, 12, 1, 14, 30, 0).timestamp()
        folder = config.MAC_DIR / "20261201-143000-com_google_Chrome"
        folder.mkdir(parents=True)
        # Generate a 4-second synthetic audio file so ffmpeg mixes and encodes cleanly
        track = folder / "mac.m4a"
        res = subprocess.run(
            [config.FFMPEG, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
             "-c:a", "aac", str(track)],
            capture_output=True,
        )
        self.assertEqual(res.returncode, 0)
        (folder / "segment.json").write_text(json.dumps({
            "app": "com.google.Chrome",
            "name": "Google Chrome",
            "started": start_ts,
            "ended": start_ts + 4.0,
            "first": {"mac": start_ts},
            "call_apps": [],
        }))
        config.PLAYING_LOG.parent.mkdir(parents=True, exist_ok=True)
        config.PLAYING_LOG.write_text(json.dumps({
            "t": start_ts - 1.0, "tab": 7, "audible": True,
            "title": "Systems Design Talk", "url": "https://example.com/talk",
        }) + "\n")

        with mock.patch.object(pipeline, "transcribe", return_value="Here is how local transcription works end to end."):
            kept = mac_audio.transcribe_closed()

        self.assertEqual(kept, 1)
        self.assertEqual(list(config.MAC_DIR.iterdir()), [])

        entries = journal.read_day("2026-12-01")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["audio"], "data/audio/2026-12-01/143000-chrome.opus")
        self.assertEqual(
            entries[0]["from"],
            "Mac · Google Chrome · Systems Design Talk · https://example.com/talk",
        )

    def _closed_recording(self, app: str, name: str, tracks: tuple[str, ...]) -> float:
        children.allow()
        began = dt.datetime(2026, 12, 1, 14, 30, 0).timestamp()
        folder = config.MAC_DIR / f"20261201-143000-{app.replace('.', '_')}"
        folder.mkdir(parents=True)
        for track in tracks:
            made = subprocess.run(
                [config.FFMPEG, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                 "-c:a", "aac", str(folder / f"{track}.m4a")],
                capture_output=True,
            )
            self.assertEqual(made.returncode, 0)
        (folder / "segment.json").write_text(json.dumps({
            "app": app, "name": name, "started": began, "ended": began + 4.0,
            "first": {track: began for track in tracks}, "call_apps": [],
        }))
        return began

    def test_a_call_leaves_no_raw_tracks_once_it_is_in_the_journal(self) -> None:
        self._closed_recording("com.apple.FaceTime", "FaceTime", ("mac", "mic"))

        with mock.patch.object(pipeline, "transcribe", return_value="Let us freeze the schema on Thursday then."):
            self.assertEqual(mac_audio.transcribe_closed(), 1)

        self.assertEqual(list(config.MAC_DIR.iterdir()), [])
        entry = journal.read_day("2026-12-01")[0]
        self.assertEqual((entry["audio"], entry["from"]), ("data/audio/2026-12-01/143000-call.opus", "Mac · call in FaceTime"))
        self.assertTrue((config.AUDIO_DIR / "2026-12-01/143000-call.opus").exists())

    def test_the_journal_playing_a_recording_back_is_not_recorded_again(self) -> None:
        began = self._closed_recording("com.apple.Safari", "Safari", ("mac",))

        with mock.patch.object(mac_audio, "_playback", collections.deque([began - 1.0])), \
                mock.patch.object(pipeline, "transcribe", return_value="Yesterday's conversation, heard again.") as heard:
            self.assertEqual(mac_audio.transcribe_closed(), 0)

        heard.assert_not_called()
        self.assertEqual(journal.read_day("2026-12-01"), [])
        self.assertEqual(list(config.MAC_DIR.iterdir()), [])

    def test_playback_share_counts_each_moment_once(self) -> None:
        with mock.patch.object(mac_audio, "_playback", collections.deque([100.0, 105.0, 110.0, 300.0])):
            self.assertAlmostEqual(mac_audio.playback_share(100.0, 120.0), 17 / 20)
            self.assertAlmostEqual(mac_audio.playback_share(200.0, 260.0), 0.0)
            self.assertAlmostEqual(mac_audio.playback_share(90.0, 100.0), 0.0)

    def test_a_tab_whose_stop_never_arrived_does_not_name_later_recordings(self) -> None:
        config.PLAYING_LOG.parent.mkdir(parents=True, exist_ok=True)
        stale = {"t": 1000.0, "tab": 1, "audible": True, "title": "Yesterday's Video", "url": "https://example.com/old"}
        still = [{"t": 5000.0 + 60 * i, "tab": 2, "audible": True, "title": "Long Talk", "url": "https://example.com/talk"} for i in range(10)]
        broken = [{"t": 5001.0, "tab": [], "audible": True, "title": "Broken"}, {"t": "soon", "tab": 3, "audible": True}]
        rows = [stale, *still[:1], *broken, *still[1:]]
        config.PLAYING_LOG.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")

        self.assertEqual(mac_audio.playing_tab(1000.0, 1100.0), "Yesterday's Video · https://example.com/old")
        self.assertEqual(mac_audio.playing_tab(3000.0, 3300.0), "")
        self.assertEqual(mac_audio.playing_tab(5200.0, 5500.0), "Long Talk · https://example.com/talk")
        self.assertEqual(mac_audio.playing_tab(9000.0, 9300.0), "")

    def test_tabs_are_noted_only_while_recording_is_on_and_dropped_after_a_day(self) -> None:
        playing = {"tab": 5, "audible": True, "title": "Podcast Ep 1", "url": "https://example.com/ep1"}
        self.assertFalse(mac_audio.record_playing(playing))
        self.assertFalse(config.PLAYING_LOG.exists())

        mac_audio.update_mac_status(json.dumps({"enabled": True}).encode())
        self.assertTrue(mac_audio.record_playing(playing))
        self.assertTrue(mac_audio.record_playing({"tab": 5, "audible": False, "title": "Podcast Ep 1", "url": "https://example.com/ep1"}))
        noted = [json.loads(line) for line in config.PLAYING_LOG.read_text().splitlines()]
        self.assertEqual([(e["tab"], e["audible"], e.get("url")) for e in noted], [(5, True, "https://example.com/ep1"), (5, False, None)])
        for malformed in ({"tab": [], "audible": True}, {"tab": True}, {"audible": True}, []):
            with self.assertRaises(ValueError):
                mac_audio.record_playing(malformed)

        old = {"t": time.time() - 2 * 86400, "tab": 9, "audible": True, "title": "Two days ago", "url": "https://example.com/old"}
        config.PLAYING_LOG.write_text(json.dumps(old) + "\n" + config.PLAYING_LOG.read_text())
        ten_minutes_ago = time.time() - 600
        os.utime(config.MAC_STATUS, (ten_minutes_ago, ten_minutes_ago))
        self.assertFalse(mac_audio.record_playing(playing))
        self.assertEqual([json.loads(line)["tab"] for line in config.PLAYING_LOG.read_text().splitlines()], [5, 5])

    def test_transcribe_closed_stops_cleanly_on_shutdown(self) -> None:
        folder = config.MAC_DIR / "20261201-150000-us_zoom_xos"
        folder.mkdir(parents=True)
        (folder / "segment.json").write_text(json.dumps({"app": "us.zoom.xos", "name": "Zoom", "first": {}}))

        with mock.patch.object(mac_audio, "journal_recording", side_effect=children.Stopped):
            mac_audio.transcribe_closed()

        self.assertTrue(folder.exists())
        self.assertFalse((folder / "tries").exists())
        self.assertFalse(folder.with_name(folder.name + ".failed").exists())

    def test_multi_process_tracks_mix_cleanly_and_skip_empty_fallback_files(self) -> None:
        began = self._closed_recording("com.google.Chrome", "Google Chrome", ("mac-101", "mac-102"))
        folder = config.MAC_DIR / "20261201-143000-com_google_Chrome"
        # Simulate a failed .caf/.m4a probe that left an empty file alongside a valid track
        (folder / "mac-101.caf").write_bytes(b"")

        with mock.patch.object(pipeline, "transcribe", return_value="Two browser helper processes mixed into one recording."):
            self.assertEqual(mac_audio.transcribe_closed(), 1)

        entry = journal.read_day("2026-12-01")[0]
        self.assertEqual(entry["audio"], "data/audio/2026-12-01/143000-chrome.opus")
        self.assertEqual(entry["from"], "Mac · Google Chrome")
        self.assertGreater(began, 0)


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

    def test_mac_endpoints_and_chrome_extension_origin_security(self) -> None:
        ext_headers = {"Origin": "chrome-extension://abcdefghijklmnop"}
        evil_headers = {"Origin": "https://evil.example"}

        # Chrome extension is allowed on /api/playing, normal websites are blocked
        code, _, data = self._req(self.srv.ui_port, "GET", "/api/playing", headers=ext_headers)
        self.assertEqual((code, json.loads(data)), (200, {"ok": True, "recording": False}))
        code, _, _ = self._req(self.srv.ui_port, "GET", "/api/playing", headers=evil_headers)
        self.assertEqual(code, 403)

        # While Mac recording is off the event is accepted and thrown away
        event_body = json.dumps({"tab": 5, "audible": True, "title": "Podcast Ep 1", "url": "https://example.com/ep1"}).encode()
        code, _, data = self._req(self.srv.ui_port, "POST", "/api/playing", body=event_body, headers=ext_headers)
        self.assertEqual((code, json.loads(data)), (200, {"ok": True}))
        self.assertFalse(config.PLAYING_LOG.exists())

        code, _, _ = self._req(self.srv.ui_port, "PUT", "/api/mac/status", body=json.dumps({"enabled": True}).encode())
        self.assertEqual(code, 204)
        code, _, data = self._req(self.srv.ui_port, "GET", "/api/playing", headers=ext_headers)
        self.assertEqual(json.loads(data), {"ok": True, "recording": True})
        code, _, data = self._req(self.srv.ui_port, "POST", "/api/playing", body=event_body, headers=ext_headers)
        self.assertEqual((code, json.loads(data)), (200, {"ok": True}))
        self.assertEqual(len(config.PLAYING_LOG.read_text().splitlines()), 1)

        code, _, _ = self._req(self.srv.ui_port, "POST", "/api/playing", body=event_body, headers=evil_headers)
        self.assertEqual(code, 403)
        code, _, _ = self._req(self.srv.ui_port, "POST", "/api/playing", body=b"x" * 20_000, headers=ext_headers)
        self.assertEqual(code, 413)
        code, _, _ = self._req(self.srv.ui_port, "POST", "/api/playing", body=b'{"tab": [], "audible": true}', headers=ext_headers)
        self.assertEqual(code, 400)
        self.assertEqual(len(config.PLAYING_LOG.read_text().splitlines()), 1)

        # The journal page reports its own playback; other sites cannot
        with mock.patch.object(mac_audio, "_playback", collections.deque()) as noted:
            code, _, _ = self._req(self.srv.ui_port, "POST", "/api/playback", body=b"{}", headers=evil_headers)
            self.assertEqual((code, len(noted)), (403, 0))
            code, _, data = self._req(self.srv.ui_port, "POST", "/api/playback", body=b"{}")
            self.assertEqual((code, json.loads(data), len(noted)), (200, {"ok": True}, 1))

        # /api/mac/config exposes mac_dir locally
        code, _, data = self._req(self.srv.ui_port, "GET", "/api/mac/config")
        self.assertEqual((code, json.loads(data)), (200, {"mac_dir": str(config.MAC_DIR)}))

        # PUT /api/mac/status updates /api/status and blocks cross-origin websites
        status_payload = json.dumps({
            "running": True,
            "enabled": True,
            "recording": ["Google Chrome"],
            "call_app": "Zoom",
            "updated": "2026-12-01T14:30:00Z",
        }).encode()
        code, _, _ = self._req(self.srv.ui_port, "PUT", "/api/mac/status", body=status_payload, headers=evil_headers)
        self.assertEqual(code, 403)
        code, _, _ = self._req(self.srv.ui_port, "PUT", "/api/mac/status", body=status_payload)
        self.assertEqual(code, 204)

        code, _, data = self._req(self.srv.ui_port, "GET", "/api/status")
        st = json.loads(data)
        self.assertTrue(st["mac"]["enabled"])
        self.assertEqual(st["mac"]["call_app"], "Zoom")
        self.assertEqual(st["mac"]["recording"], ["Google Chrome"])

        # POST /api/mac/transcribe schedules the coordinator
        with mock.patch.object(self.srv.coordinator, "schedule_mac_transcribe") as sched:
            code, _, data = self._req(self.srv.ui_port, "POST", "/api/mac/transcribe", body=b"{}")
            self.assertEqual((code, json.loads(data)), (200, {"started": True}))
            sched.assert_called_once()


if __name__ == "__main__":
    unittest.main()
