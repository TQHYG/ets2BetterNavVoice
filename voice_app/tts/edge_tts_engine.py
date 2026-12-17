"""Microsoft Edge-TTS natural Chinese neural voice backend."""

from __future__ import annotations

import asyncio
import threading

from ..models import VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine

EDGE_CN_VOICES: tuple[tuple[str, str], ...] = (
    ("zh-CN-XiaoxiaoNeural", "晓晓 (温暖女声·推荐)"),
    ("zh-CN-YunxiNeural", "云希 (阳光男声)"),
    ("zh-CN-YunjianNeural", "云健 (沉稳播报男声)"),
    ("zh-CN-XiaoyiNeural", "晓伊 (活泼女声)"),
    ("zh-CN-liaoning-XiaobeiNeural", "晓北 (东北话特色)"),
)


class EdgeTTSEngine(BaseTTSEngine):
    """Online neural TTS using Microsoft Edge-TTS (zh-CN-XiaoxiaoNeural etc.)."""

    name = "edge"
    display_name = "Edge-TTS (微软在线)"

    def __init__(
        self,
        player: AudioPlayer,
        voice: str = "zh-CN-XiaoxiaoNeural",
        timeout_sec: float = 6.0,
    ) -> None:
        self.player = player
        self.voice = voice
        self.timeout_sec = max(2.0, float(timeout_sec))

    def cache_identity(self) -> tuple[str, str]:
        return "edge-neural", self.voice

    @staticmethod
    def _format_rate(rate: float) -> str:
        pct = int(round((rate - 1.0) * 100))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    @staticmethod
    def _format_volume(volume: float) -> str:
        pct = int(round((volume - 1.0) * 100))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    async def _synthesize_async(self, text: str, rate: float, volume: float) -> bytes:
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

    def synthesize(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
    ) -> bytes | None:
        try:
            data = asyncio.run(
                asyncio.wait_for(
                    self._synthesize_async(prompt.text, rate, volume),
                    timeout=self.timeout_sec,
                )
            )
            return data if data else None
        except Exception:
            return None

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set():
            return False
        audio_bytes = self.synthesize(prompt, volume=volume, rate=rate)
        if not audio_bytes or stop_event.is_set():
            return False
        return self.player.play_bytes(audio_bytes, volume=volume, stop_event=stop_event)

    def stop(self) -> None:
        self.player.stop()
