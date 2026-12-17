"""External HTTP / OpenAI-compatible TTS backend (sherpa-onnx, GPT-SoVITS, Kokoro)."""

from __future__ import annotations

import threading

import httpx

from ..models import VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine


class HttpTTSEngine(BaseTTSEngine):
    """OpenAI /v1/audio/speech compatible HTTP TTS engine."""

    name = "http"
    display_name = "HTTP / OpenAI 兼容 TTS"

    def __init__(
        self,
        player: AudioPlayer,
        url: str = "http://127.0.0.1:8880/v1/audio/speech",
        api_key: str = "",
        model: str = "kokoro",
        voice: str = "zf_xiaoxiao",
        response_format: str = "wav",
        timeout_sec: float = 10.0,
    ) -> None:
        self.player = player
        self.url = url
        self.api_key = api_key
        self.model = model
        self.voice = voice
        self.response_format = response_format
        self.timeout_sec = float(timeout_sec)

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set() or not self.url:
            return False

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model,
            "input": prompt.text,
            "voice": self.voice,
            "response_format": self.response_format,
            "speed": round(max(0.5, min(2.0, rate)), 2),
        }

        try:
            with httpx.Client(timeout=self.timeout_sec) as client:
                resp = client.post(self.url, json=payload, headers=headers)
                resp.raise_for_status()
                audio_bytes = resp.content
        except Exception:
            return False

        if not audio_bytes or stop_event.is_set():
            return False
        return self.player.play_bytes(audio_bytes, volume=volume, stop_event=stop_event)

    def stop(self) -> None:
        self.player.stop()
