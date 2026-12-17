"""Microsoft Edge-TTS natural Chinese neural voice backend."""

from __future__ import annotations

import asyncio
import threading

from ..models import VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine


class EdgeTTSEngine(BaseTTSEngine):
    """Online neural TTS using Microsoft Edge-TTS (zh-CN-XiaoxiaoNeural etc.)."""

    name = "edge"
    display_name = "Edge-TTS (微软自然语音)"

    def __init__(
        self,
        player: AudioPlayer,
        voice: str = "zh-CN-XiaoxiaoNeural",
    ) -> None:
        self.player = player
        self.voice = voice

    @staticmethod
    def _format_rate(rate: float) -> str:
        pct = int(round((rate - 1.0) * 100))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    @staticmethod
    def _format_volume(volume: float) -> str:
        pct = int(round((volume - 1.0) * 100))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    async def _synthesize(self, text: str, rate: float, volume: float) -> bytes:
        import edge_tts  # type: ignore

        comm = edge_tts.Communicate(
            text=text,
            voice=self.voice,
            rate=self._format_rate(rate),
            volume=self._format_volume(volume),
        )
        chunks: list[bytes] = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        return b"".join(chunks)

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set():
            return False
        try:
            audio_bytes = asyncio.run(self._synthesize(prompt.text, rate, volume))
        except Exception:
            return False
        if not audio_bytes or stop_event.is_set():
            return False
        return self.player.play_bytes(audio_bytes, volume=volume, stop_event=stop_event)

    def stop(self) -> None:
        self.player.stop()
