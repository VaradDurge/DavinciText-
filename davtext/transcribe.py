"""WhisperX transcription + wav2vec2 forced alignment + Silero VAD word trimming."""
from __future__ import annotations

import logging
import os
import threading
import warnings
from collections.abc import Callable

import numpy as np

warnings.filterwarnings("ignore", message=r"(?s).*torchcodec")  # pyannote optional decoder, unused

import torch
import whisperx
from silero_vad import get_speech_timestamps, load_silero_vad
from whisperx.alignment import DEFAULT_ALIGN_MODELS_HF, DEFAULT_ALIGN_MODELS_TORCH

from .captions import clean_words

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MODELS = ["large-v3-turbo", "large-v3", "medium", "small"]
ALIGN_LANGUAGES = sorted({*DEFAULT_ALIGN_MODELS_TORCH, *DEFAULT_ALIGN_MODELS_HF})
PEAKS_PER_SECOND = 100
ALIGN_CHUNK = 25  # segments per align call, only so we can report progress

Progress = Callable[[float, str], None]

_lock = threading.Lock()  # ponytail: one job at a time, models are big; queue is the lock
_cache: dict[tuple, object] = {}


def _device() -> tuple[str, str]:
    # faster-whisper (CTranslate2) has no Apple MPS backend, so Macs run on CPU int8.
    return ("cuda", "float16") if torch.cuda.is_available() else ("cpu", "int8")


def _asr(model_name: str, language: str | None):
    key = ("asr", model_name, language)
    if key not in _cache:
        device, compute = _device()
        _cache[key] = whisperx.load_model(
            model_name, device, compute_type=compute, language=language, threads=os.cpu_count() or 4
        )
    return _cache[key]


def _aligner(language: str):
    key = ("align", language)
    if key not in _cache:
        _cache[key] = whisperx.load_align_model(language_code=language, device=_device()[0])
    return _cache[key]


def detect_speech(audio: np.ndarray) -> list[tuple[float, float]]:
    if "vad" not in _cache:
        _cache["vad"] = load_silero_vad()
    stamps = get_speech_timestamps(
        torch.from_numpy(audio), _cache["vad"], sampling_rate=SAMPLE_RATE,
        min_silence_duration_ms=100, speech_pad_ms=60, return_seconds=False,
    )
    return [(s["start"] / SAMPLE_RATE, s["end"] / SAMPLE_RATE) for s in stamps]


def peaks(audio: np.ndarray) -> list[int]:
    """Max |amplitude| per 10 ms bucket, scaled 0..255 (cheap waveform for the browser)."""
    step = SAMPLE_RATE // PEAKS_PER_SECOND
    n = len(audio) // step
    if n == 0:
        return []
    buckets = np.abs(audio[: n * step]).reshape(n, step).max(axis=1)
    top = float(buckets.max()) or 1.0
    return np.round(buckets / top * 255).astype(np.uint8).tolist()


def write_wav(audio: np.ndarray, path: str) -> None:
    import wave

    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def _flatten(segments: list[dict]) -> list[dict]:
    out = []
    for seg in segments:
        for w in seg.get("words", []):
            out.append({k: w.get(k) for k in ("word", "start", "end", "score")})
    return out


def transcribe(path: str, language: str | None, model_name: str, progress: Progress) -> dict:
    if model_name not in MODELS:
        raise ValueError(f"unknown model {model_name!r}")
    if language and language not in ALIGN_LANGUAGES:
        raise ValueError(f"no word-alignment model for language {language!r}")
    with _lock:
        progress(0.01, "Decoding audio (ffmpeg)")
        audio = whisperx.load_audio(path)  # 16 kHz mono float32, same timebase as all timings
        duration = len(audio) / SAMPLE_RATE
        if duration < 0.2:
            raise ValueError("file has no usable audio")

        progress(0.04, "Detecting speech (Silero VAD)")
        speech = detect_speech(audio)
        if not speech:
            raise ValueError("no speech detected in this file")

        progress(0.07, f"Loading {model_name} (first run downloads it)")
        model = _asr(model_name, language)
        progress(0.10, "Transcribing (first update after the first batch of audio)")
        result = model.transcribe(
            audio, batch_size=8, language=language,
            progress_callback=lambda p: progress(0.10 + 0.60 * p / 100, "Transcribing"),
        )
        lang = result["language"]
        if lang not in ALIGN_LANGUAGES:
            raise ValueError(f"detected language {lang!r} has no word-alignment model; pick a language manually")

        progress(0.71, f"Loading alignment model ({lang})")
        align_model, meta = _aligner(lang)
        segments = result["segments"]
        aligned: list[dict] = []
        for i in range(0, len(segments), ALIGN_CHUNK):
            chunk = segments[i : i + ALIGN_CHUNK]
            aligned.extend(whisperx.align(chunk, align_model, meta, audio, _device()[0])["segments"])
            progress(0.72 + 0.25 * min(1.0, (i + ALIGN_CHUNK) / max(len(segments), 1)), "Aligning words")

        words = clean_words(_flatten(aligned), speech)
        progress(0.99, "Finishing")
        return {
            "language": lang,
            "model": model_name,
            "duration": duration,
            "words": [{"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3), "score": w.score} for w in words],
            "speech": [[round(s, 3), round(e, 3)] for s, e in speech],
            "audio": audio,
        }
