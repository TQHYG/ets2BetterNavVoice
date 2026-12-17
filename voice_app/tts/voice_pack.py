"""Custom local audio voice pack engine (.wav/.ogg clip stitching with automatic TTS fallback)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable

from ..models import VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine

SUPPORTED_EXTS = (".wav", ".ogg", ".mp3")


class VoicePackEngine(BaseTTSEngine):
    """Plays stitched local .wav/.ogg clips; falls back to active TTS when any clip is missing."""

    name = "voice_pack"
    display_name = "自定义语音包 (缺失自动回退)"

    def __init__(
        self,
        player: AudioPlayer,
        pack_dir: Path | str,
        fallback_provider: Callable[[], BaseTTSEngine],
    ) -> None:
        self.player = player
        self.pack_dir = Path(pack_dir)
        self.fallback_provider = fallback_provider
        self._manifest: dict[str, str] = {}
        self.reload_manifest()

    def reload_manifest(self) -> None:
        self._manifest = {}
        manifest_path = self.pack_dir / "manifest.json"
        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._manifest = {str(k): str(v) for k, v in data.items()}
            except Exception:
                self._manifest = {}

    def resolve_clip_paths(self, clip_keys: list[str]) -> list[Path] | None:
        """Resolve all clip keys to existing local files, or return None if any clip is missing."""
        if not clip_keys or not self.pack_dir.is_dir():
            return None

        resolved: list[Path] = []
        for key in clip_keys:
            found: Path | None = None
            if key in self._manifest:
                candidate = self.pack_dir / self._manifest[key]
                if candidate.is_file():
                    found = candidate
            if found is None:
                for ext in SUPPORTED_EXTS:
                    candidate = self.pack_dir / f"{key}{ext}"
                    if candidate.is_file():
                        found = candidate
                        break
            if found is None:
                return None
            resolved.append(found)
        return resolved

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set():
            return False

        clips = self.resolve_clip_paths(prompt.clip_keys)
        if clips:
            for clip_path in clips:
                if stop_event.is_set():
                    return False
                ok = self.player.play_file(clip_path, volume=volume, stop_event=stop_event)
                if not ok:
                    break
            else:
                return True

        # Missing clip(s) or playback failure -> seamlessly fallback to TTS engine
        fallback = self.fallback_provider()
        return fallback.speak(prompt, volume=volume, rate=rate, stop_event=stop_event)

    def stop(self) -> None:
        self.player.stop()
        try:
            self.fallback_provider().stop()
        except Exception:
            pass
