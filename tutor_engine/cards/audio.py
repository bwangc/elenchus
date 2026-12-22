"""Neural TTS backends (ElevenLabs v4 Turbo, edge-tts, OpenAI-compatible HTTP, local MLX Qwen) and Mandarin pinyin diffing.

NO ROBOT FALLBACK: stock OS speech synthesizers (`say`, `espeak`) are intentionally excluded.
When no neural TTS is configured, Elenchus emits `TTS_SETUP_REQUIRED` with hardware telemetry
so the tutor recommends ElevenLabs (default), edge-tts (free zero-key), or a custom setup
after checking current SOTA options.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any, Optional
from urllib.error import URLError
from urllib.request import Request, urlopen

from ..files import atomic_write
from ..storage import DEFAULT_STATE_DIR

DEFAULT_QWEN_VENV_PYTHON = Path.home() / ".local" / "share" / "elenchus-mlx-audio" / "bin" / "python"
DEFAULT_QWEN_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"
DEFAULT_ELEVENLABS_MODEL = "eleven_v4_turbo"

VALID_TTS_BACKENDS = ("elevenlabs", "edge", "http", "mlx_qwen", "none")

# Vetted premade ElevenLabs conversational voices (free-tier compatible; avoids sigh/accent-prone narrators)
_ELEVEN_VOICE_ALIASES: dict[str, str] = {
    "chris": "iP95p4xoKVk53GoZ742B",
    "will": "bIHbv24MWmeRgasZH58o",
    "river": "SAz9YHcvj6GT2YYXdXww",
    "jessica": "cgSgspJ2msm6clMCkdW9",
    "roger": "CwhRBWXzGAHq8TQ4Fs17",
    "matilda": "XrExE9yKIg1WjnnlVkGX",
    "sarah": "EXAVITQu4vr4xnSDxMaL",
}

_ELEVEN_VOICES: dict[str, tuple[str, ...]] = {
    "zh": ("river", "chris", "will"),
    "de": ("chris", "will"),
    "fr": ("chris", "will"),
    "es": ("will", "chris"),
    "en": ("chris", "jessica", "will"),
    "default": ("chris", "will", "river", "jessica"),
}

# Neutral conversational lead-ins passed as `previous_text` so ElevenLabs v4/v4_turbo
# speaks mid-conversation instead of reading a standalone flashcard.
_ELEVEN_DEFAULT_PREV_TEXT: dict[str, str] = {
    "zh": "我这边还有点事没弄完，先跟你说一声。",
    "de": "Ich wollte dich gerade sowieso kurz etwas fragen.",
    "fr": "Attends une seconde, je voulais juste te demander un truc.",
    "es": "Oye, aprovecho que estás aquí para preguntarte algo rápido.",
    "en": "Hold on, quick question before we move on.",
    "ja": "ちょっと待って、一つだけ聞きたいことがあるんだけど。",
    "ko": "잠깐만, 하나만 물어볼 게 있는데.",
    "it": "Senti, volevo chiederti una cosa al volo.",
    "pt": "Olha, deixa eu te perguntar uma coisa rápida.",
    "ru": "Слушай, хотел у тебя кое-что спросить по ходу дела.",
}

# Qwen3-TTS CustomVoice native language names and standard multi-voice pools
_QWEN_LANG_MAP: dict[str, str] = {
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
}

_QWEN_VOICES: dict[str, tuple[str, ...]] = {
    # Dogfooding showed Uncle_Fu (laughter on 1-2 char prompts) and Serena (harsh gasp/k-like h onset)
    # are unreliable for short Mandarin drills; keep Vivian as the safest offline zh default.
    "zh": ("Vivian",),
    "ja": ("Ono_Anna",),
    "ko": ("Sohee",),
    "en": ("Ryan", "Aiden"),
    "default": ("Ryan", "Vivian"),
}

# Microsoft neural voices via edge-tts (zero API key, cross-platform).
# Verified against live `edge-tts --list-voices` catalog (avoiding retired voices).
_EDGE_VOICES: dict[str, tuple[str, ...]] = {
    "zh-cn": (
        "zh-CN-XiaoxiaoNeural",
        "zh-CN-YunxiNeural",
        "zh-CN-YunyangNeural",
        "zh-CN-XiaoyiNeural",
        "zh-CN-YunjianNeural",
    ),
    "zh-tw": ("zh-TW-HsiaoChenNeural", "zh-TW-YunJheNeural", "zh-TW-HsiaoYuNeural"),
    "ja-jp": ("ja-JP-NanamiNeural", "ja-JP-KeitaNeural"),
    "ko-kr": ("ko-KR-SunHiNeural", "ko-KR-InJoonNeural", "ko-KR-HyunsuMultilingualNeural"),
    "es-mx": ("es-MX-DaliaNeural", "es-MX-JorgeNeural"),
    "es-es": ("es-ES-ElviraNeural", "es-ES-AlvaroNeural", "es-ES-XimenaNeural"),
    "es-us": ("es-US-PalomaNeural", "es-US-AlonsoNeural"),
    "fr-fr": ("fr-FR-YvetteNeural", "fr-FR-YvesNeural"),
    "fr-ca": ("fr-CA-SylvieNeural", "fr-CA-AntoineNeural", "fr-CA-JeanNeural"),
    "de-de": (
        "en-US-AvaMultilingualNeural",
        "en-US-AndrewMultilingualNeural",
        "de-DE-TanjaNeural",
        "de-DE-ChristophNeural",
    ),
    "it-it": ("it-IT-IsabellaNeural", "it-IT-DiegoNeural"),
    "pt-br": ("pt-BR-FranciscaNeural", "pt-BR-AntonioNeural"),
    "pt-pt": ("pt-PT-RaquelNeural", "pt-PT-DuarteNeural"),
    "ru-ru": ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural"),
    "en-us": (
        "en-US-AndrewMultilingualNeural",
        "en-US-AvaMultilingualNeural",
        "en-US-BrianMultilingualNeural",
        "en-US-EmmaMultilingualNeural",
        "en-US-AvaNeural",
        "en-US-AndrewNeural",
    ),
    "en-gb": ("en-GB-HollieNeural", "en-GB-OliverNeural"),
}

# Persistent JSON-line worker script run inside the mlx-audio venv so Qwen stays warm in memory.
# Duplicates fd 1 into a private protocol stream and redirects stdout -> stderr BEFORE importing
# mlx_audio so library print() / tokenizer / HF logs never corrupt the JSON-line IPC channel.
_QWEN_WORKER_SCRIPT = r"""
import json, os, sys

