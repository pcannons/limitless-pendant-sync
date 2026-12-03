#!/usr/bin/env python3
"""Single-process Mac server for Limitless Pendant Sync.

Runs two loopback-only HTTP listeners inside one process (no localhost self-proxying,
no subprocess spawning for sync/events):

- Local UI (`127.0.0.1:8766` by default): full read/write Mac journal, guarded by Host/Origin checks.
- Tailscale receiver (`127.0.0.1:8767` by default, published via `tailscale serve --bg --https=8767`):
  capture uploads, phone status, and read-only journal/audio APIs, guarded by `Tailscale-User-Login`.
"""
import errno
import json
import re
import signal
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import audio as audio_mod
import children
import config
import events
import journal
import mac_audio
import pipeline
import voices

MAX_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_UI_BODY_BYTES = 1 * 1024 * 1024
MAX_PLAYING_BYTES = 16_384

DAY_API_RE = re.compile(r"^/api/day/(\d{4}-\d\d-\d\d)$")
JOURNAL_ROUTE_RE = re.compile(
    r"^/journal/(days|day/(\d{4}-\d\d-\d\d)|search|voices|audio|pauses|words|events/(\d{4}-\d\d-\d\d))$"
)
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class SyncCoordinator:
    """Debounced background worker running `pipeline.run_sync()` and `events.update_events()` in-process."""

    def __init__(self, debounce_seconds: float = 5.0):
        self.debounce_seconds = debounce_seconds
        self._cond = threading.Condition()
        self._sync_pending = False
        self._sync_deadline = 0.0
        self._events_pending = False
        self._mac_pending = False
        self._syncing = False
        self._stopped = False
        self._thread: threading.Thread | None = None

    @property
    def syncing(self) -> bool:
        with self._cond:
            return self._syncing

    def start(self) -> None:
        with self._cond:
            if self._thread is not None:
                return
            self._stopped = False
            self._thread = threading.Thread(target=self._run, name="sync-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
            thread = self._thread
            self._thread = None
        if thread:
            thread.join(timeout=5)

    def schedule_sync(self, delay: float | None = None) -> None:
        wait = self.debounce_seconds if delay is None else delay
        with self._cond:
            self._sync_pending = True
            self._sync_deadline = time.monotonic() + max(0.0, wait)
            self._cond.notify_all()

    def trigger_sync_now(self) -> None:
        self.schedule_sync(delay=0.0)

    def schedule_events(self) -> None:
        with self._cond:
            self._events_pending = True
            self._cond.notify_all()

    def schedule_mac_transcribe(self) -> None:
        with self._cond:
            self._mac_pending = True
            self._cond.notify_all()

    def _run(self) -> None:
        while True:
            do_sync = False
            do_mac = False
            do_events = False
            with self._cond:
                while not self._stopped:
                    now = time.monotonic()
                    if self._sync_pending and now >= self._sync_deadline:
                        self._sync_pending = False
                        self._events_pending = False
                        self._syncing = True
                        do_sync = True
                        break
                    if self._mac_pending:
                        self._mac_pending = False
                        self._syncing = True
                        do_mac = True
                        break
                    if self._events_pending and not self._sync_pending:
                        self._events_pending = False
                        do_events = True
                        break
                    timeout = max(0.05, self._sync_deadline - now) if self._sync_pending else None
                    self._cond.wait(timeout=timeout)
                if self._stopped and not do_sync and not do_mac and not do_events:
                    return

            if do_sync:
                try:
                    pipeline.run_sync()
                    events.update_events()
                except Exception as exc:
                    pipeline.log_sync(f"sync worker error: {exc}")
                finally:
                    with self._cond:
                        self._syncing = False
            elif do_mac:
                try:
                    mac_audio.transcribe_closed()
                except Exception as exc:
                    mac_audio.log_mac(f"mac transcribe worker error: {exc}")
                finally:
                    with self._cond:
                        self._syncing = False
            elif do_events:
                try:
                    events.update_events()
                except Exception as exc:
                    pipeline.log_receiver(f"events worker error: {exc}")


class _BaseHandler(BaseHTTPRequestHandler):
    server_version = "pendant-sync"

    def log_message(self, fmt, *args) -> None:
        pass

    def _query(self, raw_query: str) -> dict[str, str]:
        parsed = urllib.parse.parse_qs(raw_query, keep_blank_values=True)
        return {k: v[0] for k, v in parsed.items() if v}

    def _read_body(self, max_bytes: int, allow_empty: bool = False) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 0 or length > max_bytes or (length == 0 and not allow_empty):
            return None
        if length == 0:
            return b""
        remaining, chunks = length, []
        while remaining:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _send(self, body, ctype: str = "application/json", code: int = 200) -> None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
        elif isinstance(body, str):
            data = body.encode()
        else:
            data = body

        content_range = None
        if ctype.startswith("audio/") and data:
            m = RANGE_RE.match(self.headers.get("Range", ""))
            if m:
                a, b = m.groups()
                total = len(data)
                if a:
                    start = int(a)
                    end = min(int(b), total - 1) if b else total - 1
                elif b:
                    count = int(b)
                    start = max(0, total - count)
                    end = total - 1
                else:
                    start, end = 0, total - 1
                if start >= total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = data[start:end + 1]
                code = 206
                content_range = f"bytes {start}-{end}/{total}"

        self.send_response(code)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype.startswith("audio/"):
            self.send_header("Accept-Ranges", "bytes")
        if content_range:
            self.send_header("Content-Range", content_range)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _reply(self, code: int, body: bytes = b"") -> None:
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)


