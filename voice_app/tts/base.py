"""Abstract base class for pluggable TTS engines."""

from __future__ import annotations

import abc
import threading

from ..models import VoicePrompt


class BaseTTSEngine(abc.ABC):
    name: str = "base"
    display_name: str = "Base TTS"

    def cache_identity(self) -> tuple[str, str]:
        """Return (model_id, voice_id) used to build the unified audio cache key."""
        return "default", "default"

    def synthesize(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
    ) -> bytes | None:
        """Optional: synthesize audio bytes (WAV/MP3) for unified caching and AudioPlayer."""
        return None

    @abc.abstractmethod
    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        """Speak the given prompt synchronously until finished or stop_event is set."""

    def stop(self) -> None:
        """Immediately interrupt any currently playing speech."""

    def close(self) -> None:
        """Release resources on shutdown."""
        self.stop()
