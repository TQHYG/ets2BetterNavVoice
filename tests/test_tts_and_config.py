"""Unit tests for AppConfig persistence and VoicePack fallback logic."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from voice_app.config import AppConfig
from voice_app.models import VoicePrompt
from voice_app.tts.audio_player import AudioPlayer
from voice_app.tts.base import BaseTTSEngine
from voice_app.tts.voice_pack import VoicePackEngine


class _DummyFallbackTTS(BaseTTSEngine):
    name = "dummy"
    display_name = "Dummy"

    def __init__(self) -> None:
        self.spoken_texts: list[str] = []

    def speak(self, prompt: VoicePrompt, volume: float, rate: float, stop_event: threading.Event) -> bool:
        self.spoken_texts.append(prompt.text)
        return True


class TestConfigAndVoicePack(unittest.TestCase):
    def test_config_hot_toggle_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = AppConfig(cfg_path)
            self.assertEqual(cfg.data["tts_engine"], "sherpa")
            self.assertEqual(cfg.cycle_tts_engine(), "sapi")
            self.assertEqual(cfg.cycle_tts_engine(), "edge")
            self.assertEqual(cfg.cycle_verbosity(), "concise")
            self.assertEqual(cfg.adjust_volume(-0.2), 0.7)
            self.assertEqual(cfg.adjust_rate(0.2), 1.2)
            self.assertTrue(cfg.toggle_mute())

            # Reload from disk to verify persistence
            cfg2 = AppConfig(cfg_path)
            self.assertEqual(cfg2.data["tts_engine"], "edge")
            self.assertEqual(cfg2.data["verbosity"], "concise")
            self.assertEqual(cfg2.data["volume"], 0.7)
            self.assertEqual(cfg2.data["rate"], 1.2)
            self.assertTrue(cfg2.data["muted"])

    def test_voice_pack_missing_clip_falls_back_to_tts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack_dir = Path(tmp) / "pack"
            pack_dir.mkdir()
            (pack_dir / "manifest.json").write_text(
                json.dumps({"ahead": "a.wav"}), encoding="utf-8"
            )
            (pack_dir / "a.wav").write_bytes(b"RIFF0000WAVE")

            dummy = _DummyFallbackTTS()
            engine = VoicePackEngine(
                player=AudioPlayer(),
                pack_dir=pack_dir,
                fallback_provider=lambda: dummy,
            )

            # Complete match resolves paths
            self.assertIsNotNone(engine.resolve_clip_paths(["ahead"]))
            # Missing clip returns None and falls back to dummy TTS
            self.assertIsNone(engine.resolve_clip_paths(["ahead", "missing_clip"]))

            ok = engine.speak(
                VoicePrompt(text="前方左转", clip_keys=["ahead", "missing_clip"]),
                volume=0.9,
                rate=1.0,
                stop_event=threading.Event(),
            )
            self.assertTrue(ok)
            self.assertEqual(dummy.spoken_texts, ["前方左转"])


if __name__ == "__main__":
    unittest.main()
