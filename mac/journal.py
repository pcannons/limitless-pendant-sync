"""Daily Markdown journal storage, search, and safe concurrent rewrites.

Each day is stored as `YYYY-MM-DD.md` so it can be opened directly in any notes app.
This module is the single source of truth for the entry format and file locking shared
by the capture pipeline, speaker labeling, and web UI.
"""
import contextlib
import datetime as dt
import fcntl
import re
import tempfile
import threading
from pathlib import Path

import config

# Captures: (heading + blank line, body text, blank line + HTML comments, audio relative path, optional source)
ENTRY_RE = re.compile(
    r"(^## (\d\d:\d\d) \((\d+)s\)\n\n)(.*?)(\n\n<!-- audio: (.*?) -->(?:\n<!-- from: (.*?) -->)?)",
    re.M | re.S,
)
DAY_FILE_RE = re.compile(r"^\d{4}-\d\d-\d\d$")

_thread_lock = threading.RLock()
_held = False


@contextlib.contextmanager
def locked():
    """Serialize writers across both threads in this process and external CLI runs.

    A thread that already holds the lock may take it again.
    """
    global _held
    config.JOURNAL_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with _thread_lock:
        if _held:
            yield
            return
        with open(config.JOURNAL_LOCK, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            _held = True
            try:
                yield
            finally:
                _held = False
                fcntl.flock(f, fcntl.LOCK_UN)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with open(fd, "w") as f:
            f.write(text)
            f.flush()
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def day_files() -> list[Path]:
    if not config.JOURNAL_DIR.exists():
        return []
    return sorted(
        (f for f in config.JOURNAL_DIR.glob("*.md") if DAY_FILE_RE.match(f.stem)),
        reverse=True,
    )


def parse_entries(text: str) -> list[dict]:
    out = []
    for m in ENTRY_RE.finditer(text):
        entry = {
            "time": m.group(2),
            "seconds": int(m.group(3)),
            "text": m.group(4).strip(),
            "audio": m.group(6),
        }
        if m.group(7):
            entry["from"] = m.group(7).strip()
        out.append(entry)
    return out


def read_day(day: str, with_lines: bool = False) -> list[dict]:
    if not DAY_FILE_RE.match(day):
        return []
    path = config.JOURNAL_DIR / f"{day}.md"
    if not path.exists():
        return []
    entries = parse_entries(path.read_text())
    if with_lines:
        import voices
        all_lines, store = voices.display_lines(), voices.load_store()
        for entry in entries:
            entry["lines"] = voices.clip_lines(entry["audio"], all_lines, store)
    return entries


def list_days() -> list[dict]:
    out = []
    for f in day_files():
        entries = parse_entries(f.read_text())
        out.append({
            "day": f.stem,
            "count": len(entries),
            "seconds": sum(e["seconds"] for e in entries),
        })
    return out


def search(query: str, limit: int = 200, with_lines: bool = False) -> list[dict]:
    q = query.strip().lower()
    if not q:
        return []
    hits = []
    for f in day_files():
        day = f.stem
        for entry in parse_entries(f.read_text()):
            if q in entry["text"].lower():
                hits.append({**entry, "day": day})
                if len(hits) >= limit:
                    break
        if len(hits) >= limit:
            break
    if with_lines and hits:
        import voices
        all_lines, store = voices.display_lines(), voices.load_store()
        for entry in hits:
            entry["lines"] = voices.clip_lines(entry["audio"], all_lines, store)
    return hits


def _clean_source(source: str) -> str:
    # A window or tab title comes from untrusted web content; never let it close the comment or start a line.
    return re.sub(r"-+(?=!?>)", "-", " ".join(source.split()))


def _began(entry: re.Match) -> int:
    """Seconds after midnight an entry began, from its audio file name (HHMMSS...) or else its heading."""
    clock = re.match(r"(\d\d)(\d\d)(\d\d)", Path(entry.group(6)).name)
    hours, minutes, seconds = map(int, clock.groups()) if clock else (*map(int, entry.group(2).split(":")), 0)
    return hours * 3600 + minutes * 60 + seconds


def append_entry(
    start: dt.datetime,
    seconds: float,
    text: str,
    audio_rel: str,
    source: str | None = None,
) -> bool:
    """Add one recording to its daily Markdown file, in time order, if not already recorded."""
    config.JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    day = config.JOURNAL_DIR / f"{start:%Y-%m-%d}.md"
    marker = f"<!-- audio: {audio_rel} -->"
    cleaned_source = _clean_source(source) if source else ""
    from_line = f"<!-- from: {cleaned_source} -->\n" if cleaned_source else ""
    with locked():
        if not day.exists():
            day.write_text(
                "---\n"
                f"date: {start:%Y-%m-%d}\n"
                "source: limitless-pendant\n"
                "---\n\n"
                f"# Pendant transcripts - {start:%A, %B %-d %Y}\n\n"
                "Transcribed locally from your Pendant and Mac. Check the audio for "
                "misheard words. Audio kept locally in `mac/data/audio/`.\n"
            )
        written = day.read_text()
        if marker in written:
            return False
        entry = f"## {start:%H:%M} ({seconds:.0f}s)\n\n{text}\n\n{marker}\n{from_line}"
        began = start.hour * 3600 + start.minute * 60 + start.second
        later = next((m for m in ENTRY_RE.finditer(written) if _began(m) > began), None)
        if later:
            atomic_write(day, written[:later.start()] + entry + "\n" + written[later.start():])
        else:
            with day.open("a") as f:
                f.write("\n" + entry)
    return True


def rewrite_entries(bodies: dict[str, str]) -> int:
    """Replace the transcript text for each audio_rel present in `bodies`. Call inside `locked()`."""
    if not bodies or not config.JOURNAL_DIR.exists():
        return 0
    touched = 0
    for day in day_files():
        text = day.read_text()
        updated = ENTRY_RE.sub(
            lambda m: m.group(1) + bodies.get(m.group(6), m.group(4)) + m.group(5),
            text,
        )
        if updated != text:
            atomic_write(day, updated)
            touched += 1
    return touched
