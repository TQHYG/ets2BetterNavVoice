"""Windows SAPI5 / OneCore offline zero-latency TTS engine."""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

from ..models import VoicePrompt
from .base import BaseTTSEngine

SVS_FLAGS_ASYNC = 1
SVS_PURGE_BEFORE_SPEAK = 2

SAPI_VOICE_HINTS: tuple[str, ...] = ("Chinese", "Huihui", "Yaoyao", "Kangkang")


class SapiTTSEngine(BaseTTSEngine):
    """Offline zero-latency Windows SAPI5/OneCore TTS backend."""

    name = "sapi"
    display_name = "Windows SAPI5 (系统离线)"

    def __init__(self, voice_hint: str = "Chinese") -> None:
        self.voice_hint = voice_hint
        self._voice: Any = None
        self._com_initialized = False
        self._lock = threading.Lock()

    def cache_identity(self) -> tuple[str, str]:
        return "sapi5", self.voice_hint or "Chinese"

    def set_voice_hint(self, hint: str) -> None:
        self.voice_hint = hint
        if self._voice is not None:
            self._select_chinese_voice(self._voice)

    def _ensure_voice(self) -> Any:
        if sys.platform != "win32":
            return None
        if self._voice is not None:
            return self._voice
        try:
            import pythoncom  # type: ignore
            import win32com.client  # type: ignore

            if not self._com_initialized:
                pythoncom.CoInitialize()
                self._com_initialized = True
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            self._select_chinese_voice(voice)
            self._voice = voice
            return self._voice
        except Exception:
            return None

    def _select_chinese_voice(self, voice: Any) -> None:
        try:
            tokens = voice.GetVoices()
            hint = (self.voice_hint or "Chinese").lower()
            best = None
            for i in range(tokens.Count):
                token = tokens.Item(i)
                desc = str(token.GetDescription()).lower()
                if hint in desc or "zh-cn" in desc or "chinese" in desc or "huihui" in desc or "yaoyao" in desc or "kangkang" in desc:
                    best = token
                    break
            if best is not None:
                voice.Voice = best
        except Exception:
            pass

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set():
            return False

        voice = self._ensure_voice()
        if voice is not None:
            return self._speak_win32_sapi(voice, prompt.text, volume, rate, stop_event)

        return self._speak_pyttsx3(prompt.text, volume, rate, stop_event)

    def _speak_win32_sapi(
        self,
        voice: Any,
        text: str,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        try:
            with self._lock:
                voice.Volume = max(0, min(100, int(round(volume * 100))))
                sapi_rate = max(-10, min(10, int(round((rate - 1.0) * 10))))
                voice.Rate = sapi_rate
                voice.Speak(text, SVS_FLAGS_ASYNC | SVS_PURGE_BEFORE_SPEAK)

            while not stop_event.is_set():
                if voice.WaitUntilDone(40):
                    return True
            with self._lock:
                voice.Speak("", SVS_FLAGS_ASYNC | SVS_PURGE_BEFORE_SPEAK)
            return False
        except Exception:
            return False

    def _speak_pyttsx3(
        self,
        text: str,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        try:
            import pyttsx3  # type: ignore

            engine = pyttsx3.init()
            engine.setProperty("volume", max(0.0, min(1.0, volume)))
            engine.setProperty("rate", int(190 * rate))
            engine.say(text)
            engine.runAndWait()
            return not stop_event.is_set()
        except Exception:
            time.sleep(0.05)
            return not stop_event.is_set()

    def stop(self) -> None:
        if self._voice is not None:
            try:
                with self._lock:
                    self._voice.Speak("", SVS_FLAGS_ASYNC | SVS_PURGE_BEFORE_SPEAK)
            except Exception:
                pass
