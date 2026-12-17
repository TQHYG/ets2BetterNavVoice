"""Main Python controller & launcher for ets2BetterNavVoice."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from rich.console import Console
from rich.live import Live

from .config import AppConfig
from .models import NavSnapshot
from .process_manager import ProcessManager
from .state_machine import NavigationStateMachine
from .tts import TTSManager
from .tts.edge_tts_engine import EDGE_CN_VOICES
from .tts.model_manager import PRESET_MIRRORS
from .tts.sapi_tts import SAPI_VOICE_HINTS
from .tui import (
    SettingsUIState,
    TerminalRawMode,
    build_dashboard,
    build_settings_view,
    get_general_setting_rows,
    read_key_nonblocking,
)


class NavVoiceApp:
    """Orchestrates subprocesses, bridge JSONL ingestion, state machine, TTS, and TUI."""

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or Path(__file__).resolve().parent.parent
        self.config = AppConfig(self.project_root / "config.json")
        self.state_machine = NavigationStateMachine(self.config.data.get("alerts"))
        self.tts = TTSManager(self.config, project_root=self.project_root)
        self.proc_mgr = ProcessManager(
            project_root=self.project_root,
            telemetry_ws_url=str(self.config.data.get("telemetry_ws_url", "ws://127.0.0.1:30001")),
            bridge_interval_ms=int(self.config.data.get("bridge_interval_ms", 200)),
            route_mode=str(self.config.data.get("route_mode", "best")),
        )

        self._snap_lock = threading.Lock()
        self._snapshot = NavSnapshot()
        self._running = False
        self._reader_thread: threading.Thread | None = None
        self._status_toast = ""
        self._toast_until = 0.0
        self.settings_ui = SettingsUIState()

    def _set_toast(self, msg: str, duration: float = 3.5) -> None:
        self._status_toast = msg
        self._toast_until = time.monotonic() + duration

    def _bridge_reader_loop(self) -> None:
        proc = self.proc_mgr.bridge_proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                if not self._running:
                    break
                raw = line.strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                snap = NavSnapshot.from_dict(data)
                with self._snap_lock:
                    self._snapshot = snap

                verbosity = str(self.config.data.get("verbosity", "detailed"))
                prompts = self.state_machine.process(snap, verbosity=verbosity)  # type: ignore[arg-type]
                for p in prompts:
                    self.tts.enqueue(p)
        except Exception:
            pass

    def _handle_key(self, key: str) -> bool:
        """Process a hotkey press. Returns False when user requests quit."""
        if key == "\x03":  # Ctrl+C always exits
            return False

        if self.settings_ui.open:
            return self._handle_settings_key(key)

        k = key.lower()
        if k == "q":
            return False
        if k == "s":
            self.settings_ui.open = True
            self._set_toast("已进入设置面板 (Tab 切换选项卡，Esc 返回)")
        elif k == "e":
            self.config.cycle_tts_engine()
            self.tts.sync_from_config()
            self._set_toast(f"已切换语音: {self.tts.active_voice_summary()}")
        elif k == "v":
            new_v = self.config.cycle_verbosity()
            self._set_toast(f"已切换啰嗦等级: {new_v}")
        elif k in ("+", "="):
            vol = self.config.adjust_volume(0.1)
            self._set_toast(f"音量: {int(round(vol * 100))}%")
        elif k in ("-", "_"):
            vol = self.config.adjust_volume(-0.1)
            self._set_toast(f"音量: {int(round(vol * 100))}%")
        elif k == "]":
            rate = self.config.adjust_rate(0.1)
            self._set_toast(f"语速: {rate:.1f}x")
        elif k == "[":
            rate = self.config.adjust_rate(-0.1)
            self._set_toast(f"语速: {rate:.1f}x")
        elif k == "m":
            muted = self.config.toggle_mute()
            if muted:
                self.tts.clear_and_stop()
                self._set_toast("已静音")
            else:
                self._set_toast("已取消静音")
        elif k == "t":
            self.tts.speak_test()
            self._set_toast(f"已触发试听 ({self.tts.active_voice_summary()})")
        elif k == "r":
            ok = self.proc_mgr.send_bridge_command({"cmd": "recalculate"})
            self._set_toast("已请求重新规划路线..." if ok else "算路桥未就绪，无法重算")
        return True

    def _handle_settings_key(self, key: str) -> bool:
        k = key.lower() if len(key) == 1 else key

        if k in ("ESC", "s", "b"):
            self.settings_ui.open = False
            self._set_toast("已返回主导航仪表盘")
            return True
        if k == "q":
            return False
        if k == "TAB":
            self.settings_ui.active_tab = 1 - self.settings_ui.active_tab
            return True
        if k == "1":
            self.settings_ui.active_tab = 0
            return True
        if k == "2":
            self.settings_ui.active_tab = 1
            return True
        if k == "t":
            self.tts.speak_test()
            self._set_toast(f"正在试听: {self.tts.active_voice_summary()}")
            return True
        if k == "c":
            removed = self.tts.cache.clear()
            self._set_toast(f"已清空本地音频缓存 ({removed} 个文件)")
            return True

        if self.settings_ui.active_tab == 0:
            self._handle_general_tab_key(k)
        else:
            self._handle_voice_tab_key(k)
        return True

    def _handle_general_tab_key(self, k: str) -> None:
        rows = get_general_setting_rows(self.config, self.tts)
        if not rows:
            return
        if k in ("UP", "k"):
            self.settings_ui.general_cursor = (self.settings_ui.general_cursor - 1) % len(rows)
            return
        if k in ("DOWN", "j"):
            self.settings_ui.general_cursor = (self.settings_ui.general_cursor + 1) % len(rows)
            return
        if k not in ("ENTER", "LEFT", "RIGHT", " "):
            return

        row_id = rows[self.settings_ui.general_cursor][0]
        step = -1 if k == "LEFT" else 1

        if row_id == "verbosity":
            v = self.config.cycle_verbosity()
            self._set_toast(f"啰嗦等级: {v}")
        elif row_id == "volume":
            vol = self.config.adjust_volume(0.1 * step)
            self._set_toast(f"音量: {int(round(vol * 100))}%")
        elif row_id == "rate":
            rate = self.config.adjust_rate(0.1 * step)
            self._set_toast(f"语速: {rate:.1f}x")
        elif row_id == "muted":
            muted = self.config.toggle_mute()
            if muted:
                self.tts.clear_and_stop()
            self._set_toast("已静音" if muted else "已取消静音")
        elif row_id == "route_mode":
            mode = self.config.cycle_route_mode()
            self.proc_mgr.send_bridge_command({"cmd": "set_route_mode", "mode": mode})
            self._set_toast(f"路线偏好: {mode}")
        elif row_id == "cache_enabled":
            enabled = self.config.toggle_cache_enabled()
            self.tts.sync_from_config()
            self._set_toast("已开启本地音频缓存" if enabled else "已关闭本地音频缓存")
        elif row_id == "cache_clear":
            removed = self.tts.cache.clear()
            self._set_toast(f"已清空 {removed} 条缓存音频")
        elif row_id == "overspeed_tol":
            val = self.config.cycle_alert_option("overspeed_tolerance_kmh", (0, 5, 10))
            self.state_machine.alerts = self.config.data.get("alerts", {})
            self._set_toast(f"超速容差: +{val} km/h")
        elif row_id == "chained_gap":
            val = self.config.cycle_alert_option("chained_turn_gap_meters", (150, 250, 350))
            self.state_machine.alerts = self.config.data.get("alerts", {})
            self._set_toast(f"连续路口串联阈值: {val} 米")
        elif row_id == "long_straight":
            val = self.config.cycle_alert_option("long_straight_min_meters", (1500, 2000, 3000))
            self.state_machine.alerts = self.config.data.get("alerts", {})
            self._set_toast(f"长直道提示阈值: {val} 米")
        elif row_id == "low_fuel":
            val = self.config.cycle_alert_option("low_fuel_percent", (10, 15, 20))
            self.state_machine.alerts = self.config.data.get("alerts", {})
            self._set_toast(f"低油量预警阈值: {val}%")
        elif row_id == "fatigue":
            val = self.config.cycle_alert_option("fatigue_warning_minutes", (60, 90, 120))
            self.state_machine.alerts = self.config.data.get("alerts", {})
            self._set_toast(f"疲劳提醒门槛: {val} 分钟")

    def _handle_voice_tab_key(self, k: str) -> None:
        if k == "e":
            self.config.cycle_tts_engine()
            self.tts.sync_from_config()
            self.settings_ui.voice_cursor = 0
            self._set_toast(f"已切换 TTS 引擎: {self.tts.active_voice_summary()}")
            return

        eng = self.tts.active_engine_name

        if eng == "sherpa":
            self._handle_sherpa_settings_key(k)
        elif eng == "edge":
            if k in ("UP", "k"):
                self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor - 1) % len(EDGE_CN_VOICES)
            elif k in ("DOWN", "j"):
                self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor + 1) % len(EDGE_CN_VOICES)
            elif k in ("ENTER", " "):
                vid, desc = EDGE_CN_VOICES[self.settings_ui.voice_cursor]
                self.config.data.setdefault("edge_tts", {})["voice"] = vid
                self.config.save()
                self.tts.sync_from_config()
                self._set_toast(f"已选择 Edge 音色: {desc}")
        elif eng == "sapi":
            if k in ("UP", "k"):
                self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor - 1) % len(SAPI_VOICE_HINTS)
            elif k in ("DOWN", "j"):
                self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor + 1) % len(SAPI_VOICE_HINTS)
            elif k in ("ENTER", " "):
                hint = SAPI_VOICE_HINTS[self.settings_ui.voice_cursor]
                self.config.data.setdefault("sapi_tts", {})["voice_hint"] = hint
                self.config.save()
                self.tts.sync_from_config()
                self._set_toast(f"已设置 SAPI5 音色提示: {hint}")
        elif eng == "http":
            if k in ("ENTER", " "):
                fmt = self.config.cycle_http_format()
                self.tts.sync_from_config()
                self._set_toast(f"HTTP TTS 返回格式: {fmt}")
        elif eng == "voice_pack":
            if k in ("ENTER", " "):
                fb = self.config.cycle_voice_pack_fallback()
                self._set_toast(f"语音包缺失回退引擎: {fb}")
            elif k == "l":
                self.tts.voice_pack_engine.reload_manifest()
                self._set_toast(
                    f"已重载语音包清单 ({len(self.tts.voice_pack_engine._manifest)} 条)"
                )

    def _handle_sherpa_settings_key(self, k: str) -> None:
        models = self.tts.model_manager.list_models()
        if not models:
            return
        self.settings_ui.voice_cursor = max(0, min(len(models) - 1, self.settings_ui.voice_cursor))
        selected = models[self.settings_ui.voice_cursor]

        if k in ("UP", "k"):
            self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor - 1) % len(models)
        elif k in ("DOWN", "j"):
            self.settings_ui.voice_cursor = (self.settings_ui.voice_cursor + 1) % len(models)
        elif k in ("LEFT", ","):
            active_spec = self.tts.model_manager.get_model(self.tts.sherpa_engine.model_id)
            max_sid = active_spec.max_sid if active_spec else 200
            new_sid = self.config.adjust_sherpa_sid(-1, max_sid=max_sid)
            self.tts.sync_from_config()
            self._set_toast(f"说话人 ID (sid): {new_sid}")
        elif k in ("RIGHT", "."):
            active_spec = self.tts.model_manager.get_model(self.tts.sherpa_engine.model_id)
            max_sid = active_spec.max_sid if active_spec else 200
            new_sid = self.config.adjust_sherpa_sid(1, max_sid=max_sid)
            self.tts.sync_from_config()
            self._set_toast(f"说话人 ID (sid): {new_sid}")
        elif k == "<":
            active_spec = self.tts.model_manager.get_model(self.tts.sherpa_engine.model_id)
            max_sid = active_spec.max_sid if active_spec else 200
            new_sid = self.config.adjust_sherpa_sid(-10, max_sid=max_sid)
            self.tts.sync_from_config()
            self._set_toast(f"说话人 ID (sid): {new_sid}")
        elif k == ">":
            active_spec = self.tts.model_manager.get_model(self.tts.sherpa_engine.model_id)
            max_sid = active_spec.max_sid if active_spec else 200
            new_sid = self.config.adjust_sherpa_sid(10, max_sid=max_sid)
            self.tts.sync_from_config()
            self._set_toast(f"说话人 ID (sid): {new_sid}")
        elif k == "n":
            threads = self.config.cycle_sherpa_threads()
            self.tts.sync_from_config()
            self._set_toast(f"Sherpa-ONNX CPU 推理线程数: {threads}")
        elif k == "g":
            label, _url = self.config.cycle_github_mirror(PRESET_MIRRORS)
            self._set_toast(f"下载源切换为: {label}")
        elif k in ("ENTER", "u", " "):
            if selected.installed:
                self.config.set_sherpa_model(selected.id, default_sid=selected.default_sid)
                self.tts.sync_from_config()
                self._set_toast(f"已切换离线语音包: {selected.id} (sid={selected.default_sid})")
            else:
                self._start_model_download(selected.id)
        elif k == "d":
            self._start_model_download(selected.id)
        elif k in ("x", "DEL"):
            if not selected.installed:
                self._set_toast("该模型尚未安装")
                return
            if self.tts.sherpa_engine.model_id == selected.id:
                self.tts.clear_and_stop()
                self.tts.sherpa_engine.unload()
            ok, msg = self.tts.model_manager.delete_model(selected.id)
            self._set_toast(msg)

    def _start_model_download(self, model_id: str) -> None:
        mirror = str(self.config.data.get("sherpa_tts", {}).get("github_mirror_prefix", ""))

        def _on_done(mid: str, success: bool, msg: str) -> None:
            if success:
                spec = self.tts.model_manager.get_model(mid)
                if spec:
                    self.config.set_sherpa_model(mid, default_sid=spec.default_sid)
                    self.tts.sync_from_config()
                self._set_toast(f"模型 {mid} 下载解压完成并已启用！按 T 试听", duration=5.0)
            else:
                self._set_toast(f"下载失败: {msg}", duration=5.0)

        _ok, msg = self.tts.model_manager.start_download(
            model_id, mirror_prefix=mirror, on_complete=_on_done
        )
        self._set_toast(msg)

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        self._running = True
        self.proc_mgr.install_signal_handlers(on_exit=self.stop)
        self.tts.start()
        self.proc_mgr.start_all()

        self._reader_thread = threading.Thread(
            target=self._bridge_reader_loop,
            name="bridge-stdout-reader",
            daemon=True,
        )
        self._reader_thread.start()

        console = Console()
        try:
            with TerminalRawMode():
                with Live(
                    console=console,
                    screen=True,
                    refresh_per_second=6,
                    auto_refresh=False,
                ) as live:
                    last_render = 0.0
                    while self._running:
                        handled_input = False
                        while True:
                            key = read_key_nonblocking()
                            if key is None:
                                break
                            handled_input = True
                            if not self._handle_key(key):
                                self._running = False
                                break
                        if not self._running:
                            break

                        now = time.monotonic()
                        if handled_input or (now - last_render) >= 0.15:
                            last_render = now
                            toast = (
                                self._status_toast
                                if now < self._toast_until
                                else ""
                            )
                            with self._snap_lock:
                                snap = self._snapshot

                            if self.settings_ui.open:
                                layout = build_settings_view(
                                    snap=snap,
                                    config=self.config,
                                    tts=self.tts,
                                    ui_state=self.settings_ui,
                                    telemetry_alive=self.proc_mgr.is_telemetry_alive(),
                                    telemetry_status=self.proc_mgr.telemetry_status,
                                    bridge_alive=self.proc_mgr.is_bridge_alive(),
                                    bridge_status=self.proc_mgr.bridge_status,
                                    ts_runtime_label=self.proc_mgr.ts_runtime.label,
                                    status_toast=toast,
                                )
                            else:
                                layout = build_dashboard(
                                    snap=snap,
                                    config=self.config,
                                    telemetry_alive=self.proc_mgr.is_telemetry_alive(),
                                    telemetry_status=self.proc_mgr.telemetry_status,
                                    bridge_alive=self.proc_mgr.is_bridge_alive(),
                                    bridge_status=self.proc_mgr.bridge_status,
                                    ts_runtime_label=self.proc_mgr.ts_runtime.label,
                                    tts_summary=self.tts.active_voice_summary(),
                                    recent_spoken=list(self.tts.history),
                                    status_toast=toast,
                                )
                            live.update(layout, refresh=True)
                        time.sleep(0.02)
        except KeyboardInterrupt:
            pass
        finally:
            self._running = False
            self.tts.shutdown()
            self.proc_mgr.cleanup()


def main() -> None:
    app = NavVoiceApp()
    app.run()


if __name__ == "__main__":
    main()
