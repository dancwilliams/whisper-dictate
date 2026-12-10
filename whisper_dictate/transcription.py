"""Whisper transcription functionality."""

from typing import Any

import numpy as np
from faster_whisper import WhisperModel

from whisper_dictate.config import normalize_compute_type


class TranscriptionError(Exception):
    """Raised when transcription fails."""


def transcribe_audio(
    model: WhisperModel,
    audio: np.ndarray | bytes | memoryview,
    beam_size: int = 5,
    language: str = "en",
    vad_filter: bool = False,
    vad_parameters: dict[str, Any] | None = None,
    compression_ratio_threshold: float = 2.4,
    log_prob_threshold: float = -1.0,
    no_speech_threshold: float = 0.6,
    temperature: float | list[float] = 0.0,
    initial_prompt: str | None = None,
    hotwords: str | None = None,
) -> str:
    """
    Transcribe audio using Whisper model with VAD and hallucination prevention.

    Args:
        model: Loaded WhisperModel instance
        audio: Audio data as numpy array or compatible format
        beam_size: Beam size for decoding (default: 5)
        language: Language code (default: "en")
        vad_filter: Whether to use VAD filtering (default: False)
        vad_parameters: Custom VAD parameters (default: faster-whisper's own)
        compression_ratio_threshold: Detect repetitive hallucinations (default: 2.4)
        log_prob_threshold: Filter low-confidence segments (default: -1.0)
        no_speech_threshold: Detect silence/non-speech (default: 0.6)
        temperature: Temperature for sampling (default: 0.0 for deterministic)
        initial_prompt: Optional prompt for context/style
        hotwords: Vocabulary to bias the recognizer towards. faster-whisper
            encodes these into the prompt context and silently truncates at
            max_length // 2 (~220 tokens).

    Returns:
        Transcribed text

    Raises:
        TranscriptionError: If transcription fails
    """
    try:
        segments, info = model.transcribe(
            audio,
            beam_size=beam_size,
            vad_filter=vad_filter,
            vad_parameters=vad_parameters,
            language=language,
            compression_ratio_threshold=compression_ratio_threshold,
            log_prob_threshold=log_prob_threshold,
            no_speech_threshold=no_speech_threshold,
            temperature=temperature,
            initial_prompt=initial_prompt,
            hotwords=hotwords,
            # On, a short leftover window past a 30 s boundary repeats the prior text in a loop.
            condition_on_previous_text=False,
        )
        # The threshold only triggers a temperature retry, so at temperature 0 a looping
        # segment is kept unless dropped here.
        text = "".join(
            s.text for s in segments if s.compression_ratio <= compression_ratio_threshold
        ).strip()
        return text
    except Exception as e:
        raise TranscriptionError(f"Transcription failed: {e}") from e


def load_model(
    model_name: str,
    device: str,
    compute_type: str,
) -> WhisperModel:
    """
    Load a Whisper model with normalized compute type.

    Args:
        model_name: Model name (e.g., "small", "medium", "large-v3")
        device: Device ("cpu" or "cuda")
        compute_type: Compute type (will be normalized based on device)

    Returns:
        Loaded WhisperModel instance
    """
    normalized_compute = normalize_compute_type(device, compute_type)
    return WhisperModel(model_name, device=device, compute_type=normalized_compute)