_proto_fd = os.dup(1)
os.dup2(2, 1)
sys.stdout = sys.stderr
_proto = os.fdopen(_proto_fd, "w", encoding="utf-8", buffering=1)

import numpy as np
import soundfile as sf
from mlx_audio.tts.utils import load_model

model_id = sys.argv[1]
model = load_model(model_id)
default_sr = getattr(model, "sample_rate", 24000)
_proto.write(json.dumps({"ready": True, "sample_rate": default_sr}) + "\n")
_proto.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        text = req["text"]
        speaker = req["speaker"]
        language = req["language"]
        out_path = req["out_path"]
        instruct = req.get("instruct") or ""
        kwargs = {"text": text, "speaker": speaker, "language": language}
        if instruct:
            kwargs["instruct"] = instruct
        results = list(model.generate_custom_voice(**kwargs))
        audio = np.asarray(results[0].audio, dtype=np.float32)
        sr = getattr(results[0], "sample_rate", None) or default_sr
        sf.write(out_path, audio, int(sr))
        _proto.write(json.dumps({"ok": True, "out_path": out_path}) + "\n")
        _proto.flush()
    except Exception as exc:
        _proto.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        _proto.flush()
"""

# Tone-mark conversion tables for Mandarin Pinyin
_TONE_MARKS: dict[str, tuple[str, str, str, str, str]] = {
    "a": ("a", "ā", "á", "ǎ", "à"),
    "e": ("e", "ē", "é", "ě", "è"),
    "i": ("i", "ī", "í", "ǐ", "ì"),
    "o": ("o", "ō", "ó", "ǒ", "ò"),
    "u": ("u", "ū", "ú", "ǔ", "ù"),
    "ü": ("ü", "ǖ", "ǘ", "ǚ", "ǜ"),
}

_MARK_TO_BASE_TONE: dict[str, tuple[str, int]] = {}
for _base, _forms in _TONE_MARKS.items():
    for _tone_idx in range(1, 5):
        _MARK_TO_BASE_TONE[_forms[_tone_idx]] = (_base, _tone_idx)


def _norm_lang(lang: str) -> str:
    return lang.strip().replace("_", "-").lower()


def _qwen_language_name(lang: str) -> str:
    prefix = _norm_lang(lang).split("-")[0]
    return _QWEN_LANG_MAP.get(prefix, "Chinese")


def _qwen_instruct(language: str, rate: float) -> str:
    if language == "Chinese":
        if rate < 0.85:
            return "用稍慢、清晰、自然的普通话朗读，不要多余语气词。"
        return "用自然、清晰、标准的普通话朗读，不要多余语气词。"
    if rate < 0.85:
        return "Speak slowly, clearly, and naturally in a neutral tone."
    return "Speak clearly and naturally in a neutral tone."


def _edge_tts_cmd() -> Optional[list[str]]:
    found = shutil.which("edge-tts")
    if found:
        return [found]
    candidate = Path.home() / ".local" / "bin" / "edge-tts"
    if candidate.exists() and os.access(candidate, os.X_OK):
        return [str(candidate)]
    return None


def _has_audio_converter() -> bool:
    return bool(shutil.which("ffmpeg") or shutil.which("afconvert"))


def _detect_qwen_python(configured_python: Optional[str] = None) -> Optional[str]:
    candidates: list[str] = []
    if configured_python:
        candidates.append(str(Path(configured_python).expanduser()))
    env_py = os.environ.get("ELENCHUS_MLX_PYTHON", "").strip()
    if env_py:
        candidates.append(str(Path(env_py).expanduser()))
    if DEFAULT_QWEN_VENV_PYTHON.exists():
        candidates.append(str(DEFAULT_QWEN_VENV_PYTHON))
    for py in candidates:
        if Path(py).exists() and os.access(py, os.X_OK):
            return py
    return None


def _detect_hardware() -> dict[str, Any]:
    sys_name = platform.system()
    arch = platform.machine()
    ram_gb: Optional[int] = None
    if sys_name == "Darwin":
        try:
            proc = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=2, check=False)
            if proc.returncode == 0 and proc.stdout.strip().isdigit():
                ram_gb = int(proc.stdout.strip()) // (1024**3)
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "os": sys_name,
        "arch": arch,
        "apple_silicon": sys_name == "Darwin" and arch in ("arm64", "aarch64"),
        "ram_gb": ram_gb,
        "has_uv": bool(shutil.which("uv")),
        "has_ffmpeg": bool(shutil.which("ffmpeg")),
        "has_afconvert": bool(shutil.which("afconvert")),
    }


def tts_config_path(state_dir: Path | str | None = None) -> Path:
    base = Path(state_dir) if state_dir is not None else DEFAULT_STATE_DIR
    return base / "audio" / "tts.json"


def load_tts_config(state_dir: Path | str | None = None) -> dict[str, Any]:
    path = tts_config_path(state_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _elevenlabs_api_key(cfg: Optional[dict[str, Any]] = None) -> str:
    env_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if env_key:
        return env_key
    if cfg:
        return str(cfg.get("api_key") or "").strip()
    return ""


def _resolve_elevenlabs_voice(voice: str) -> str:
    clean = voice.strip()
    if not clean:
        return _ELEVEN_VOICE_ALIASES["chris"]
    return _ELEVEN_VOICE_ALIASES.get(clean.lower(), clean)


def _is_cjk_short_drill(text: str) -> bool:
    stripped = re.sub(r"[\s，。！？?!,.;；、\"'“”‘’]+", "", text)
    if not stripped or len(stripped) > 3:
        return False
    return any("\u4e00" <= ch <= "\u9fff" for ch in stripped)


def _build_elevenlabs_request(
    text: str,
    *,
    lang: str,
    voice: str,
    model_id: str = DEFAULT_ELEVENLABS_MODEL,
    rate: float = 1.0,
    context: Optional[str] = None,
) -> tuple[str, dict[str, Any]]:
    """Build ElevenLabs TTS endpoint URL + conversational JSON payload.

    Applies the blind-tested v4/v4_turbo conversational tuning (`[casual]` delivery cue,
    `previous_text` dialogue conditioning, and `stability=0.35`, stepping up to `0.45` on
    ultra-short CJK drills to avoid breathy onsets).
    """
    voice_id = _resolve_elevenlabs_voice(voice)
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128"
    prefix = _norm_lang(lang).split("-")[0]
    clean = text.strip()
    supports_tags = model_id.startswith("eleven_v4") or model_id.startswith("eleven_v3")
    short_cjk = _is_cjk_short_drill(clean)

    text_in = f"[casual] {clean}" if (supports_tags and not clean.startswith("[")) else clean
    voice_settings: dict[str, Any] = {
        "stability": 0.45 if short_cjk else 0.35,
        "similarity_boost": 0.75,
        "style": 0.0,
        "use_speaker_boost": True,
    }
    if abs(rate - 1.0) >= 0.05:
        voice_settings["speed"] = round(max(0.7, min(1.2, rate)), 2)

    payload: dict[str, Any] = {
        "text": text_in,
        "model_id": model_id,
        "voice_settings": voice_settings,
    }
    if model_id != "eleven_multilingual_v2" and len(prefix) == 2:
        payload["language_code"] = prefix
    prev = (context or "").strip() or ("" if short_cjk else _ELEVEN_DEFAULT_PREV_TEXT.get(prefix, ""))
    if prev:
        payload["previous_text"] = prev
    return url, payload


def save_tts_config(config: dict[str, Any], state_dir: Path | str | None = None) -> Path:
    backend = str(config.get("backend") or "none").strip()
    if backend not in VALID_TTS_BACKENDS:
        raise ValueError(f"Invalid TTS backend '{backend}'. Must be one of {VALID_TTS_BACKENDS}.")
    path = tts_config_path(state_dir)
    clean = {k: v for k, v in config.items() if v is not None and v != ""}
    clean["backend"] = backend
    atomic_write(path, (json.dumps(clean, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    if clean.get("api_key"):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def active_tts_backend(lang: str = "zh-CN", *, state_dir: Path | str | None = None) -> str:
    """Return active neural TTS backend (`elevenlabs`, `edge`, `http`, `mlx_qwen`, or `none`).

    NEVER returns robotic OS speech (`say` / `espeak`).
    """
    if os.environ.get("ELENCHUS_TTS_URL", "").strip():
        return "http"
    cfg = load_tts_config(state_dir)
    cfg_backend = str(cfg.get("backend") or "").strip()
    if cfg_backend == "none":
        return "none"
    if cfg_backend == "elevenlabs" and _elevenlabs_api_key(cfg) and _has_audio_converter():
        return "elevenlabs"
    if cfg_backend == "http" and cfg.get("url"):
        return "http"
    if cfg_backend == "mlx_qwen" and _detect_qwen_python(cfg.get("python")):
        return "mlx_qwen"
    if cfg_backend == "edge" and _edge_tts_cmd() and _has_audio_converter():
        return "edge"

    # Auto-detect installed high-quality neural backends when no explicit config is pinned.
    # Priority: ElevenLabs (if ELEVENLABS_API_KEY env is set) -> Edge -> local MLX Qwen.
    if not cfg_backend:
        if _elevenlabs_api_key() and _has_audio_converter():
            return "elevenlabs"
        norm = _norm_lang(lang)
        if _edge_tts_cmd() and _has_audio_converter() and (
            norm in _EDGE_VOICES or any(k.startswith(norm.split("-")[0] + "-") for k in _EDGE_VOICES)
        ):
            return "edge"
        if _detect_qwen_python():
            return "mlx_qwen"
    return "none"


def tts_status(state_dir: Path | str | None = None, *, lang: str = "zh-CN") -> dict[str, Any]:
    """Inspect active neural TTS setup, installed backends, hardware, and onboarding status."""
    cfg = load_tts_config(state_dir)
    hw = _detect_hardware()
    qwen_py = _detect_qwen_python(cfg.get("python"))
    edge_cmd = _edge_tts_cmd()
    has_eleven = bool(_elevenlabs_api_key(cfg) and _has_audio_converter())
    detected: list[str] = []
    if has_eleven:
        detected.append("elevenlabs")
    if os.environ.get("ELENCHUS_TTS_URL", "").strip() or (cfg.get("backend") == "http" and cfg.get("url")):
        detected.append("http")
    if edge_cmd and _has_audio_converter():
        detected.append("edge")
    if qwen_py:
        detected.append("mlx_qwen")

    active = active_tts_backend(lang, state_dir=state_dir)
    voices = pick_voices(lang, backend=active, state_dir=state_dir) if active != "none" else []
    needs_onboarding = active == "none"

    onboarding_guidance = ""
    if needs_onboarding:
        hw_desc = f"{hw['os']} {hw['arch']}" + (f" ({hw['ram_gb']}GB RAM)" if hw.get("ram_gb") else "")
        onboarding_guidance = (
            f"TTS_SETUP_REQUIRED: No neural TTS backend is configured for '{lang}' on {hw_desc}. "
            "Do NOT fall back to robotic stock OS voices. Optionally run `search_web` to verify current SOTA options, "
            "then present these clear choices and let the user pick:\n"
            "  1. ElevenLabs (`eleven_v4_turbo`, Recommended default): most natural non-scripted speech across 129 languages "
            "(free tier includes 10,000 chars/mo; user provides their own `sk_...` key via `ELEVENLABS_API_KEY` or local gitignored "
            "`./tutor cards tts-config --backend elevenlabs --api-key-file <path>`).\n"
            "  2. Edge TTS (`edge-tts`, Free zero-key alternative): instant setup (`uv tool install edge-tts`), 40+ languages, no API key.\n"
            "  3. Custom setup (`--backend http` for any OpenAI-compatible TTS API/local server, or local MLX `--backend mlx_qwen`)."
        )

    safe_cfg = dict(cfg)
    has_saved_key = bool(cfg.get("api_key") or os.environ.get("ELEVENLABS_API_KEY", "").strip() or os.environ.get("ELENCHUS_TTS_KEY", "").strip())
    if safe_cfg.get("api_key"):
        safe_cfg["api_key"] = "***configured***"

    default_model = ""
    if active == "elevenlabs":
        default_model = DEFAULT_ELEVENLABS_MODEL
    elif active == "mlx_qwen":
        default_model = DEFAULT_QWEN_MODEL

    return {
        "active_backend": active,
        "needs_onboarding": needs_onboarding,
        "lang": lang,
        "voices": voices,
        "model": cfg.get("model") or default_model,
        "has_api_key": has_saved_key,
        "detected_backends": detected,
        "config_path": str(tts_config_path(state_dir)),
        "config": safe_cfg,
        "hardware": hw,
        "onboarding_guidance": onboarding_guidance,
    }


def pick_voices(
    lang: str = "zh-CN",
    *,
    backend: Optional[str] = None,
    state_dir: Path | str | None = None,
) -> list[str]:
    """Return available neural TTS voices for the active backend.

    Strict Mandarin guard: `zh-CN` never returns `zh-HK` (Cantonese) or robotic synth voices.
    """
    norm = _norm_lang(lang)
    cfg = load_tts_config(state_dir)
    chosen_backend = backend or active_tts_backend(lang, state_dir=state_dir)

    if chosen_backend == "none":
        return []

    cfg_voices = cfg.get("voices")
    if isinstance(cfg_voices, list) and cfg_voices and (not backend or backend == cfg.get("backend")):
        return [str(v) for v in cfg_voices if str(v).strip()]

    if chosen_backend == "elevenlabs":
        prefix = norm.split("-")[0]
        return list(_ELEVEN_VOICES.get(prefix, _ELEVEN_VOICES["default"]))

    if chosen_backend == "mlx_qwen":
        prefix = norm.split("-")[0]
        return list(_QWEN_VOICES.get(prefix, _QWEN_VOICES["default"]))

    if chosen_backend == "http":
        env_voices = [v.strip() for v in os.environ.get("ELENCHUS_TTS_VOICES", "").split(",") if v.strip()]
        return env_voices or ["default"]

    if chosen_backend == "edge":
        if norm in _EDGE_VOICES:
            return list(_EDGE_VOICES[norm])
        if norm == "zh-cn":
            return list(_EDGE_VOICES["zh-cn"])
        prefix = norm.split("-")[0]
        for loc, pool in _EDGE_VOICES.items():
            if prefix == "zh" and loc == "zh-hk":
                continue
            if loc.startswith(prefix + "-") or loc == prefix:
                return list(pool)
        return []

    return []


def audio_cache_path(
    state_dir: Path,
    slug: str,
    *,
    text: str,
    lang: str = "zh-CN",
    voice: str = "",
    rate: float = 1.0,
    backend: Optional[str] = None,
    model: str = "",
    context: str = "",
) -> Path:
    """Return an opaque hash-named WAV path namespaced by backend+model so filenames never leak answers."""
    be = backend or active_tts_backend(lang, state_dir=state_dir)
    key = f"{be}|{model}|{_norm_lang(lang)}|{voice}|{rate:.2f}|{context.strip()}|{text}".encode("utf-8")
    digest = hashlib.sha256(key).hexdigest()[:20]
    return state_dir / "audio" / slug / f"{digest}.wav"


def _temp_file_in(directory: Path, suffix: str) -> Path:
    fd, raw = tempfile.mkstemp(prefix=".audio-", suffix=suffix, dir=directory)
    os.close(fd)
    return Path(raw)


def _convert_to_wav(src_audio: Path, dst_wav: Path, *, trim_silence: bool = False) -> bool:
    """Transcode audio to 22.05kHz mono 16-bit PCM WAV.

    When `trim_silence=True` (used for TTS clips, notably `edge-tts` which appends ~1s of dead air),
    gently trims leading/trailing silence below -45 dB while preserving ~100ms lead / 120ms tail pad
    so final consonants are never clipped. Falls back to untrimmed transcoding if ffmpeg is absent
    or trimming produces an overly short clip.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    if trim_silence and ffmpeg_bin:
        af = (
            "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB:detection=peak,"
            "areverse,"
            "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB:detection=peak,"
            "areverse,"
            "adelay=100|100,"
            "apad=pad_dur=0.12"
        )
        try:
            proc = subprocess.run(
                [ffmpeg_bin, "-y", "-i", str(src_audio), "-af", af, "-ar", "22050", "-ac", "1", str(dst_wav)],
                capture_output=True,
                timeout=20,
                check=False,
            )
            # Require at least ~0.25s of PCM payload (22050 * 2 bytes * 0.25 = ~11 KB) to avoid over-trimming quiet clips
            if proc.returncode == 0 and dst_wav.exists() and dst_wav.stat().st_size > 11000:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    for cmd in (
        ([ffmpeg_bin, "-y", "-i", str(src_audio), "-ar", "22050", "-ac", "1", str(dst_wav)] if ffmpeg_bin else None),
        (["afconvert", "-f", "WAVE", "-d", "LEI16@22050", "-c", "1", str(src_audio), str(dst_wav)] if shutil.which("afconvert") else None),
    ):
        if cmd is None:
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=20, check=False)
            if proc.returncode == 0 and dst_wav.exists() and dst_wav.stat().st_size > 256:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def import_audio_clip(src_path: Path | str, state_dir: Path, slug: str) -> str:
    """Copy or transcode a local audio clip (.wav/.mp3/.m4a/.ogg) into opaque WAV cache.

    Returns the opaque basename (`clip-<hash>.wav`) inside `state/audio/<slug>/` so original
    filenames never leak blind answers (works for native language clips & music ear training).
    """
    src = Path(src_path).expanduser().resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Audio clip not found: {src}")
    raw = src.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()[:20]
    out_name = f"clip-{digest}.wav"
    out_path = state_dir / "audio" / slug / out_name
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and out_path.stat().st_size > 44:
        return out_name
    if src.suffix.lower() == ".wav" and raw[:4] == b"RIFF":
        tmp = _temp_file_in(out_path.parent, ".tmp.wav")
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, out_path)
            return out_name
        finally:
            tmp.unlink(missing_ok=True)
    tmp = _temp_file_in(out_path.parent, ".tmp.wav")
    try:
        if _convert_to_wav(src, tmp):
            os.replace(tmp, out_path)
            return out_name
    finally:
        tmp.unlink(missing_ok=True)
    raise ValueError(f"Cannot convert '{src.name}' to WAV (need .wav input or ffmpeg/afconvert).")


