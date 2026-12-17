"""Abstract base class for pluggable TTS engines."""

from __future__ import annotations

import abc
import threading

from ..models import VoicePrompt


class BaseTTSEngine(abc.ABC):
    name: str = "base"
    display_name: str = "Base TTS"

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
