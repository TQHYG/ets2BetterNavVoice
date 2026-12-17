"""Main Python controller & launcher for ets2BetterNavVoice."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from rich.console import Console
from rich.live import Live

from .config import AppConfig
from .models import NavSnapshot, PRIORITY_NORMAL, VoicePrompt
from .process_manager import ProcessManager
from .state_machine import NavigationStateMachine
from .tts import TTSManager
from .tui import TerminalRawMode, build_dashboard, read_key_nonblocking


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

    def _set_toast(self, msg: str, duration: float = 3.0) -> None:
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
        k = key.lower()
        if k in ("q", "\x03"):  # Q or Ctrl+C
            return False
        if k == "e":
            new_eng = self.config.cycle_tts_engine()
            self._set_toast(f"已切换 TTS 引擎: {self.tts.active_engine_display} ({new_eng})")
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
            self._set_toast("已触发测试播报")
        elif k == "r":
            ok = self.proc_mgr.send_bridge_command({"cmd": "recalculate"})
            if ok:
                self._set_toast("已请求重新规划路线...")
            else:
                self._set_toast("算路桥未就绪，无法重算")
        return True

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
                    while self._running:
                        key = read_key_nonblocking()
                        if key is not None:
                            if not self._handle_key(key):
                                self._running = False
                                break

                        toast = (
                            self._status_toast
                            if time.monotonic() < self._toast_until
                            else ""
                        )
                        with self._snap_lock:
                            snap = self._snapshot

                        layout = build_dashboard(
                            snap=snap,
                            config=self.config,
                            telemetry_alive=self.proc_mgr.is_telemetry_alive(),
                            telemetry_status=self.proc_mgr.telemetry_status,
                            bridge_alive=self.proc_mgr.is_bridge_alive(),
                            bridge_status=self.proc_mgr.bridge_status,
                            ts_runtime_label=self.proc_mgr.ts_runtime.label,
                            tts_display=self.tts.active_engine_display,
                            recent_spoken=list(self.tts.history),
                            status_toast=toast,
                        )
                        live.update(layout, refresh=True)
                        time.sleep(0.12)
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
