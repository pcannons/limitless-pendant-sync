"""Shared paths, loopback ports, binary lookups, and safe path helpers."""
import os
import shutil
from pathlib import Path

HOME = Path(__file__).resolve().parent
DATA_DIR = HOME / "data"
JOURNAL_DIR = Path(os.environ.get("PENDANT_JOURNAL_DIR", DATA_DIR / "journal")).expanduser().resolve()
AUDIO_DIR = DATA_DIR / "audio"
PLAYED_DIR = DATA_DIR / "played"
INBOX_DIR = DATA_DIR / "inbox"
RUNS_DIR = DATA_DIR / "runs"
EVENTS_DIR = DATA_DIR / "events"
WORDS_DIR = DATA_DIR / "words"
VOICES_DIR = DATA_DIR / "voices"
MAC_DIR = DATA_DIR / "mac"
MODELS_DIR = HOME / "models"
LOGS_DIR = HOME / "logs"

STATUS_JSON = HOME / "status.json"
PHONE_STATUS = DATA_DIR / "phone-status.json"
MAC_STATUS = DATA_DIR / "mac-status.json"
PLAYING_LOG = DATA_DIR / "playing.jsonl"
RECORDING_STATES = DATA_DIR / "recording-state.jsonl"
LEDGER = DATA_DIR / "received.txt"
SYNC_LOCK = HOME / ".sync.lock"
JOURNAL_LOCK = DATA_DIR / ".journal.lock"
EVENTS_LOCK = DATA_DIR / ".events.lock"
MAC_LOCK = DATA_DIR / ".mac.lock"

UI_PORT = int(os.environ.get("PENDANT_UI_PORT", "8766"))
RECEIVER_PORT = int(os.environ.get("PENDANT_RECEIVER_PORT", "8767"))
UI_URL = f"http://127.0.0.1:{UI_PORT}"


def allowed_logins() -> set[str]:
    return {s.strip() for s in os.environ.get("PENDANT_ALLOWED_LOGINS", "").split(",") if s.strip()}


def which(name: str) -> str:
    return shutil.which(name) or f"/opt/homebrew/bin/{name}"


PENDANT_CLI = HOME / ".venv/bin/pendant"
FFMPEG = which("ffmpeg")
FFPROBE = which("ffprobe")
WHISPER_CLI = which("whisper-cli")
TRANSCRIBE_CLI = HOME / "transcribe.cpp/build/bin/transcribe-cli"

WHISPER_MODEL = Path(os.environ.get("PENDANT_WHISPER_MODEL", MODELS_DIR / "ggml-base.en.bin")).expanduser().resolve()
SILERO_VAD_MODEL = MODELS_DIR / "silero_vad.onnx"
DPDFNET_MODEL = MODELS_DIR / "dpdfnet_baseline.onnx"
QWEN_MODEL = MODELS_DIR / "Qwen3-ASR-1.7B-Q8_0.gguf"
SPEAKER_MODELS_DIR = MODELS_DIR / "speakers"
SORTFORMER_MODEL = SPEAKER_MODELS_DIR / "sortformer-4spk-v2.1-F16.gguf"
EMBEDDING_MODEL = SPEAKER_MODELS_DIR / "wespeaker_en_voxceleb_resnet34_LM.onnx"
CED_MODEL_DIR = MODELS_DIR / "sherpa-onnx-ced-small-audio-tagging-2024-04-19"


def resolve_within(base: Path, candidate: Path) -> Path | None:
    """Resolve `candidate` and ensure it stays strictly inside `base` (handles symlinked parents)."""
    root = base.resolve()
    resolved = candidate.resolve()
    return resolved if root in resolved.parents else None


def resolve_audio(audio_rel: str) -> Path | None:
    """Resolve a relative `data/audio/.../*.opus` path safely."""
    if not audio_rel:
        return None
    path = resolve_within(AUDIO_DIR, HOME / audio_rel)
    if path and path.exists() and path.suffix == ".opus":
        return path
    return None


def resolve_words(audio_rel: str) -> Path | None:
    """Resolve the aligned word-timing JSON for an audio path, if present."""
    if not audio_rel:
        return None
    p = Path(audio_rel)
    path = resolve_within(WORDS_DIR, WORDS_DIR / p.parent.name / f"{p.stem}.json")
    return path if path and path.exists() else None
