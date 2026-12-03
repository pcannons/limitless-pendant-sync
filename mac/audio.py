"""Audio cleaning, VAD speech detection, pause finding, and cached playback media.

Originals in `data/audio/` stay untouched and are what the transcriber hears.
Playback copies live in `data/played/` (cleaned .opus, voice-span .json, and cached .m4a
for the iPhone so repeated plays don't re-encode).
"""
import json
import queue
import subprocess
import sys
import tempfile
import threading
from functools import lru_cache
from pathlib import Path

import config
import journal

SR = 16000
PLAY_RATE = 24000
TARGET_DB = -20.0
FLOOR_DB = 18.0
DUCK_DB = -12.0

PAUSE_STEP = 0.05
MIN_PAUSE = 1.5
PAUSE_EDGE = 0.25

_models: dict = {}
_clean_lock = threading.Lock()
_m4a_lock = threading.Lock()
_warm_lock = threading.Lock()
_warm_pending: set[str] = set()
_warm_queue: "queue.Queue[str]" = queue.Queue()
_warmer_started = False


def _db(x) -> float:
    import numpy as np
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)) if len(x) else -180.0


def _top_db(a) -> float:
    import numpy as np
    n = SR // 20
    trimmed = a[: len(a) // n * n]
    if not len(trimmed):
        return _db(a)
    frames = trimmed.reshape(-1, n)
    return float(np.percentile(20 * np.log10(np.sqrt((frames ** 2).mean(1)) + 1e-9), 95))


def _limit(a, ceiling: float = 0.89, look_ms: int = 5, release_ms: int = 80):
    import numpy as np
    from scipy.ndimage import maximum_filter1d, minimum_filter1d, uniform_filter1d
    peak = maximum_filter1d(np.abs(a), int(SR * look_ms / 1000) * 2 + 1)
    g = np.minimum(1.0, ceiling / np.maximum(peak, 1e-9))
    g = minimum_filter1d(g, int(SR * look_ms / 1000) + 1)
    return (a * uniform_filter1d(g, int(SR * release_ms / 1000))).astype(np.float32)


def voice_spans(a, threshold: float = 0.5, min_silence: float = 0.3, min_speech: float = 0.2) -> list[tuple[float, float]]:
    """Where Silero VAD hears a voice in 16 kHz mono float32 audio, in seconds."""
    import sherpa_onnx as so
    cfg = so.VadModelConfig(
        silero_vad=so.SileroVadModelConfig(
            model=str(config.SILERO_VAD_MODEL),
            threshold=threshold,
            min_silence_duration=min_silence,
            min_speech_duration=min_speech,
            max_speech_duration=60,
        ),
        sample_rate=SR,
    )
    vad = so.VoiceActivityDetector(cfg, buffer_size_in_seconds=600)
    out: list[tuple[float, float]] = []

    def drain():
        while not vad.empty():
            seg = vad.front
            out.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
            vad.pop()

    for i in range(0, len(a), 512):
        vad.accept_waveform(a[i:i + 512])
        drain()
    vad.flush()
    drain()
    return out


def has_speech(wav: Path) -> bool:
    """Gate Whisper transcription using the Silero ONNX model downloaded by setup.sh."""
    if not config.SILERO_VAD_MODEL.exists():
        return True
    try:
        import numpy as np
        import soundfile as sf
        samples, rate = sf.read(str(wav), dtype="float32")
    except Exception:
        return True
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if len(samples) < SR // 4:
        return False
    if rate != SR:
        return True
    # Gently lift quiet speech without boosting pure room floor (-55 dB or quieter).
    top = _top_db(samples)
    if -50.0 < top < -22.0:
        lift = min(15.0, -22.0 - top)
        samples = np.clip(samples * (10 ** (lift / 20)), -1.0, 1.0).astype(np.float32)
    return bool(voice_spans(samples, threshold=0.45, min_silence=0.3, min_speech=0.2))


def _denoise(a):
    import numpy as np
    import sherpa_onnx as so
    if "dn" not in _models:
        mc = so.OfflineSpeechDenoiserModelConfig(
            dpdfnet=so.OfflineSpeechDenoiserDpdfNetModelConfig(model=str(config.DPDFNET_MODEL)),
            num_threads=4,
        )
        _models["dn"] = so.OfflineSpeechDenoiser(so.OfflineSpeechDenoiserConfig(model=mc))
    g = 10 ** ((-22 - _top_db(a)) / 20)
    x = np.clip(a * g, -1, 1)
    y = np.asarray(_models["dn"].run(x, SR).samples, dtype=np.float32)
    y = np.pad(y, (0, max(0, len(x) - len(y))))[: len(x)]
    y = y + 10 ** (-FLOOR_DB / 20) * (x - y)
    return (y / g).astype(np.float32)


def _level(a, heard, max_gain: float = 40.0):
    import numpy as np
    from scipy.ndimage import uniform_filter1d
    lifted = np.clip(heard * 10 ** ((-22 - _top_db(heard)) / 20), -1, 1)
    spans = voice_spans(lifted, threshold=0.3, min_silence=0.4, min_speech=0.15)
    if not spans:
        return _limit(a * 10 ** (min(max_gain, TARGET_DB + DUCK_DB - _top_db(a)) / 20))
    env = np.zeros(len(a), np.float32)
    for s, e in spans:
        env[max(0, int((s - 0.15) * SR)): int((e + 0.15) * SR)] = 1
    env = uniform_filter1d(env, int(0.08 * SR) * 2 + 1)
    mids = np.array([(s + e) / 2 for s, e in spans])
    durs = np.array([e - s for s, e in spans])
    lv = np.array([_db(a[int(s * SR): int(e * SR)]) for s, e in spans])
    smooth = np.array([
        np.sum(lv[near] * durs[near]) / np.sum(durs[near])
        for near in (np.abs(mids - m) <= 2.0 for m in mids)
    ])
    gain = np.clip(TARGET_DB - smooth, -12, max_gain)
    g = np.interp(np.arange(len(a)) / SR, mids, gain)
    g = uniform_filter1d(g, int(0.3 * SR)) + DUCK_DB * (1 - env)
    return _limit(a * 10 ** (g / 20))


def clean_samples(a):
    """16 kHz mono float32 in, the same length out."""
    return _level(_denoise(a), heard=a)


def compute_pauses(seconds: float, words: list, voice: list) -> list[list[float]]:
    """Stretches >= 1.5 s with no word within 0.5 s and no voice within 0.3 s, keeping 0.25 s at edges."""
    n = int(seconds / PAUSE_STEP) + 1
    keep = [False] * n
    for spans, pad in ((words, 0.5), (voice, 0.3)):
        for s, e in spans:
            lo = max(0, int((s - pad) / PAUSE_STEP))
            hi = min(n, int((e + pad) / PAUSE_STEP) + 1)
            for idx in range(lo, hi):
                keep[idx] = True
    out: list[list[float]] = []
    i = 0
    while i < n:
        if keep[i]:
            i += 1
            continue
        j = i
        while j < n and not keep[j]:
            j += 1
        if (j - i) * PAUSE_STEP >= MIN_PAUSE:
            out.append([round(i * PAUSE_STEP + PAUSE_EDGE, 2), round(j * PAUSE_STEP - PAUSE_EDGE, 2)])
        i = j
    return out


def _played_path(original: Path) -> Path:
    rel = original.relative_to(config.AUDIO_DIR.resolve())
    return config.PLAYED_DIR / rel


def clean_one(audio_rel: str) -> Path | None:
    """Denoise and level a single recording into `data/played/`. Locks per-clip so playback stays responsive."""
    original = config.resolve_audio(audio_rel)
    if not original:
        return None
    out = _played_path(original)
    if out.exists():
        return out
    import numpy as np
    with _clean_lock:
        if out.exists():
            return out
        raw = subprocess.run(
            [config.FFMPEG, "-loglevel", "quiet", "-i", str(original), "-ar", str(SR), "-ac", "1", "-f", "f32le", "-"],
            capture_output=True,
        ).stdout
        a = np.frombuffer(raw, np.float32).copy()
        if len(a) < SR // 2:
            return None
        voice = voice_spans(a)
        y = clean_samples(a)
        out.parent.mkdir(parents=True, exist_ok=True)
        journal.atomic_write(
            out.with_suffix(".json"),
            json.dumps({"seconds": round(len(a) / SR, 2), "voice": [[round(s, 2), round(e, 2)] for s, e in voice]}),
        )
        part = out.with_suffix(".part.opus")
        subprocess.run(
            [config.FFMPEG, "-loglevel", "quiet", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
             "-c:a", "libopus", "-b:a", "48k", str(part)],
            input=y.tobytes(),
            capture_output=True,
        )
        if part.exists():
            part.replace(out)
            return out
    return None


def ensure_cleaned(audio_rel: str) -> tuple[Path | None, bool]:
    """Return `(path, is_cleaned)`, falling back to the raw recording if cleaning fails."""
    original = config.resolve_audio(audio_rel)
    if not original:
        return None, False
    out = _played_path(original)
    if not out.exists():
        try:
            clean_one(audio_rel)
        except Exception as err:
            print("clean failed:", err, file=sys.stderr, flush=True)
    return (out, True) if out.exists() else (original, False)


def warm(audios: list[str]) -> None:
    """Queue recordings for background playback cleaning, deduplicating already-queued clips."""
    start_warmer()
    with _warm_lock:
        for audio_rel in audios:
            if audio_rel not in _warm_pending:
                _warm_pending.add(audio_rel)
                _warm_queue.put(audio_rel)


def _warmer_loop() -> None:
    while True:
        audio_rel = _warm_queue.get()
        try:
            clean_one(audio_rel)
        except Exception as err:
            print("clean failed:", err, file=sys.stderr, flush=True)
        finally:
            with _warm_lock:
                _warm_pending.discard(audio_rel)


def start_warmer() -> None:
    global _warmer_started
    with _warm_lock:
        if _warmer_started:
            return
        _warmer_started = True
        threading.Thread(target=_warmer_loop, name="audio-warmer", daemon=True).start()


def word_times(audio_rel: str) -> list:
    path = config.resolve_words(audio_rel)
    if not path:
        return []
    try:
        return json.loads(path.read_text()).get("lines", [])
    except (OSError, ValueError):
        return []


def pauses_for(audio_rel: str) -> list[list[float]] | None:
    """Quiet stretches with neither transcribed words nor detected voice."""
    path, is_cleaned = ensure_cleaned(audio_rel)
    if not path or not is_cleaned:
        return None
    meta = path.with_suffix(".json")
    if not meta.exists():
        return None
    heard = json.loads(meta.read_text())
    words_path = config.resolve_words(audio_rel)
    if words_path:
        spoken = [(s, e) for ln in json.loads(words_path.read_text()).get("lines", []) for _, s, e in ln.get("words", [])]
    else:
        import voices
        spoken = [(ln["start"], ln["end"]) for ln in voices.clip_lines(audio_rel) or []]
    return compute_pauses(heard["seconds"], spoken, heard["voice"])


@lru_cache(maxsize=6)
def whole_wav(audio_rel: str) -> bytes | None:
    path, _ = ensure_cleaned(audio_rel)
    if not path:
        return None
    return subprocess.run(
        [config.FFMPEG, "-loglevel", "quiet", "-i", str(path), "-ar", str(PLAY_RATE), "-ac", "1", "-f", "wav", "pipe:1"],
        capture_output=True,
    ).stdout or None


@lru_cache(maxsize=6)
def clip_wav(audio_rel: str, start: float, end: float) -> bytes | None:
    path, _ = ensure_cleaned(audio_rel)
    if not path:
        return None
    start = max(0.0, start - 0.3)
    duration = max(0.1, min(end + 0.3 - start, 1800.0))
    return subprocess.run(
        [config.FFMPEG, "-loglevel", "quiet", "-ss", f"{start:.2f}", "-t", f"{duration:.2f}",
         "-i", str(path), "-ar", str(PLAY_RATE), "-ac", "1", "-f", "wav", "pipe:1"],
        capture_output=True,
    ).stdout or None


def m4a_bytes(audio_rel: str) -> bytes | None:
    """AAC in .m4a for iPhone playback, encoded directly from cleaned audio and cached on disk."""
    path, is_cleaned = ensure_cleaned(audio_rel)
    if not path:
        return None
    if is_cleaned:
        cached = path.with_suffix(".m4a")
        if cached.exists():
            return cached.read_bytes()
        with _m4a_lock:
            if cached.exists():
                return cached.read_bytes()
            part = cached.with_suffix(".part.m4a")
            subprocess.run(
                [config.FFMPEG, "-loglevel", "quiet", "-y", "-i", str(path),
                 "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(part)],
                capture_output=True,
            )
            if part.exists() and part.stat().st_size > 0:
                part.replace(cached)
                return cached.read_bytes()
            part.unlink(missing_ok=True)
            return None
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "clip.m4a"
        subprocess.run(
            [config.FFMPEG, "-loglevel", "quiet", "-y", "-i", str(path),
             "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(out)],
            capture_output=True,
        )
        return out.read_bytes() if out.exists() and out.stat().st_size > 0 else None


def peaks(audio_rel: str, per_second: int = 100) -> dict | None:
    import numpy as np
    original = config.resolve_audio(audio_rel)
    if not original:
        return None
    raw = subprocess.run(
        [config.FFMPEG, "-loglevel", "quiet", "-i", str(original), "-ar", "8000", "-ac", "1", "-f", "s16le", "pipe:1"],
        capture_output=True,
    ).stdout
    a = np.abs(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768)
    step = max(1, 8000 // per_second)
    usable = len(a) // step * step
    if not usable:
        return {"duration": round(len(raw) / 2 / 8000, 2), "rate": per_second, "peaks": [], "rms": []}
    blocks = a[:usable].reshape(-1, step)
    return {
        "duration": round(len(raw) / 2 / 8000, 2),
        "rate": per_second,
        "peaks": [round(float(x), 3) for x in blocks.max(axis=1)],
        "rms": [round(float(x), 3) for x in np.sqrt((blocks ** 2).mean(axis=1))],
    }
