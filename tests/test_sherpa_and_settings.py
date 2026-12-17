"""Unit tests for AudioCache, SherpaModelManager, TTSManager fallback/cache, and TUI Settings."""

from __future__ import annotations

import io
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

from voice_app.config import AppConfig
from voice_app.models import NavSnapshot, VoicePrompt
from voice_app.tts.audio_cache import AudioCache
from voice_app.tts.base import BaseTTSEngine
from voice_app.tts.manager import TTSManager
from voice_app.tts.model_manager import (
    OFFICIAL_RELEASE_PREFIX,
    SherpaModelManager,
    build_download_url,
    detect_model_arch,
    resolve_model_files,
)


def _make_dummy_wav(duration_frames: int = 800, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * duration_frames)
    return buf.getvalue()


class _FakeSynthEngine(BaseTTSEngine):
    name = "edge"
    display_name = "FakeEdge"

    def __init__(self, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.synth_calls = 0

    def cache_identity(self) -> tuple[str, str]:
        return ("fake-model", "zh-CN-Test")

    def synthesize(self, prompt: VoicePrompt, volume: float, rate: float) -> bytes | None:
        self.synth_calls += 1
        if self.should_fail:
            return None
        return _make_dummy_wav()

    def speak(self, prompt: VoicePrompt, volume: float, rate: float, stop_event: threading.Event) -> bool:
        return not self.should_fail


class TestAudioCache(unittest.TestCase):
    def test_put_get_stats_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = AudioCache(Path(tmp) / ".tts_cache", enabled=True)
            wav = _make_dummy_wav()

            self.assertIsNone(cache.get("sherpa", "m1", "sid0", 1.0, "前方左转"))
            saved = cache.put("sherpa", "m1", "sid0", 1.0, "前方左转", wav)
            self.assertIsNotNone(saved)
            self.assertEqual(saved.suffix, ".wav")  # type: ignore[union-attr]

            hit = cache.get("sherpa", "m1", "sid0", 1.0, "前方左转")
            self.assertEqual(hit, wav)
            # Different rate misses
            self.assertIsNone(cache.get("sherpa", "m1", "sid0", 1.2, "前方左转"))

            count, _size = cache.stats()
            self.assertEqual(count, 1)
            removed = cache.clear()
            self.assertEqual(removed, 1)
            self.assertEqual(cache.stats()[0], 0)


class TestSherpaModelManager(unittest.TestCase):
    def test_builtin_catalog_and_mirror_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = SherpaModelManager(Path(tmp) / "models" / "tts")
            models = mgr.list_models()
            ids = [m.id for m in models]
            self.assertEqual(
                ids,
                [
                    "vits-melo-tts-zh_en",
                    "vits-icefall-zh-aishell3",
                    "kokoro-multi-lang-v1_1",
                ],
            )
            self.assertTrue(all(not m.installed for m in models))

            self.assertEqual(
                build_download_url("vits-melo-tts-zh_en.tar.bz2", ""),
                f"{OFFICIAL_RELEASE_PREFIX}vits-melo-tts-zh_en.tar.bz2",
            )
            self.assertEqual(
                build_download_url("vits-melo-tts-zh_en.tar.bz2", "https://ghfast.top"),
                f"https://ghfast.top/{OFFICIAL_RELEASE_PREFIX}vits-melo-tts-zh_en.tar.bz2",
            )

    def test_custom_vits_and_kokoro_autoscan_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "models" / "tts"
            # Drop a custom VITS model
            vits_dir = root / "my-custom-vits"
            vits_dir.mkdir(parents=True)
            (vits_dir / "model.onnx").write_bytes(b"onnx")
            (vits_dir / "tokens.txt").write_text("a 0\n", encoding="utf-8")
            (vits_dir / "lexicon.txt").write_text("ni n i\n", encoding="utf-8")

            # Drop a custom Kokoro model
            kokoro_dir = root / "my-custom-kokoro"
            kokoro_dir.mkdir(parents=True)
            (kokoro_dir / "model.onnx").write_bytes(b"onnx")
            (kokoro_dir / "tokens.txt").write_text("a 0\n", encoding="utf-8")
            (kokoro_dir / "voices.bin").write_bytes(b"voices")

            self.assertEqual(detect_model_arch(vits_dir), "vits")
            self.assertEqual(detect_model_arch(kokoro_dir), "kokoro")

            vits_files = resolve_model_files(vits_dir)
            kokoro_files = resolve_model_files(kokoro_dir)
            self.assertIsNotNone(vits_files)
            self.assertIsNotNone(kokoro_files)
            self.assertEqual(vits_files["arch"], "vits")  # type: ignore[index]
            self.assertEqual(kokoro_files["arch"], "kokoro")  # type: ignore[index]

            mgr = SherpaModelManager(root)
            ids = [m.id for m in mgr.list_models()]
            self.assertIn("my-custom-vits", ids)
            self.assertIn("my-custom-kokoro", ids)

            ok, _msg = mgr.delete_model("my-custom-vits")
            self.assertTrue(ok)
            self.assertNotIn("my-custom-vits", [m.id for m in mgr.list_models()])


class TestTTSManagerCacheAndFallback(unittest.TestCase):
    def test_cache_avoids_duplicate_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(root / "config.json")
            mgr = TTSManager(config=cfg, project_root=root)

            fake_eng = _FakeSynthEngine(should_fail=False)
            played: list[bytes] = []
            with mock.patch.object(
                mgr.player, "play_bytes", side_effect=lambda b, **kw: played.append(b) or True
            ):
                p = VoicePrompt(text="前方 400 米靠右驶出高速")
                ev = threading.Event()
                self.assertTrue(mgr._speak_with_cache(fake_eng, p, volume=0.9, rate=1.0, stop_event=ev))
                self.assertTrue(mgr._speak_with_cache(fake_eng, p, volume=0.9, rate=1.0, stop_event=ev))

            # Second call hits local .wav cache -> synthesize() called only once
            self.assertEqual(fake_eng.synth_calls, 1)
            self.assertEqual(len(played), 2)

    def test_fallback_chain_prefers_ready_sherpa_then_sapi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(root / "config.json")
            mgr = TTSManager(config=cfg, project_root=root)

            with mock.patch.object(mgr.sherpa_engine, "is_ready", return_value=True):
                chain = [e.name for e in mgr._fallback_chain("edge")]
                self.assertEqual(chain, ["sherpa", "sapi"])

            with mock.patch.object(mgr.sherpa_engine, "is_ready", return_value=False):
                chain = [e.name for e in mgr._fallback_chain("edge")]
                self.assertEqual(chain, ["sapi"])


class TestTUISettingsAndPersistence(unittest.TestCase):
    def test_settings_tab_navigation_and_sherpa_config_persistence(self) -> None:
        from voice_app.launcher import NavVoiceApp

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = NavVoiceApp(root)
            try:
                # Open settings with 's'
                self.assertFalse(app.settings_ui.open)
                app._handle_key("s")
                self.assertTrue(app.settings_ui.open)
                self.assertEqual(app.settings_ui.active_tab, 1)  # 语音管理

                # Adjust Sherpa CPU threads with 'n' and mirror with 'g'
                orig_threads = app.config.data["sherpa_tts"]["num_threads"]
                app._handle_key("n")
                self.assertNotEqual(app.config.data["sherpa_tts"]["num_threads"], orig_threads)

                app._handle_key("g")
                self.assertTrue(bool(app.config.data["sherpa_tts"]["github_mirror_prefix"]))

                # Switch to General tab with '1', toggle verbosity with ENTER
                app._handle_key("1")
                self.assertEqual(app.settings_ui.active_tab, 0)
                app._handle_key("ENTER")
                self.assertEqual(app.config.data["verbosity"], "concise")

                # Close settings with ESC
                app._handle_key("ESC")
                self.assertFalse(app.settings_ui.open)

                # Verify persisted to config.json
                reloaded = AppConfig(root / "config.json")
                self.assertEqual(reloaded.data["verbosity"], "concise")
                self.assertTrue(bool(reloaded.data["sherpa_tts"]["github_mirror_prefix"]))
            finally:
                app.tts.shutdown()

    def test_tui_render_dashboard_and_settings(self) -> None:
        try:
            from rich.console import Console
            from voice_app.tui import SettingsUIState, build_dashboard, build_settings_view
        except ImportError:
            self.skipTest("rich not installed in test environment")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(root / "config.json")
            tts = TTSManager(config=cfg, project_root=root)
            snap = NavSnapshot()
            console = Console(width=120, height=40, record=True)

            # Render main dashboard
            layout_main = build_dashboard(
                snap=snap,
                config=cfg,
                telemetry_alive=False,
                telemetry_status="未启动",
                bridge_alive=False,
                bridge_status="未启动",
                ts_runtime_label="Node v18 + tsx",
                tts_summary=tts.active_voice_summary(),
                recent_spoken=[],
            )
            console.print(layout_main)

            # Render Settings -> General (0) and Voice Management (1) across all engines
            for engine in ("sherpa", "edge", "sapi", "http", "voice_pack"):
                cfg.set_tts_engine(engine)
                tts.sync_from_config()
                for tab in (0, 1):
                    layout_set = build_settings_view(
                        snap=snap,
                        config=cfg,
                        tts=tts,
                        ui_state=SettingsUIState(open=True, active_tab=tab),
                        telemetry_alive=False,
                        telemetry_status="未启动",
                        bridge_alive=False,
                        bridge_status="未启动",
                        ts_runtime_label="Node v18 + tsx",
                    )
                    console.print(layout_set)




class TestModelPriorityAndWindowsKeys(unittest.TestCase):
    def test_prefers_model_onnx_over_int8_and_skips_lfs_stub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m_dir = Path(tmp) / "vits-melo-tts-zh_en"
            m_dir.mkdir()
            (m_dir / "tokens.txt").write_text("a 0\n", encoding="utf-8")
            (m_dir / "model.int8.onnx").write_bytes(b"int8-data")
            (m_dir / "model.onnx").write_bytes(b"fp32-data")

            resolved = resolve_model_files(m_dir)
            self.assertIsNotNone(resolved)
            self.assertTrue(str(resolved["model"]).endswith("model.onnx"))  # type: ignore[index]
            cands = resolved["model_candidates"]  # type: ignore[index]
            self.assertEqual(len(cands), 2)
            self.assertTrue(cands[0].endswith("model.onnx"))
            self.assertTrue(cands[1].endswith("model.int8.onnx"))

            # If model.onnx is a Git LFS pointer stub, it is rejected and int8 is used
            (m_dir / "model.onnx").write_bytes(
                b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 123\n"
            )
            resolved2 = resolve_model_files(m_dir)
            self.assertIsNotNone(resolved2)
            self.assertTrue(str(resolved2["model"]).endswith("model.int8.onnx"))  # type: ignore[index]

    def test_win32_arrow_keys_extended_and_vt100(self) -> None:
        import sys
        import types
        from voice_app.tui import read_key_nonblocking

        class _FakeMsvcrt:
            def __init__(self, seq: list[tuple[bool, str | None]]) -> None:
                # Each entry is (kbhit_result, char_if_getwch_called)
                self._kbhits = [k for k, _ in seq]
                self._chars = [c for _, c in seq if c is not None]

            def kbhit(self) -> bool:
                return self._kbhits.pop(0) if self._kbhits else False

            def getwch(self) -> str:
                return self._chars.pop(0)

        # Case 1: \xe0 + H where kbhit() returns False between prefix and scan code
        fake1 = _FakeMsvcrt([(True, "\xe0"), (False, "H")])
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(
            sys.modules, {"msvcrt": fake1}
        ):
            self.assertEqual(read_key_nonblocking(), "UP")

        # Case 2: Windows Terminal VT100 \x1b[B -> DOWN
        fake2 = _FakeMsvcrt([(True, "\x1b"), (True, "["), (True, "B")])
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(
            sys.modules, {"msvcrt": fake2}
        ):
            self.assertEqual(read_key_nonblocking(), "DOWN")

        # Case 3: Standalone ESC -> ESC
        fake3 = _FakeMsvcrt([(True, "\x1b")])
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(
            sys.modules, {"msvcrt": fake3}
        ):
            self.assertEqual(read_key_nonblocking(), "ESC")


if __name__ == "__main__":
    unittest.main()