class QwenTTSWorker:
    """Keeps Qwen3-TTS warm in an isolated mlx-audio subprocess during `./tutor review`."""

    def __init__(self, python_bin: str, model_id: str) -> None:
        self.python_bin = python_bin
        self.model_id = model_id
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        proc = subprocess.Popen(
            [self.python_bin, "-c", _QWEN_WORKER_SCRIPT, self.model_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        ready_line = proc.stdout.readline()
        if not ready_line:
            proc.kill()
            raise RuntimeError("Qwen3-TTS worker exited before becoming ready.")
        info = json.loads(ready_line)
        if not info.get("ready"):
            proc.kill()
            raise RuntimeError("Qwen3-TTS worker failed startup handshake.")
        self._proc = proc
        return proc

    def synthesize(self, *, text: str, speaker: str, language: str, out_path: Path, instruct: str = "") -> bool:
        with self._lock:
            try:
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                req = {
                    "text": text,
                    "speaker": speaker,
                    "language": language,
                    "out_path": str(out_path),
                    "instruct": instruct,
                }
                proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                resp_line = proc.stdout.readline()
                if not resp_line:
                    self.close()
                    return False
                resp = json.loads(resp_line)
                return bool(resp.get("ok")) and out_path.exists() and out_path.stat().st_size > 256
            except (OSError, ValueError, RuntimeError):
                self.close()
                return False

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                proc.kill()


def _synthesize_qwen_oneshot(
    *,
    python_bin: str,
    model_id: str,
    text: str,
    speaker: str,
    language: str,
    out_path: Path,
    instruct: str = "",
) -> bool:
    script = (
        "import json, sys, numpy as np, soundfile as sf; "
        "from mlx_audio.tts.utils import load_model; "
        "req = json.loads(sys.argv[1]); "
        "m = load_model(req['model']); "
        "kw = {'text': req['text'], 'speaker': req['speaker'], 'language': req['language']}; "
        "kw.update({'instruct': req['instruct']}) if req.get('instruct') else None; "
        "res = list(m.generate_custom_voice(**kw)); "
        "sr = getattr(res[0], 'sample_rate', None) or getattr(m, 'sample_rate', 24000); "
        "sf.write(req['out'], np.asarray(res[0].audio, dtype=np.float32), int(sr))"
    )
    payload = json.dumps(
        {
            "model": model_id,
            "text": text,
            "speaker": speaker,
            "language": language,
            "instruct": instruct,
            "out": str(out_path),
        },
        ensure_ascii=False,
    )
    try:
        proc = subprocess.run(
            [python_bin, "-c", script, payload],
            capture_output=True,
            timeout=120,
            check=False,
        )
        return proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 256
    except (OSError, subprocess.SubprocessError):
        return False


def synthesize_wav(
    text: str,
    out_path: Path,
    *,
    lang: str = "zh-CN",
    voice: Optional[str] = None,
    voice_index: int = 0,
    rate: float = 1.0,
    context: Optional[str] = None,
    state_dir: Path | str | None = None,
    backend: Optional[str] = None,
    qwen_worker: Optional[QwenTTSWorker] = None,
) -> Optional[Path]:
    """Generate a local WAV clip using neural TTS ONLY (`elevenlabs`, `edge`, `http`, or `mlx_qwen`).

    Returns `out_path` on success or `None` if no neural backend succeeded (NEVER falls back to robot `say`).
    """
    clean = text.strip()
    if not clean:
        return None
    if out_path.exists() and out_path.stat().st_size > 256:
        return out_path

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = load_tts_config(state_dir)
    chosen_backend = backend or active_tts_backend(lang, state_dir=state_dir)
    if chosen_backend == "none":
        return None

    # 0. ElevenLabs conversational neural TTS (`eleven_v4_turbo` default + `[casual]` + `previous_text`)
    if chosen_backend == "elevenlabs":
        api_key = _elevenlabs_api_key(cfg)
        if api_key and _has_audio_converter():
            pool = pick_voices(lang, backend="elevenlabs", state_dir=state_dir)
            chosen_v = voice if voice else (pool[voice_index % len(pool)] if pool else "chris")
            model_id = str(cfg.get("model") or os.environ.get("ELENCHUS_ELEVENLABS_MODEL") or DEFAULT_ELEVENLABS_MODEL)
            url, payload = _build_elevenlabs_request(
                clean,
                lang=lang,
                voice=chosen_v,
                model_id=model_id,
                rate=rate,
                context=context,
            )
            headers = {
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
                "User-Agent": "Elenchus/1.0",
            }
            tmp_mp3 = _temp_file_in(out_path.parent, ".el.mp3")
            tmp_wav = _temp_file_in(out_path.parent, ".tmp.wav")
            try:
                req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
                with urlopen(req, timeout=30) as resp:
                    audio_data = resp.read()
                if len(audio_data) > 256:
                    tmp_mp3.write_bytes(audio_data)
                    if _convert_to_wav(tmp_mp3, tmp_wav, trim_silence=True):
                        os.replace(tmp_wav, out_path)
                        return out_path
            except (OSError, URLError, ValueError):
                pass
            finally:
                tmp_mp3.unlink(missing_ok=True)
                tmp_wav.unlink(missing_ok=True)

    # 1. Local Apple Silicon Qwen3-TTS via mlx-audio
    if chosen_backend == "mlx_qwen":
        py_bin = _detect_qwen_python(cfg.get("python"))
        if py_bin:
            model_id = str(cfg.get("model") or DEFAULT_QWEN_MODEL)
            voices = pick_voices(lang, backend="mlx_qwen", state_dir=state_dir)
            speaker = voice if (voice and voice in voices) else voices[voice_index % len(voices)]
            language = _qwen_language_name(lang)
            instruct = _qwen_instruct(language, rate)
            tmp_raw = _temp_file_in(out_path.parent, ".qwen.wav")
            tmp_wav = _temp_file_in(out_path.parent, ".tmp.wav")
            try:
                ok = (
                    qwen_worker.synthesize(
                        text=clean, speaker=speaker, language=language, out_path=tmp_raw, instruct=instruct
                    )
                    if qwen_worker is not None
                    else _synthesize_qwen_oneshot(
                        python_bin=py_bin,
                        model_id=model_id,
                        text=clean,
                        speaker=speaker,
                        language=language,
                        out_path=tmp_raw,
                        instruct=instruct,
                    )
                )
                if ok:
                    if _convert_to_wav(tmp_raw, tmp_wav, trim_silence=True):
                        os.replace(tmp_wav, out_path)
                    else:
                        os.replace(tmp_raw, out_path)
                    return out_path
            finally:
                tmp_raw.unlink(missing_ok=True)
                tmp_wav.unlink(missing_ok=True)

    # 2. OpenAI-compatible HTTP neural TTS endpoint (`ELENCHUS_TTS_URL` or state/audio/tts.json `url`)
    if chosen_backend == "http":
        tts_url = os.environ.get("ELENCHUS_TTS_URL", "").strip() or str(cfg.get("url") or "").strip()
        if tts_url:
            http_voices = pick_voices(lang, backend="http", state_dir=state_dir)
            chosen_v = voice if voice else http_voices[voice_index % len(http_voices)]
            payload = {
                "model": os.environ.get("ELENCHUS_TTS_MODEL") or str(cfg.get("model") or "tts-1"),
                "input": clean,
                "voice": chosen_v,
                "speed": max(0.5, min(2.0, rate)),
                "response_format": "wav",
            }
            headers = {"Content-Type": "application/json"}
            api_key = os.environ.get("ELENCHUS_TTS_KEY", "").strip() or str(cfg.get("api_key") or "").strip()
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            tmp_raw = _temp_file_in(out_path.parent, ".tmp.bin")
            tmp_wav = _temp_file_in(out_path.parent, ".tmp.wav")
            try:
                req = Request(tts_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
                with urlopen(req, timeout=30) as resp:
                    audio_data = resp.read()
                if len(audio_data) > 256:
                    if audio_data[:4] == b"RIFF":
                        tmp_wav.write_bytes(audio_data)
                        os.replace(tmp_wav, out_path)
                        return out_path
                    tmp_raw.write_bytes(audio_data)
                    if _convert_to_wav(tmp_raw, tmp_wav):
                        os.replace(tmp_wav, out_path)
                        return out_path
            except (OSError, URLError, ValueError):
                pass
            finally:
                tmp_raw.unlink(missing_ok=True)
                tmp_wav.unlink(missing_ok=True)

    # 3. Free neural cloud voices via edge-tts
    if chosen_backend == "edge":
        edge_cmd = _edge_tts_cmd()
        if edge_cmd and _has_audio_converter():
            edge_pool = pick_voices(lang, backend="edge", state_dir=state_dir)
            if edge_pool:
                chosen_edge = voice if (voice and "Neural" in voice) else edge_pool[voice_index % len(edge_pool)]
                pct = int(round((rate - 1.0) * 100))
                rate_arg = f"{pct:+d}%"
                tmp_mp3 = _temp_file_in(out_path.parent, ".tmp.mp3")
                tmp_wav = _temp_file_in(out_path.parent, ".tmp.wav")
                try:
                    p1 = subprocess.run(
                        [*edge_cmd, "--voice", chosen_edge, f"--rate={rate_arg}", "--text", clean, "--write-media", str(tmp_mp3)],
                        capture_output=True,
                        timeout=20,
                        check=False,
                    )
                    if p1.returncode == 0 and tmp_mp3.exists() and tmp_mp3.stat().st_size > 256:
                        if _convert_to_wav(tmp_mp3, tmp_wav, trim_silence=True):
                            os.replace(tmp_wav, out_path)
                            return out_path
                except (OSError, subprocess.SubprocessError):
                    pass
                finally:
                    tmp_mp3.unlink(missing_ok=True)
                    tmp_wav.unlink(missing_ok=True)

    return None


def parse_pinyin_syllable(raw: str) -> tuple[str, int]:
    """Normalize a single Mandarin pinyin token to (base_ascii_with_ü, tone 0..5).

    Supports both numbered (`ni3`, `lv4`, `nu:3`, `ma0`, `ma5`) and tone-marked (`nǐ`, `lǜ`) forms.
    """
    token = unicodedata.normalize("NFC", raw.strip().lower())
    token = token.replace("u:", "ü").replace("v", "ü")
    token = re.sub(r"[^a-züāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ0-5]", "", token)
    if not token:
        return "", 0

    tone = 0
    if token[-1] in "012345":
        digit = int(token[-1])
        tone = 5 if digit == 0 else digit
        token = token[:-1]

    chars: list[str] = []
    for ch in token:
        if ch in _MARK_TO_BASE_TONE:
            base, t = _MARK_TO_BASE_TONE[ch]
            chars.append(base)
            if tone == 0:
                tone = t
        else:
            chars.append(ch)
    return "".join(chars), tone


def format_pinyin_syllable(base: str, tone: int) -> str:
    """Apply standard Mandarin tone-mark placement rules to a base syllable + tone 1..5."""
    if not base or tone not in (1, 2, 3, 4):
        return base
    if "a" in base:
        idx = base.index("a")
    elif "e" in base:
        idx = base.index("e")
    elif "ou" in base:
        idx = base.index("o")
    else:
        idx = -1
        for i, ch in enumerate(base):
            if ch in _TONE_MARKS:
                idx = i
        if idx == -1:
            return base
    vowel = base[idx]
    marked = _TONE_MARKS[vowel][tone]
    return base[:idx] + marked + base[idx + 1 :]


def _one_tone_final(final: str) -> str:
    """Match a final carrying at most one tone mark, so `xīān` can never read as one syllable."""
    marked = (f"{final[:i]}[{''.join(_TONE_MARKS[ch][1:])}]{final[i + 1:]}" for i, ch in enumerate(final))
    return "|".join((final, *marked))


_PINYIN_VOWELS = "".join(ch for forms in _TONE_MARKS.values() for ch in forms)
_PINYIN_FINALS = "iao iou uai uei ia ie io iu ua ue ui uo üe ai ei ao ou a e i o u ü".split()
# A coda consonant followed by a vowel starts the next syllable; "er" is just e + r.
_PINYIN_SYLLABLE_RE = re.compile(
    rf"(?:[zcs]h|[bpmfdtnlgkhjqxrzcsyw])?(?:{'|'.join(map(_one_tone_final, _PINYIN_FINALS))})"
    rf"(?:ng(?![{_PINYIN_VOWELS}])|n(?![{_PINYIN_VOWELS}]))?(?:r(?![{_PINYIN_VOWELS}]))?[0-5]?"
)


def _split_pinyin_word(word: str) -> list[str]:
    """Split a joined pinyin word (`měishì`) into syllables, dropping punctuation; unparseable text stays whole."""
    token = unicodedata.normalize("NFC", word).lower().replace("u:", "ü").replace("v", "ü")
    out: list[str] = []
    for chunk in re.findall(rf"[a-z{_PINYIN_VOWELS}0-5]+", token):
        syllables = _PINYIN_SYLLABLE_RE.findall(chunk)
        out.extend(syllables if "".join(syllables) == chunk else [chunk])
    return out


def split_pinyin_tokens(text: str) -> list[str]:
    """Split numbered or tone-marked pinyin text into syllable tokens."""
    if not text or not text.strip():
        return []
    spaced = re.sub(r"([0-5])([a-zA-ZüÜāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ])", r"\1 \2", text.strip())
    spaced = spaced.replace("'", " ").replace("’", " ")
    raw_tokens = re.split(r"[\s,，。！？?!;；·\-]+", spaced)
    return [syllable for tok in raw_tokens for syllable in _split_pinyin_word(tok)]


def normalize_pinyin_display(text: str) -> str:
    """Convert numbered pinyin (`ni3 hao3`) to tone-marked display (`nǐ hǎo`)."""
    out: list[str] = []
    for tok in split_pinyin_tokens(text):
        base, tone = parse_pinyin_syllable(tok)
        if not base:
            continue
        out.append(format_pinyin_syllable(base, tone))
    return " ".join(out)


def diff_pinyin(
    expected_pinyin: str,
    typed_pinyin: str,
    *,
    sandhi_pinyin: Optional[str] = None,
) -> dict[str, Any]:
    """Compare typed Mandarin pinyin against expected citation (and optional sandhi) pinyin."""
    exp_tokens = [parse_pinyin_syllable(t) for t in split_pinyin_tokens(expected_pinyin)]
    exp_tokens = [(b, t) for b, t in exp_tokens if b]
    san_tokens = [parse_pinyin_syllable(t) for t in split_pinyin_tokens(sandhi_pinyin or "")]
    san_tokens = [(b, t) for b, t in san_tokens if b]
    act_tokens = [parse_pinyin_syllable(t) for t in split_pinyin_tokens(typed_pinyin)]
    act_tokens = [(b, t) for b, t in act_tokens if b]

    items: list[dict[str, Any]] = []
    all_match = len(exp_tokens) > 0 and len(exp_tokens) == len(act_tokens)
    tone_errors = 0
    spelling_errors = 0

    total = max(len(exp_tokens), len(act_tokens))
    for i in range(total):
        eb, et = exp_tokens[i] if i < len(exp_tokens) else ("", 0)
        ab, at = act_tokens[i] if i < len(act_tokens) else ("", 0)
        sb, st = san_tokens[i] if i < len(san_tokens) else (eb, et)

        exp_neutral = et in (0, 5)
        act_neutral = at in (0, 5)
        san_neutral = st in (0, 5)

        base_ok = bool(eb) and eb == ab
        tone_ok = (exp_neutral and act_neutral) or (et == at)
        sandhi_tone_ok = (san_neutral and act_neutral) or (st == at)

        exact_ok = base_ok and tone_ok
        sandhi_ok = base_ok and sandhi_tone_ok and not exact_ok
        ok = exact_ok or sandhi_ok
        if not ok:
            all_match = False
            if not base_ok:
                spelling_errors += 1
            elif not tone_ok:
                tone_errors += 1

        items.append(
            {
                "expected_base": eb,
                "expected_tone": 5 if et == 0 else et,
                "expected_mark": format_pinyin_syllable(eb, et),
                "sandhi_tone": (5 if st == 0 else st) if sb else None,
                "sandhi_mark": format_pinyin_syllable(sb, st) if sb else None,
                "actual_base": ab,
                "actual_tone": 5 if at == 0 else at,
                "actual_mark": format_pinyin_syllable(ab, at) if ab else "",
                "match": ok,
                "sandhi_match": sandhi_ok,
                "tone_mismatch": base_ok and not ok,
                "spelling_mismatch": not base_ok,
            }
        )

    return {
        "exact_match": all_match,
        "tone_errors": tone_errors,
        "spelling_errors": spelling_errors,
        "items": items,
    }