def _make_ui_handler(coordinator: SyncCoordinator):
    class UIHandler(_BaseHandler):
        def _allowed_hosts(self) -> set[str]:
            port = self.server.server_port
            return {f"localhost:{port}", f"127.0.0.1:{port}"}

        def _is_local(self, check_origin: bool = False) -> bool:
            allowed = self._allowed_hosts()
            if self.headers.get("Host") not in allowed:
                return False
            if check_origin:
                origin = self.headers.get("Origin")
                if origin and origin not in {f"http://{h}" for h in allowed}:
                    return False
            return True

        def _is_extension_or_local(self) -> bool:
            allowed = self._allowed_hosts()
            if self.headers.get("Host") not in allowed:
                return False
            origin = self.headers.get("Origin")
            return (
                origin is None
                or origin in {f"http://{h}" for h in allowed}
                or origin.startswith("chrome-extension://")
            )

        def do_GET(self) -> None:
            u = urllib.parse.urlsplit(self.path)
            p = urllib.parse.unquote(u.path)
            q = self._query(u.query)

            if p == "/api/playing":
                if not self._is_extension_or_local():
                    return self._send({"ok": False}, code=403)
                return self._send({"ok": True, "recording": mac_audio.recording_on()})
            if not self._is_local():
                return self._send({"error": "local requests only"}, code=403)

            if p == "/":
                return self._send((config.HOME / "ui.html").read_bytes(), "text/html; charset=utf-8")
            if p == "/api/status":
                return self._send(pipeline.current_status(syncing=coordinator.syncing))
            if p == "/api/mac/config":
                return self._send({"mac_dir": str(config.MAC_DIR)})
            if p == "/api/days":
                return self._send(journal.list_days())
            m = DAY_API_RE.match(p)
            if m:
                entries = journal.read_day(m.group(1), with_lines=True)
                audio_mod.warm([e["audio"] for e in reversed(entries)])
                return self._send(entries)
            if p == "/api/search":
                return self._send(journal.search(q.get("q", ""), with_lines=True))
            if p == "/api/voices":
                return self._send({"people": voices.people(), "cast": voices.cast(), "me": voices.me()})
            if p == "/api/tidy":
                return self._send(voices.tidy())
            if p == "/api/teach":
                try:
                    offset = int(q.get("offset", "0"))
                except ValueError:
                    return self._send({"error": "invalid offset"}, code=400)
                return self._send(voices.teach_candidates(q.get("name", ""), offset))
            if p == "/api/pauses":
                out = audio_mod.pauses_for(q.get("audio", ""))
                if out is not None:
                    return self._send(out)
            if p == "/api/wav":
                wav = audio_mod.whole_wav(q.get("audio", ""))
                if wav is not None:
                    return self._send(wav, "audio/wav")
            if p == "/api/peaks":
                out = audio_mod.peaks(q.get("audio", ""))
                if out is not None:
                    return self._send(out)
            if p == "/api/lines":
                out = voices.clip_lines(q.get("audio", ""))
                if out is not None:
                    return self._send(out)
            if p == "/api/clip":
                try:
                    start = float(q.get("start", "0"))
                    end = float(q.get("end", "0"))
                except ValueError:
                    return self._send({"error": "invalid range"}, code=400)
                wav = audio_mod.clip_wav(q.get("audio", ""), start, end)
                if wav:
                    return self._send(wav, "audio/wav")
            if p.startswith("/audio/"):
                f = config.resolve_audio(p.removeprefix("/audio/"))
                if f:
                    return self._send(f.read_bytes(), "audio/ogg")
            self._send({"error": "not found"}, code=404)

        def do_PUT(self) -> None:
            if not self._is_local(check_origin=True):
                return self._send({"error": "local requests only"}, code=403)
            if self.path != "/api/mac/status":
                return self._send({"error": "not found"}, code=404)
            raw = self._read_body(MAX_UI_BODY_BYTES)
            if raw is None:
                return self._send({"error": "invalid body"}, code=400)
            try:
                mac_audio.update_mac_status(raw)
            except (TypeError, ValueError) as exc:
                return self._send({"error": str(exc) or "bad request"}, code=400)
            return self._reply(204)

        def do_POST(self) -> None:
            if self.path == "/api/playing":
                if not self._is_extension_or_local():
                    return self._send({"ok": False}, code=403)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return self._send({"ok": False}, code=400)
                if length > MAX_PLAYING_BYTES:
                    return self._send({"ok": False}, code=413)
                raw = self._read_body(MAX_PLAYING_BYTES, allow_empty=True)
                if raw is None:
                    return self._send({"ok": False}, code=400)
                try:
                    body = json.loads(raw or b"{}")
                    mac_audio.record_playing(body)
                except ValueError:
                    return self._send({"ok": False}, code=400)
                return self._send({"ok": True})

            if not self._is_local(check_origin=True):
                return self._send({"error": "local requests only"}, code=403)
            if self.path == "/api/sync":
                coordinator.trigger_sync_now()
                return self._send({"started": True})
            if self.path == "/api/mac/transcribe":
                coordinator.schedule_mac_transcribe()
                return self._send({"started": True})
            if self.path == "/api/playback":
                mac_audio.note_playback()
                return self._send({"ok": True})

            routes = {
                "/api/voices/name": lambda b: voices.name_voice(b["voice"], b["name"]),
                "/api/voices/me": lambda b: voices.set_me(b.get("name")),
                "/api/check": lambda b: voices.check_lines(b["audio"], b.get("indices") or [b["i"]], b["name"]),
                "/api/recording": lambda b: voices.assign_recording(b["audio"], b["name"]),
                "/api/teach": lambda b: voices.teach(b["name"], b["picks"]),
                "/api/tidy": lambda b: voices.tidy_answer(b["question"], b["name"]),
                "/api/undo": lambda b: voices.undo(),
            }
            if self.path not in routes and self.path != "/api/assign":
                return self._send({"error": "not found"}, code=404)

            raw = self._read_body(MAX_UI_BODY_BYTES, allow_empty=True)
            if raw is None:
                return self._send({"error": "invalid body"}, code=400)
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected JSON object")
                if self.path == "/api/assign":
                    if not config.resolve_audio(body.get("audio", "")):
                        return self._send({"error": "recording not found"}, code=404)
                    return self._send(
                        voices.assign_range(
                            body["audio"],
                            float(body["start"]),
                            float(body["end"]),
                            body["name"],
                            pipeline.qwen_files,
                        )
                    )
                return self._send(routes[self.path](body))
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                return self._send({"error": str(exc) or "bad request"}, code=400)

    return UIHandler


