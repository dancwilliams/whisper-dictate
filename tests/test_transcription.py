"""Tests for transcription functionality."""

from unittest.mock import MagicMock, patch

import pytest

from whisper_dictate.transcription import TranscriptionError, load_model, transcribe_audio


def _seg(text: str, compression_ratio: float = 1.5) -> MagicMock:
    return MagicMock(text=text, compression_ratio=compression_ratio)


class TestTranscription:
    """Test transcription functionality."""

    def test_transcribe_audio_success(self):
        """Test successful transcription."""
        mock_model = MagicMock()
        mock_segment = _seg("Hello world")
        mock_model.transcribe.return_value = ([mock_segment], {})

        audio_data = b"fake audio data"
        result = transcribe_audio(mock_model, audio_data)

        assert result == "Hello world"
        mock_model.transcribe.assert_called_once()

    def test_transcribe_audio_multiple_segments(self):
        """Test transcription with multiple segments."""
        mock_model = MagicMock()
        mock_segments = [
            _seg("Hello"),
            _seg(" world"),
            _seg("!"),
        ]
        mock_model.transcribe.return_value = (mock_segments, {})

        audio_data = b"fake audio data"
        result = transcribe_audio(mock_model, audio_data)

        assert result == "Hello world!"

    def test_transcribe_audio_empty_result(self):
        """Test transcription with empty result."""
        mock_model = MagicMock()
        mock_model.transcribe.return_value = ([], {})

        audio_data = b"fake audio data"
        result = transcribe_audio(mock_model, audio_data)

        assert result == ""

    def test_transcribe_audio_error(self):
        """Test transcription error handling."""
        mock_model = MagicMock()
        mock_model.transcribe.side_effect = Exception("Transcription failed")

        audio_data = b"fake audio data"
        with pytest.raises(TranscriptionError, match="Transcription failed"):
            transcribe_audio(mock_model, audio_data)

    def test_transcribe_audio_with_vad(self):
        """Test transcription with VAD enabled."""
        mock_model = MagicMock()
        mock_segment = _seg("Hello world")
        mock_model.transcribe.return_value = ([mock_segment], {})

        audio_data = b"fake audio data"
        result = transcribe_audio(
            mock_model,
            audio_data,
            vad_filter=True,
            vad_parameters={
                "threshold": 0.5,
                "min_speech_duration_ms": 250,
                "min_silence_duration_ms": 500,
                "speech_pad_ms": 400,
            },
        )

        assert result == "Hello world"
        mock_model.transcribe.assert_called_once()
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["vad_filter"] is True
        assert call_kwargs["vad_parameters"]["threshold"] == 0.5
        assert call_kwargs["vad_parameters"]["min_speech_duration_ms"] == 250

    def test_transcribe_audio_vad_disabled_by_default(self):
        """Test that VAD is disabled by default for backward compatibility."""
        mock_model = MagicMock()
        mock_segment = _seg("Test")
        mock_model.transcribe.return_value = ([mock_segment], {})

        audio_data = b"fake audio data"
        # Don't specify vad_filter, should default to False
        result = transcribe_audio(mock_model, audio_data)

        assert result == "Test"
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["vad_filter"] is False

    def test_transcribe_audio_hallucination_prevention(self):
        """Test hallucination prevention thresholds."""
        mock_model = MagicMock()
        mock_segment = _seg("Valid text")
        mock_model.transcribe.return_value = ([mock_segment], {})

        result = transcribe_audio(
            mock_model,
            b"audio",
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
            no_speech_threshold=0.6,
        )

        assert result == "Valid text"
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["compression_ratio_threshold"] == 2.4
        assert call_kwargs["log_prob_threshold"] == -1.0
        assert call_kwargs["no_speech_threshold"] == 0.6

    def test_transcribe_audio_drops_repetition_loop(self):
        """A 30.1 s clip on 2026-12-10 ended in a 0.1 s window that came back as a
        loop with ratio 19.5; at temperature 0 faster-whisper keeps it, so we drop it."""
        mock_model = MagicMock()
        loop = " I'm going to show you what" * 40
        mock_model.transcribe.return_value = (
            [_seg(" it'll show this image.", 1.64), _seg(loop, 19.5)],
            {},
        )

        result = transcribe_audio(mock_model, b"audio", compression_ratio_threshold=2.4)

        assert result == "it'll show this image."
        assert mock_model.transcribe.call_args.kwargs["condition_on_previous_text"] is False

    def test_transcribe_audio_with_initial_prompt(self):
        """Test transcription with initial prompt."""
        mock_model = MagicMock()
        mock_segment = _seg("Technical content")
        mock_model.transcribe.return_value = ([mock_segment], {})

        result = transcribe_audio(
            mock_model, b"audio", initial_prompt="Technical discussion about Python and APIs."
        )

        assert result == "Technical content"
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["initial_prompt"] == "Technical discussion about Python and APIs."

    def test_transcribe_audio_with_hotwords(self):
        """Hotwords must reach the model, or the vocabulary never reaches the
        recognizer and the glossary is left patching it afterwards."""
        mock_model = MagicMock()
        mock_segment = _seg("Traefik is up")
        mock_model.transcribe.return_value = ([mock_segment], {})

        result = transcribe_audio(mock_model, b"audio", hotwords="Traefik, threatfax")

        assert result == "Traefik is up"
        assert mock_model.transcribe.call_args.kwargs["hotwords"] == "Traefik, threatfax"

    def test_transcribe_audio_without_hotwords_passes_none(self):
        mock_model = MagicMock()
        mock_segment = _seg("Test")
        mock_model.transcribe.return_value = ([mock_segment], {})

        transcribe_audio(mock_model, b"audio")

        assert mock_model.transcribe.call_args.kwargs["hotwords"] is None

    def test_transcribe_audio_with_temperature(self):
        """Test transcription with temperature parameter."""
        mock_model = MagicMock()
        mock_segment = _seg("Test")
        mock_model.transcribe.return_value = ([mock_segment], {})

        result = transcribe_audio(mock_model, b"audio", temperature=0.5)

        assert result == "Test"
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["temperature"] == 0.5

    def test_transcribe_audio_with_beam_size(self):
        """Test transcription with custom beam size."""
        mock_model = MagicMock()
        mock_segment = _seg("Test")
        mock_model.transcribe.return_value = ([mock_segment], {})

        result = transcribe_audio(mock_model, b"audio", beam_size=10)

        assert result == "Test"
        call_kwargs = mock_model.transcribe.call_args.kwargs
        assert call_kwargs["beam_size"] == 10

    @patch("whisper_dictate.transcription.WhisperModel")
    @patch("whisper_dictate.transcription.normalize_compute_type")
    def test_load_model(self, mock_normalize, mock_whisper_model):
        """Test model loading."""
        mock_normalize.return_value = "float16"
        mock_model_instance = MagicMock()
        mock_whisper_model.return_value = mock_model_instance

        result = load_model("small", "cuda", "float16")

        assert result == mock_model_instance
        mock_normalize.assert_called_once_with("cuda", "float16")
        mock_whisper_model.assert_called_once_with("small", device="cuda", compute_type="float16")
