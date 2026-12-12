"""ASR transcriber (placeholder for future implementation)."""

import sys
from abc import ABC, abstractmethod

import torch

### DO NOT IMPORT SILERO. It sets torch.get_num_threads() to 1!!!!!!!!!!!!!!!
# from silero_vad import get_speech_timestamps, load_silero_vad
from zipformer_lt import ZipformerLT, load_audio
from zipformer_lt.asr import _make_transcription, Transcription

from common.exceptions import JobProcessingError
from common.logging_config import LoggerMixin

SAMPLE_RATE = 16000
MAX_SECONDS = 30
OVERLAP_SECONDS = 2
CHUNKS_PER_BATCH = 8


class VADWrapper(LoggerMixin):
    """Wrapper for Silero VAD to ensure correct thread usage."""

    def __init__(self):
        """Initialize VAD wrapper."""
        tc = torch.get_num_threads()
        self.logger.info("Initializing VADWrapper", num_threads=tc)
        try:
            from silero_vad import load_silero_vad, get_speech_timestamps

            self._vad = load_silero_vad(onnx=True)
            self._get_speech_timestamps = get_speech_timestamps
            self.logger.info("after_vad", num_threads=torch.get_num_threads())
        finally:
            torch.set_num_threads(tc)
            self.logger.info("after_restore", num_threads=torch.get_num_threads())

    def get_speech_timestamps(self, audio, sampling_rate, return_seconds=False):
        return self._get_speech_timestamps(
            torch.from_numpy(audio),
            self._vad,
            sampling_rate=sampling_rate,
            return_seconds=return_seconds,
        )


class TranscriberBase(ABC, LoggerMixin):
    """Base class for ASR transcribers."""

    @abstractmethod
    def transcribe(self, audio_file_path: str) -> str:
        """Transcribe audio file to text.

        Args:
            audio_file_path: Path to audio file

        Returns:
            Transcribed text

        Raises:
            JobProcessingError: If transcription fails
        """
        pass


class ZipformerSSLTranscriber(TranscriberBase):
    """Simple placeholder transcriber for demonstration."""

    def __init__(self, model_path: str):
        """Initialize transcriber."""
        self.logger.info("zipformer", model_path=model_path)
        self.logger.info("torch", num_threads=torch.get_num_threads())
        self.asr = ZipformerLT.load(model_path)
        self.logger.info("zipformer loaded")
        self.vad = VADWrapper()
        self.logger.info("silero vad loaded")
        self.logger.info("ZipformerSSLTranscriber initialized")

    def transcribe(self, audio_file_path: str) -> Transcription:
        """Transcribe audio file to text.

        Args:
            audio_file_path: Path to audio file

        Returns:
            Transcribed text placeholder

        Raises:
            JobProcessingError: If transcription fails
        """
        try:
            if not audio_file_path:
                raise JobProcessingError("unknown", "Audio file path is empty")

            self.logger.info("transcribing_audio", file_path=audio_file_path)

            audio = load_audio(audio_file_path)
            result = self._transcribe_long(audio)
            self.logger.info("transcription_completed", file_path=audio_file_path)
            return result
        except JobProcessingError:
            raise
        except Exception as e:
            self.logger.error(
                "transcription_failed", file_path=audio_file_path, error=str(e)
            )
            raise JobProcessingError("unknown", str(e))

    def _transcribe_long(self, audio):
        """Return the transcript with file-relative token emission times."""
        self.logger.info("detecting_speech_regions", audio_length=len(audio))
        speech = self.vad.get_speech_timestamps(
            torch.from_numpy(audio),
            sampling_rate=SAMPLE_RATE,
            return_seconds=False,
        )
        self.logger.info("torch", num_threads=torch.get_num_threads())
        self.logger.info("detected_speech_regions", num_regions=len(speech))
        chunks = _make_chunks(speech, len(audio))
        self.logger.info("created_chunks", num_chunks=len(chunks))
        tokens = []
        inference_seconds = 0.0
        for offset in range(0, len(chunks), CHUNKS_PER_BATCH):
            group = chunks[offset : offset + CHUNKS_PER_BATCH]
            results = self.asr.transcribe_detailed(
                [(audio[start:end], SAMPLE_RATE) for start, end in group]
            )
            inference_seconds += self.asr.stats["inference_seconds"]
            for index, ((start, end), result) in enumerate(zip(group, results), offset):
                left = start
                right = end
                if index > 0 and chunks[index - 1][1] > start:
                    left = (chunks[index - 1][1] + start) / 2
                if index + 1 < len(chunks) and chunks[index + 1][0] < end:
                    right = (end + chunks[index + 1][0]) / 2
                for token, timestamp in zip(result["tokens"], result["timestamps"]):
                    position = start + timestamp * SAMPLE_RATE
                    if left <= position < right:
                        tokens.append((token, position / SAMPLE_RATE))

        print(f"Inference time: {inference_seconds:.3f} s.", file=sys.stderr)
        pieces = [token for token, _ in tokens]
        return _make_transcription(
            self.asr.sp.decode([piece.replace(" ", "▁") for piece in pieces]),
            pieces,
            [time for _, time in tokens],
        )


def _make_chunks(speech, audio_length):
    """Combine speech regions and add context without exceeding 30 seconds."""
    core_limit = (MAX_SECONDS - OVERLAP_SECONDS) * SAMPLE_RATE
    context = OVERLAP_SECONDS * SAMPLE_RATE // 2
    cores = []
    for region in speech:
        start, end = region["start"], region["end"]
        if not 0 <= start < end <= audio_length:
            raise ValueError(f"Invalid VAD region: {region}")
        while start < end:
            if cores and start < cores[-1][1]:
                raise ValueError(f"Overlapping or unordered VAD region: {region}")
            if cores and end <= cores[-1][0] + core_limit:
                cores[-1] = (cores[-1][0], end)
                break
            part_end = min(end, start + core_limit)
            cores.append((start, part_end))
            start = part_end

    return [
        (max(0, start - context), min(audio_length, end + context))
        for start, end in cores
    ]