def _make_receiver_handler(coordinator: SyncCoordinator, allowed_logins: set[str]):
    class ReceiverHandler(_BaseHandler):
        def _authorized(self) -> bool:
            login = self.headers.get("Tailscale-User-Login", "")
            if not login or login not in allowed_logins:
                pipeline.log_receiver(f"refused {self.command}: login is not authorized")
                self._reply(403)
                return False
            return True

        def do_GET(self) -> None:
            if self.path == "/health":
                return self._reply(200, b"ok")
            u = urllib.parse.urlsplit(self.path)
            m = JOURNAL_ROUTE_RE.match(u.path)
            if not m:
                return self._reply(404)
            if not self._authorized():
                return

            which = m.group(1)
            q = self._query(u.query)

            if which == "days":
                return self._send(journal.list_days())
            if m.group(2):  # day/<YYYY-MM-DD>
                entries = journal.read_day(m.group(2), with_lines=True)
                audio_mod.warm([e["audio"] for e in reversed(entries)])
                return self._send(entries)
            if which == "search":
                return self._send(journal.search(q.get("q", "")))
            if which == "voices":
                return self._send({"people": voices.people(), "cast": voices.cast(), "me": voices.me()})
            if which == "pauses":
                return self._send(audio_mod.pauses_for(q.get("audio", "")) or [])
            if which == "words":
                return self._send(audio_mod.word_times(q.get("audio", "")))
            if m.group(3):  # events/<YYYY-MM-DD>
                return self._send(events.read_day_events(m.group(3)))
            if which == "audio":
                data = audio_mod.m4a_bytes(q.get("audio", ""))
                if not data:
                    return self._reply(404)
                return self._send(data, "audio/mp4")
            return self._reply(404)

        def do_PUT(self) -> None:
            if not self._authorized():
                return
            if self.path == "/status":
                body = self._read_body(MAX_UI_BODY_BYTES)
                if body is None:
                    return self._reply(400)
                if pipeline.update_phone_status(body):
                    coordinator.schedule_events()
                return self._reply(204)

            if not self.path.startswith("/captures/"):
                return self._reply(400)
            name = self.path.removeprefix("/captures/")
            expected = self.headers.get("X-Sha256", "")
            body = self._read_body(MAX_UPLOAD_BYTES)
            if body is None or not expected:
                return self._reply(400)
            code, is_new = pipeline.receive_capture(
                name,
                body,
                expected,
                upload_path=self.headers.get("X-Upload-Path"),
                closed_at=self.headers.get("X-Closed-At"),
            )
            if is_new:
                coordinator.schedule_sync()
            self._reply(code)

    return ReceiverHandler


