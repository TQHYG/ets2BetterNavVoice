"""Subprocess lifecycle manager with CREATE_NO_WINDOW and Windows Job Object cleanup."""

from __future__ import annotations

import atexit
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@dataclass
class TSRuntimeInfo:
    kind: str  # "node_tsx" | "local_bun" | "system_bun" | "none"
    label: str
    command_prefix: list[str]


class _WindowsJobObject:
    """Assigns child processes to a Win32 Job Object with KILL_ON_JOB_CLOSE."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform != "win32":
            return
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

            ok = kernel32.SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if ok:
                self._handle = int(job)
            else:
                kernel32.CloseHandle(job)
        except Exception:
            self._handle = None

    def assign(self, proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
        if sys.platform != "win32" or not self._handle:
            return
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            # Python's Popen._handle is a Win32 process handle on Windows
            proc_handle = getattr(proc, "_handle", None)
            if proc_handle:
                kernel32.AssignProcessToJobObject(self._handle, int(proc_handle))
        except Exception:
            pass

    def close(self) -> None:
        if sys.platform != "win32" or not self._handle:
            return
        try:
            ctypes.windll.kernel32.CloseHandle(self._handle)  # type: ignore[attr-defined]
        except Exception:
            pass
        self._handle = None


def _run_version(cmd: list[str]) -> str:
    try:
        out = subprocess.check_output(
            cmd,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            timeout=5,
        )
        return out.decode("utf-8", errors="replace").strip().splitlines()[0]
    except Exception:
        return ""


def detect_ts_runtime(project_root: Path) -> TSRuntimeInfo:
    """Detect Node + local tsx (preferred) or portable local Bun fallback."""
    bridge_dir = project_root / "bridge"
    tsconfig_path = bridge_dir / "tsconfig.json"

    # 1) System Node (compatible with nvm) + local bridge/node_modules/tsx
    node_bin = shutil.which("node")
    tsx_mjs = bridge_dir / "node_modules" / "tsx" / "dist" / "cli.mjs"
    if node_bin and tsx_mjs.is_file():
        ver = _run_version([node_bin, "--version"]) or "v?"
        return TSRuntimeInfo(
            kind="node_tsx",
            label=f"Node {ver} + tsx",
            command_prefix=[node_bin, str(tsx_mjs), "--tsconfig", str(tsconfig_path)],
        )

    # 2) Portable local Bun in .runtime/bun/
    bun_name = "bun.exe" if sys.platform == "win32" else "bun"
    local_bun = project_root / ".runtime" / "bun" / bun_name
    if local_bun.is_file():
        ver = _run_version([str(local_bun), "--version"]) or "?"
        return TSRuntimeInfo(
            kind="local_bun",
            label=f"Local Bun {ver}",
            command_prefix=[str(local_bun), "run"],
        )

    # 3) System Bun fallback
    sys_bun = shutil.which("bun")
    if sys_bun:
        ver = _run_version([sys_bun, "--version"]) or "?"
        return TSRuntimeInfo(
            kind="system_bun",
            label=f"Bun {ver}",
            command_prefix=[sys_bun, "run"],
        )

    # 4) System tsx fallback (if user installed globally)
    sys_tsx = shutil.which("tsx")
    if node_bin and sys_tsx:
        ver = _run_version([node_bin, "--version"]) or "v?"
        return TSRuntimeInfo(
            kind="node_tsx",
            label=f"Node {ver} + tsx",
            command_prefix=[sys_tsx, "--tsconfig", str(tsconfig_path)],
        )

    return TSRuntimeInfo(
        kind="none",
        label="未检测到 TS 运行时 (请运行 setup_update.bat)",
        command_prefix=[],
    )


class ProcessManager:
    """Manages TruckNavTelemetry.exe and bridge/headless_bridge.ts with zero-orphan cleanup."""

    def __init__(
        self,
        project_root: Path,
        telemetry_ws_url: str = "ws://127.0.0.1:30001",
        bridge_interval_ms: int = 200,
        route_mode: str = "best",
    ) -> None:
        self.project_root = project_root
        self.telemetry_ws_url = telemetry_ws_url
        self.bridge_interval_ms = bridge_interval_ms
        self.route_mode = route_mode

        self.ts_runtime = detect_ts_runtime(project_root)
        self._job = _WindowsJobObject()

        self.telemetry_proc: subprocess.Popen[bytes] | None = None
        self.bridge_proc: subprocess.Popen[str] | None = None
        self.telemetry_status = "未启动"
        self.bridge_status = "未启动"
        self.last_bridge_error = ""

        self._lock = threading.Lock()
        self._cleaned_up = False
        self._stderr_thread: threading.Thread | None = None

        atexit.register(self.cleanup)

    def install_signal_handlers(self, on_exit: Callable[[], None] | None = None) -> None:
        def _handler(signum: int, _frame: object) -> None:
            if on_exit:
                try:
                    on_exit()
                except Exception:
                    pass
            self.cleanup()
            raise SystemExit(0)

        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _handler)
                except Exception:
                    pass

    def start_all(self) -> None:
        self.start_telemetry_bridge()
        self.start_ts_bridge()

    def start_telemetry_bridge(self) -> None:
        exe_path = (
            self.project_root
            / "vendor"
            / "TruckNav-Sim"
            / "electron"
            / "bin"
            / "TruckNavTelemetry.exe"
        )
        if sys.platform != "win32":
            self.telemetry_status = "非 Windows (外部遥测)"
            return
        if not exe_path.is_file():
            self.telemetry_status = "缺少 TruckNavTelemetry.exe"
            return
        try:
            proc = subprocess.Popen(
                [str(exe_path)],
                cwd=str(exe_path.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            self._job.assign(proc)
            self.telemetry_proc = proc
            self.telemetry_status = "运行中"
        except Exception as exc:
            self.telemetry_status = f"启动失败: {exc}"

    def start_ts_bridge(self) -> None:
        bridge_script = self.project_root / "bridge" / "headless_bridge.ts"
        if not bridge_script.is_file():
            self.bridge_status = "缺少 headless_bridge.ts"
            return
        if not self.ts_runtime.command_prefix:
            self.bridge_status = "缺少 Node/Bun 运行时"
            return

        cmd = [*self.ts_runtime.command_prefix, str(bridge_script)]
        env = os.environ.copy()
        env["TELEMETRY_WS_URL"] = self.telemetry_ws_url
        env["BRIDGE_INTERVAL_MS"] = str(self.bridge_interval_ms)
        env["ROUTE_MODE"] = self.route_mode
        env["ETS2_DATA_DIR"] = str(self.project_root / "data" / "ets2")

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.project_root / "bridge"),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            self._job.assign(proc)
            self.bridge_proc = proc
            self.bridge_status = "运行中"
            self._stderr_thread = threading.Thread(
                target=self._drain_bridge_stderr,
                args=(proc,),
                name="bridge-stderr",
                daemon=True,
            )
            self._stderr_thread.start()
        except Exception as exc:
            self.bridge_status = f"启动失败: {exc}"
            self.last_bridge_error = str(exc)

    def _drain_bridge_stderr(self, proc: subprocess.Popen[str]) -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = line.strip()
                if text:
                    self.last_bridge_error = text
        except Exception:
            pass

    def is_telemetry_alive(self) -> bool:
        return self.telemetry_proc is not None and self.telemetry_proc.poll() is None

    def is_bridge_alive(self) -> bool:
        return self.bridge_proc is not None and self.bridge_proc.poll() is None

    def send_bridge_command(self, payload: dict[str, str]) -> bool:
        proc = self.bridge_proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            return True
        except Exception:
            return False

    def _terminate_proc(self, proc: subprocess.Popen[bytes] | subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=CREATE_NO_WINDOW,
                        timeout=3,
                        check=False,
                    )
                else:
                    proc.kill()
            except Exception:
                pass

    def cleanup(self) -> None:
        with self._lock:
            if self._cleaned_up:
                return
            self._cleaned_up = True

        # Ask TS bridge to exit cleanly first
        self.send_bridge_command({"cmd": "shutdown"})
        if self.bridge_proc and self.bridge_proc.stdin:
            try:
                self.bridge_proc.stdin.close()
            except Exception:
                pass

        self._terminate_proc(self.bridge_proc)
        self._terminate_proc(self.telemetry_proc)
        self._job.close()
