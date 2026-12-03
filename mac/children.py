"""Helper processes started by the sync worker (ffmpeg, the decoder, the transcribers).

Each runs in its own process group, so Control-C in the terminal reaches only the server.
The server then stops them itself, which means a helper never dies behind the worker's
back and leaves a half-finished result that looks like a real one.
"""
import os
import signal
import subprocess
import threading


class Stopped(BaseException):
    """The server is shutting down. Not an error: the work in hand simply stays unfinished."""


_lock = threading.Condition()
_running: set[subprocess.Popen] = set()
_stopping = False


def run(cmd, timeout: float | None = None, check: bool = False) -> subprocess.CompletedProcess:
    args = [str(part) for part in cmd]
    with _lock:
        if _stopping:
            raise Stopped
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            process_group=0,
        )
        _running.add(proc)
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGKILL)
            proc.communicate()
            raise
    finally:
        with _lock:
            _running.discard(proc)
            _lock.notify_all()
    if _stopping:
        raise Stopped
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, args, out, err)
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def _signal_group(proc: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def stop_all(grace: float = 3.0) -> None:
    """Ask every helper to stop, and kill whatever is still running after `grace` seconds."""
    global _stopping
    with _lock:
        _stopping = True
        for proc in _running:
            _signal_group(proc, signal.SIGTERM)
        if not _lock.wait_for(lambda: not _running, timeout=grace):
            for proc in _running:
                _signal_group(proc, signal.SIGKILL)


def allow() -> None:
    global _stopping
    with _lock:
        _stopping = False