class PendantServer:
    """Lifecycle wrapper for both loopback HTTP servers and the background sync worker."""

    def __init__(
        self,
        ui_port: int | None = None,
        receiver_port: int | None = None,
        allowed_logins: set[str] | None = None,
        debounce_seconds: float = 5.0,
    ):
        self.allowed_logins = allowed_logins if allowed_logins is not None else config.allowed_logins()
        self.coordinator = SyncCoordinator(debounce_seconds=debounce_seconds)
        self.ui_server = ThreadingHTTPServer(
            ("127.0.0.1", config.UI_PORT if ui_port is None else ui_port),
            _make_ui_handler(self.coordinator),
        )
        self.receiver_server = ThreadingHTTPServer(
            ("127.0.0.1", config.RECEIVER_PORT if receiver_port is None else receiver_port),
            _make_receiver_handler(self.coordinator, self.allowed_logins),
        )
        self._threads: list[threading.Thread] = []

    @property
    def ui_port(self) -> int:
        return self.ui_server.server_port

    @property
    def receiver_port(self) -> int:
        return self.receiver_server.server_port

    def start(self) -> None:
        config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
        voices.prepare()
        audio_mod.start_warmer()
        children.allow()
        self.coordinator.start()
        if pipeline.pending_work():
            self.coordinator.trigger_sync_now()
        if mac_audio.pending_mac_work():
            self.coordinator.schedule_mac_transcribe()
        else:
            mac_audio.forget_old_playing()
        self._threads = [
            threading.Thread(target=self.ui_server.serve_forever, name="ui-http", daemon=True),
            threading.Thread(target=self.receiver_server.serve_forever, name="receiver-http", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        children.stop_all()
        self.ui_server.shutdown()
        self.receiver_server.shutdown()
        self.ui_server.server_close()
        self.receiver_server.server_close()
        for t in self._threads:
            t.join(timeout=5)
        self.coordinator.stop()


def main() -> None:
    logins = config.allowed_logins()
    if not logins:
        raise SystemExit("Set PENDANT_ALLOWED_LOGINS to your Tailscale login, or use start.sh.")

    try:
        srv = PendantServer(allowed_logins=logins)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        raise SystemExit(
            f"Port {config.UI_PORT} or {config.RECEIVER_PORT} is in use by another program, or Pendant is already running."
        )
    stop_event = threading.Event()

    def handle_signal(_signum, _frame) -> None:
        stop_event.set()

    for stop_signal in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(stop_signal, handle_signal)

    srv.start()
    print(f"Pendant UI on http://localhost:{srv.ui_port}", flush=True)
    pipeline.log_receiver(f"listening on 127.0.0.1:{srv.receiver_port}")

    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=1.0)
    finally:
        srv.stop()


if __name__ == "__main__":
    main()
