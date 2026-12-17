"""Single-window interactive Rich TUI dashboard & tabbed Settings panel."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .config import AppConfig
from .models import NavSnapshot, SpokenRecord
from .text_builder import format_distance_cn, turn_display_label
from .tts.edge_tts_engine import EDGE_CN_VOICES
from .tts.manager import TTSManager
from .tts.model_manager import PRESET_MIRRORS, SherpaModelSpec
from .tts.sapi_tts import SAPI_VOICE_HINTS

VERBOSITY_LABELS = {
    "concise": "简洁",
    "standard": "标准",
    "detailed": "详细 (高德啰嗦)",
}

ROUTE_MODE_LABELS = {
    "best": "推荐 (高速优先)",
    "shortest": "最短距离",
    "scenic": "风景路线",
}


@dataclass
class SettingsUIState:
    open: bool = False
    active_tab: int = 1  # 0 = 通用设置, 1 = 语音管理
    general_cursor: int = 0
    voice_cursor: int = 0


def _win_wait_char(msvcrt_mod: object, timeout_sec: float = 0.015) -> str | None:
    """Poll msvcrt.kbhit() briefly for multi-byte VT escape sequences on Windows Terminal."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if msvcrt_mod.kbhit():  # type: ignore[attr-defined]
            return msvcrt_mod.getwch()  # type: ignore[attr-defined]
        time.sleep(0.001)
    return None


def read_key_nonblocking() -> str | None:
    """Read a single keypress without blocking; normalizes arrows/Enter/Esc/Tab."""
    if sys.platform == "win32":
        import msvcrt

        if not msvcrt.kbhit():
            return None
        ch = msvcrt.getwch()
        # Standard Windows extended key prefix (\x00 or \xe0): always read scan code directly
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            return {
                "H": "UP",
                "P": "DOWN",
                "K": "LEFT",
                "M": "RIGHT",
                "S": "DEL",
            }.get(code)
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == "\x1b":
            # Windows Terminal / ConPTY may emit VT100 escape sequences (e.g. \x1b[A, \x1bOA)
            nxt = _win_wait_char(msvcrt, 0.015)
            if nxt is None:
                return "ESC"
            if nxt in ("[", "O"):
                seq = ""
                for _ in range(6):
                    c = _win_wait_char(msvcrt, 0.01)
                    if c is None:
                        break
                    seq += c
                    if c.isalpha() or c == "~":
                        break
                if seq.endswith("A"):
                    return "UP"
                if seq.endswith("B"):
                    return "DOWN"
                if seq.endswith("C"):
                    return "RIGHT"
                if seq.endswith("D"):
                    return "LEFT"
                if seq in ("3~",):
                    return "DEL"
                return None
            return "ESC"
        if ch == "\t":
            return "TAB"
        return ch
    else:
        import select

        if not sys.stdin.isatty():
            return None
        rlist, _, _ = select.select([sys.stdin], [], [], 0)
        if not rlist:
            return None
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            # Check for ANSI escape sequences (arrow keys)
            r2, _, _ = select.select([sys.stdin], [], [], 0.01)
            if r2:
                seq = sys.stdin.read(2)
                return {
                    "[A": "UP",
                    "[B": "DOWN",
                    "[D": "LEFT",
                    "[C": "RIGHT",
                }.get(seq, "ESC")
            return "ESC"
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == "\t":
            return "TAB"
        return ch


def _format_eta(minutes: int) -> str:
    if minutes <= 0:
        return "--"
    h = minutes // 60
    m = minutes % 60
    return f"{h}小时{m:02d}分" if h > 0 else f"{m}分钟"


def _format_rest(minutes: int) -> str:
    if minutes <= 0:
        return "--:--"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _build_header(
    snap: NavSnapshot,
    config: AppConfig,
    telemetry_alive: bool,
    telemetry_status: str,
    bridge_alive: bool,
    bridge_status: str,
    ts_runtime_label: str,
    tts_summary: str,
) -> Panel:
    game_badge = (
        "[bold green]● 欧卡2 已连接[/]"
        if snap.game_connected
        else ("[yellow]● 遥测已连/等待进游戏[/]" if snap.ws_connected else "[red]○ 等待欧卡2[/]")
    )
    telem_badge = "[green]运行中[/]" if telemetry_alive else f"[yellow]{telemetry_status}[/]"
    bridge_badge = "[green]运行中[/]" if bridge_alive else f"[red]{bridge_status}[/]"
    verb_label = VERBOSITY_LABELS.get(str(config.data.get("verbosity")), "详细")
    vol_pct = int(round(float(config.data.get("volume", 0.9)) * 100))
    rate_val = float(config.data.get("rate", 1.0))
    mute_badge = "[bold red]已静音[/]" if config.data.get("muted") else "[green]正常[/]"

    header_table = Table.grid(expand=True, padding=(0, 2))
    header_table.add_column(ratio=1)
    header_table.add_column(ratio=2)
    header_table.add_column(ratio=1)
    header_table.add_row(
        f"游戏状态: {game_badge}",
        f"遥测桥: {telem_badge}  |  算路桥: {bridge_badge}",
        f"TS运行时: [cyan]{ts_runtime_label}[/]",
    )
    header_table.add_row(
        f"啰嗦度: [cyan]{verb_label}[/]",
        f"当前语音: [bold magenta]{tts_summary}[/]",
        f"音量:{vol_pct}% 语速:{rate_val:.1f}x | {mute_badge}",
    )
    return Panel(
        header_table,
        title="[bold cyan]ets2BetterNavVoice · 高德风实时语音导航[/]",
        border_style="cyan",
    )


def build_dashboard(
    snap: NavSnapshot,
    config: AppConfig,
    telemetry_alive: bool,
    telemetry_status: str,
    bridge_alive: bool,
    bridge_status: str,
    ts_runtime_label: str,
    tts_summary: str,
    recent_spoken: list[SpokenRecord],
    status_toast: str = "",
) -> Layout:
    """Build the main single-window Rich navigation dashboard."""
    layout = Layout(name="root")
    layout.split_column(
        Layout(name="header", size=5),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=4),
    )
    layout["body"].split_row(
        Layout(name="nav_panel", ratio=3),
        Layout(name="gauges_panel", ratio=2),
    )

    layout["header"].update(
        _build_header(
            snap,
            config,
            telemetry_alive,
            telemetry_status,
            bridge_alive,
            bridge_status,
            ts_runtime_label,
            tts_summary,
        )
    )

    nav_layout = Layout(name="nav_inner")
    nav_layout.split_column(
        Layout(name="job_info", size=5),
        Layout(name="turns_table", ratio=3),
        Layout(name="voice_log", ratio=2),
    )

    if snap.has_active_job:
        src = f"{snap.source_city} ({snap.source_company})" if snap.source_company else (snap.source_city or "起点")
        dst = f"{snap.destination_city} ({snap.destination_company})" if snap.destination_company else (snap.destination_city or "终点")
        route_line = f"[bold white]{src}[/]  [cyan]→[/]  [bold green]{dst}[/]"
        eta_line = (
            f"剩余里程: [bold yellow]{snap.route_remaining_km} km[/]   "
            f"预计耗时(游戏): [bold cyan]{_format_eta(snap.eta_minutes)}[/]   "
            f"比例尺: [dim]1:{int(snap.scale)}[/]"
        )
    else:
        route_line = "[dim]当前无货运任务（接单后自动规划路线）[/]"
        eta_line = "[dim]等待接单中...[/]"

    nav_layout["job_info"].update(
        Panel(Text.from_markup(f"{route_line}\n{eta_line}"), title="当前货运与路线", border_style="blue")
    )

    turns_tbl = Table(expand=True, show_header=True, header_style="bold cyan", box=None)
    turns_tbl.add_column("#", width=3, justify="right")
    turns_tbl.add_column("倒计时", width=11, justify="right")
    turns_tbl.add_column("转向动作", ratio=2)
    turns_tbl.add_column("连续路口提示", ratio=2)

    if snap.upcoming_turns:
        for idx, t in enumerate(snap.upcoming_turns[:5], start=1):
            dist_str = format_distance_cn(t.distance_meters)
            action_str = turn_display_label(t)
            style = "bold yellow" if idx == 1 else "white"
            chain_note = ""
            gap_threshold = int(config.data.get("alerts", {}).get("chained_turn_gap_meters", 250))
            if t.gap_to_next_meters is not None and t.gap_to_next_meters < gap_threshold:
                chain_note = f"[bold magenta]紧接下一路口 ({t.gap_to_next_meters}m)[/]"
            elif t.gap_to_next_meters is not None:
                chain_note = f"[dim]距下路口 {format_distance_cn(t.gap_to_next_meters)}[/]"
            turns_tbl.add_row(
                f"[{style}]{idx}[/]",
                f"[{style}]{dist_str}[/]",
                f"[{style}]{action_str}[/]",
                chain_note,
            )
    else:
        turns_tbl.add_row("-", "--", "[dim]暂无前方路口指引[/]", "")

    nav_layout["turns_table"].update(Panel(turns_tbl, title="未来路口预告 (3~5个)", border_style="green"))

    log_tbl = Table.grid(expand=True)
    log_tbl.add_column(width=10, style="dim")
    log_tbl.add_column(ratio=1)
    if recent_spoken:
        for rec in recent_spoken[:5]:
            log_tbl.add_row(f"[{rec.timestamp}]", rec.text)
    else:
        log_tbl.add_row("", "[dim]尚未播报语音（按 T 可立即测试播报，按 S 打开设置）[/]")
    nav_layout["voice_log"].update(Panel(log_tbl, title="最近语音播报记录", border_style="magenta"))

    layout["nav_panel"].update(nav_layout)

    tol = int(config.data.get("alerts", {}).get("overspeed_tolerance_kmh", 5))
    is_overspeed = snap.speed_limit_kmh > 0 and snap.speed_kmh > snap.speed_limit_kmh + tol
    speed_style = "bold white on red" if is_overspeed else "bold green"
    overspeed_tag = "  [bold red]⚠ 超速![/]" if is_overspeed else ""

    fuel_pct = snap.fuel_percent
    low_fuel = int(config.data.get("alerts", {}).get("low_fuel_percent", 15))
    fuel_style = "bold red" if (snap.fuel_capacity_liters > 0 and fuel_pct <= low_fuel) else "bold cyan"

    fatigue_warn = int(config.data.get("alerts", {}).get("fatigue_warning_minutes", 90))
    rest_style = (
        "bold red"
        if (0 < snap.rest_stop_minutes <= 30)
        else ("bold yellow" if (0 < snap.rest_stop_minutes <= fatigue_warn) else "bold green")
    )

    gauges = Table.grid(expand=True, padding=(1, 1))
    gauges.add_column(ratio=1)
    gauges.add_row(
        f"[dim]实时车速 / 限速[/]\n"
        f"[{speed_style}] {snap.speed_kmh:3d} km/h [/]  /  [bold yellow]{snap.speed_limit_kmh or '--'} km/h[/]{overspeed_tag}"
    )
    gauges.add_row(
        f"[dim]油箱余量[/]\n"
        f"[{fuel_style}]{snap.fuel_liters} L[/] / {snap.fuel_capacity_liters} L  "
        f"([{fuel_style}]{fuel_pct}%[/])  预计续航: [bold]{snap.fuel_range_km} km[/]"
    )
    gauges.add_row(
        f"[dim]疲劳倒计时 (距下次休息)[/]\n"
        f"[{rest_style}]{_format_rest(snap.rest_stop_minutes)}[/]  "
        f"[dim]({snap.rest_stop_minutes} 分钟)[/]"
    )
    if snap.paused:
        gauges.add_row("[bold yellow]⏸ 游戏已暂停[/]")

    layout["gauges_panel"].update(Panel(gauges, title="车辆仪表", border_style="yellow"))

    hotkeys = (
        "[bold yellow][S][/]设置  "
        "[bold cyan][E][/]切换TTS  "
        "[bold cyan][V][/]啰嗦等级  "
        "[bold cyan][+]/[-][/]音量  "
        "[bold cyan]\\[[/]/[bold cyan]][/]语速  "
        "[bold cyan][M][/]静音  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][R][/]重算  "
        "[bold red][Q][/]退出"
    )
    footer_text = f"{hotkeys}\n[yellow]{status_toast}[/]" if status_toast else hotkeys
    layout["footer"].update(Panel(Text.from_markup(footer_text), border_style="dim"))

    return layout


def get_general_setting_rows(config: AppConfig, tts: TTSManager) -> list[tuple[str, str, str]]:
    """Return list of (key_id, label, display_value) for the General settings tab."""
    cfg = config.data
    alerts = cfg.get("alerts", {})
    cache_cnt, cache_mb = tts.cache.stats()
    cache_on = bool(cfg.get("tts_cache", {}).get("enabled", True))
    return [
        ("verbosity", "播报啰嗦等级", VERBOSITY_LABELS.get(str(cfg.get("verbosity")), "详细")),
        ("volume", "播报音量", f"{int(round(float(cfg.get('volume', 0.9)) * 100))}%"),
        ("rate", "播报语速", f"{float(cfg.get('rate', 1.0)):.1f}x"),
        ("muted", "静音状态", "已静音" if cfg.get("muted") else "正常播报"),
        ("route_mode", "路线规划偏好", ROUTE_MODE_LABELS.get(str(cfg.get("route_mode", "best")), "推荐")),
        ("cache_enabled", "本地音频缓存 (.wav)", f"{'开启' if cache_on else '关闭'} (当前 {cache_cnt} 条 / {cache_mb:.1f} MB)"),
        ("cache_clear", "清空本地音频缓存", "按 Enter 立即清理 .tts_cache/"),
        ("overspeed_tol", "超速提醒容差", f"+{int(alerts.get('overspeed_tolerance_kmh', 5))} km/h"),
        ("chained_gap", "连续路口串联阈值", f"{int(alerts.get('chained_turn_gap_meters', 250))} 米"),
        ("long_straight", "长直道提示阈值", f"{int(alerts.get('long_straight_min_meters', 2000))} 米"),
        ("low_fuel", "低油量预警百分比", f"{int(alerts.get('low_fuel_percent', 15))}%"),
        ("fatigue", "疲劳提前提醒门槛", f"{int(alerts.get('fatigue_warning_minutes', 90))} 分钟"),
    ]


def _render_progress_bar(percent: float, width: int = 24) -> str:
    filled = int(round((max(0.0, min(100.0, percent)) / 100.0) * width))
    return f"[green]{'█' * filled}[/][dim]{'░' * (width - filled)}[/] {percent:5.1f}%"


def build_settings_view(
    snap: NavSnapshot,
    config: AppConfig,
    tts: TTSManager,
    ui_state: SettingsUIState,
    telemetry_alive: bool,
    telemetry_status: str,
    bridge_alive: bool,
    bridge_status: str,
    ts_runtime_label: str,
    status_toast: str = "",
) -> Layout:
    """Build the interactive tabbed Settings screen (通用设置 / 语音管理)."""
    layout = Layout(name="settings_root")
    layout.split_column(
        Layout(name="header", size=5),
        Layout(name="tabs", size=3),
        Layout(name="content", ratio=1),
        Layout(name="footer", size=4),
    )

    layout["header"].update(
        _build_header(
            snap,
            config,
            telemetry_alive,
            telemetry_status,
            bridge_alive,
            bridge_status,
            ts_runtime_label,
            tts.active_voice_summary(),
        )
    )

    # Tab header
    tab0 = "[bold black on cyan]  1 · 通用设置  [/]" if ui_state.active_tab == 0 else "[dim]  1 · 通用设置  [/]"
    tab1 = "[bold black on magenta]  2 · 语音管理  [/]" if ui_state.active_tab == 1 else "[dim]  2 · 语音管理  [/]"
    layout["tabs"].update(
        Panel(
            Text.from_markup(f"{tab0}    {tab1}      [dim](按 Tab 或 1/2 切换选项卡，Esc / S 返回主界面)[/]"),
            border_style="bright_blue",
        )
    )

    if ui_state.active_tab == 0:
        rows = get_general_setting_rows(config, tts)
        tbl = Table(expand=True, show_header=True, header_style="bold cyan", box=None)
        tbl.add_column("", width=3)
        tbl.add_column("设置项", ratio=2)
        tbl.add_column("当前值 (修改自动保存到 config.json)", ratio=3)
        for idx, (_key, label, val) in enumerate(rows):
            selected = idx == ui_state.general_cursor
            pointer = "[bold yellow]▸[/]" if selected else " "
            l_style = "bold yellow" if selected else "white"
            v_style = "bold green" if selected else "cyan"
            tbl.add_row(pointer, f"[{l_style}]{label}[/]", f"[{v_style}]{val}[/]")

        layout["content"].update(Panel(tbl, title="通用设置", border_style="cyan"))
        hotkeys = (
            "[bold cyan][↑/↓][/]选择项  "
            "[bold cyan][Enter/←/→][/]调整或切换  "
            "[bold cyan][Tab/2][/]语音管理  "
            "[bold cyan][T][/]即时试听  "
            "[bold yellow][Esc/S][/]返回主界面"
        )
    else:
        content_panel, hotkeys = _build_voice_management_tab(config, tts, ui_state)
        layout["content"].update(content_panel)

    footer_text = f"{hotkeys}\n[yellow]{status_toast}[/]" if status_toast else hotkeys
    layout["footer"].update(Panel(Text.from_markup(footer_text), border_style="dim"))
    return layout


def _build_voice_management_tab(
    config: AppConfig,
    tts: TTSManager,
    ui_state: SettingsUIState,
) -> tuple[Panel, str]:
    eng = tts.active_engine_name
    cache_cnt, cache_mb = tts.cache.stats()
    cache_on = bool(config.data.get("tts_cache", {}).get("enabled", True))
    cache_text = f"{'开启' if cache_on else '关闭'} ({cache_cnt}条/{cache_mb:.1f}MB)"

    if eng == "sherpa":
        return _build_sherpa_voice_panel(config, tts, ui_state, cache_text)
    if eng == "edge":
        return _build_edge_voice_panel(config, tts, ui_state, cache_text)
    if eng == "sapi":
        return _build_sapi_voice_panel(config, tts, ui_state, cache_text)
    if eng == "http":
        return _build_http_voice_panel(config, tts, cache_text)
    return _build_voice_pack_panel(config, tts, cache_text)


def _build_sherpa_voice_panel(
    config: AppConfig,
    tts: TTSManager,
    ui_state: SettingsUIState,
    cache_text: str,
) -> tuple[Panel, str]:
    sherpa_cfg = config.data.get("sherpa_tts", {})
    active_model_id = str(sherpa_cfg.get("model_id", "vits-melo-tts-zh_en"))
    sid = int(sherpa_cfg.get("sid", 0))
    threads = int(sherpa_cfg.get("num_threads", 2))
    mirror = str(sherpa_cfg.get("github_mirror_prefix", ""))
    mirror_label = next((lbl for lbl, url in PRESET_MIRRORS if url == mirror), mirror or "官方直连")

    models: list[SherpaModelSpec] = tts.model_manager.list_models()
    if models:
        ui_state.voice_cursor = max(0, min(len(models) - 1, ui_state.voice_cursor))

    pkg_badge = (
        "[green]sherpa-onnx 已就绪 (纯CPU/零显存)[/]"
        if tts.sherpa_engine.is_package_available()
        else "[bold red]未安装 sherpa-onnx (请运行 setup_update.bat)[/]"
    )

    outer = Table.grid(expand=True, padding=(0, 1))
    outer.add_column(ratio=1)
    outer.add_row(
        f"当前引擎: [bold magenta]{tts.active_engine_display}[/] ([cyan]E[/]切换)  |  "
        f"后端状态: {pkg_badge}  |  音频缓存: [cyan]{cache_text}[/]"
    )
    outer.add_row(
        f"当前模型: [bold yellow]{tts.sherpa_engine.active_model_label()}[/]  |  "
        f"说话人 ID (sid): [bold cyan]{sid}[/] ([dim]←/→ ±1, </> ±10[/])  |  "
        f"CPU线程: [bold cyan]{threads}[/] ([dim]N切换[/])  |  "
        f"下载源: [cyan]{mirror_label}[/] ([dim]G切换[/])"
    )
    outer.add_row("")

    tbl = Table(expand=True, show_header=True, header_style="bold magenta", box=None)
    tbl.add_column("", width=2)
    tbl.add_column("离线语音包 (models/tts/)", ratio=3)
    tbl.add_column("架构", width=7)
    tbl.add_column("体积", width=10)
    tbl.add_column("状态", width=12)
    tbl.add_column("说明", ratio=3)

    for idx, m in enumerate(models):
        selected = idx == ui_state.voice_cursor
        ptr = "[bold yellow]▸[/]" if selected else " "
        if m.installed and m.id == active_model_id:
            status = "[bold green]★ 当前使用[/]"
        elif m.installed:
            status = "[cyan]已安装[/]"
        else:
            status = "[dim]未下载[/]"

        name_style = "bold yellow" if selected else "white"
        tbl.add_row(
            ptr,
            f"[{name_style}]{m.name}[/]\n[dim]{m.id}[/]",
            m.arch.upper(),
            m.size_hint,
            status,
            m.description,
        )

    outer.add_row(tbl)

    # Download progress / error status line
    dl = tts.model_manager.download_state
    if dl.active:
        outer.add_row("")
        if dl.stage == "downloading" and dl.total_bytes > 0:
            mb_done = dl.downloaded_bytes / (1024 * 1024)
            mb_tot = dl.total_bytes / (1024 * 1024)
            outer.add_row(
                f"[bold cyan]下载进度 ({dl.model_id}):[/] {_render_progress_bar(dl.percent)}  ({mb_done:.1f} / {mb_tot:.1f} MB)"
            )
        else:
            outer.add_row(f"[bold cyan]{dl.message}[/]")
    elif dl.stage == "error" and dl.error:
        outer.add_row("")
        outer.add_row(f"[bold red]下载出错: {dl.error}[/]")
    elif dl.stage == "done" and dl.message:
        outer.add_row("")
        outer.add_row(f"[bold green]{dl.message}[/]")

    if tts.sherpa_engine.last_error:
        outer.add_row(f"[yellow]提示: {tts.sherpa_engine.last_error}[/]")

    hotkeys = (
        "[bold cyan][↑/↓][/]选模型  "
        "[bold cyan][Enter/U][/]启用/下载  "
        "[bold cyan][D][/]下载  "
        "[bold red][X][/]删除  "
        "[bold cyan][←/→][/]说话人ID  "
        "[bold cyan][N][/]线程  "
        "[bold cyan][G][/]镜像  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][E][/]切引擎  "
        "[bold yellow][Esc/S][/]返回"
    )
    return Panel(outer, title="语音管理 · Sherpa-ONNX 离线语音包", border_style="magenta"), hotkeys


def _build_edge_voice_panel(
    config: AppConfig,
    tts: TTSManager,
    ui_state: SettingsUIState,
    cache_text: str,
) -> tuple[Panel, str]:
    active_voice = str(config.data.get("edge_tts", {}).get("voice", EDGE_CN_VOICES[0][0]))
    ui_state.voice_cursor = max(0, min(len(EDGE_CN_VOICES) - 1, ui_state.voice_cursor))
    fb_label = "Sherpa-ONNX (本地离线) → SAPI5" if tts.sherpa_engine.is_ready() else "Windows SAPI5"

    outer = Table.grid(expand=True, padding=(0, 1))
    outer.add_column(ratio=1)
    outer.add_row(
        f"当前引擎: [bold magenta]{tts.active_engine_display}[/] ([cyan]E[/]切换)  |  "
        f"断网/超时自动回退: [green]{fb_label}[/]  |  缓存: [cyan]{cache_text}[/]"
    )
    outer.add_row("")

    tbl = Table(expand=True, show_header=True, header_style="bold magenta", box=None)
    tbl.add_column("", width=2)
    tbl.add_column("微软神经语音音色", ratio=2)
    tbl.add_column("说明", ratio=2)
    tbl.add_column("状态", width=12)
    for idx, (vid, desc) in enumerate(EDGE_CN_VOICES):
        sel = idx == ui_state.voice_cursor
        ptr = "[bold yellow]▸[/]" if sel else " "
        st = "[bold green]★ 当前使用[/]" if vid == active_voice else "[dim]可选[/]"
        tbl.add_row(ptr, f"[{'bold yellow' if sel else 'white'}]{vid}[/]", desc, st)
    outer.add_row(tbl)

    hotkeys = (
        "[bold cyan][↑/↓][/]选音色  "
        "[bold cyan][Enter][/]设为当前  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][C][/]清缓存  "
        "[bold cyan][E][/]切引擎  "
        "[bold yellow][Esc/S][/]返回"
    )
    return Panel(outer, title="语音管理 · Edge-TTS 设置", border_style="magenta"), hotkeys


def _build_sapi_voice_panel(
    config: AppConfig,
    tts: TTSManager,
    ui_state: SettingsUIState,
    cache_text: str,
) -> tuple[Panel, str]:
    active_hint = str(config.data.get("sapi_tts", {}).get("voice_hint", SAPI_VOICE_HINTS[0]))
    ui_state.voice_cursor = max(0, min(len(SAPI_VOICE_HINTS) - 1, ui_state.voice_cursor))

    outer = Table.grid(expand=True, padding=(0, 1))
    outer.add_column(ratio=1)
    outer.add_row(
        f"当前引擎: [bold magenta]{tts.active_engine_display}[/] ([cyan]E[/]切换)  |  "
        f"离线零延迟保底引擎  |  缓存: [cyan]{cache_text}[/]"
    )
    outer.add_row("")

    tbl = Table(expand=True, show_header=True, header_style="bold magenta", box=None)
    tbl.add_column("", width=2)
    tbl.add_column("系统语音匹配关键字", ratio=2)
    tbl.add_column("状态", width=12)
    for idx, hint in enumerate(SAPI_VOICE_HINTS):
        sel = idx == ui_state.voice_cursor
        ptr = "[bold yellow]▸[/]" if sel else " "
        st = "[bold green]★ 当前使用[/]" if hint == active_hint else "[dim]可选[/]"
        tbl.add_row(ptr, f"[{'bold yellow' if sel else 'white'}]{hint}[/]", st)
    outer.add_row(tbl)

    hotkeys = (
        "[bold cyan][↑/↓][/]选语音  "
        "[bold cyan][Enter][/]应用  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][E][/]切引擎  "
        "[bold yellow][Esc/S][/]返回"
    )
    return Panel(outer, title="语音管理 · Windows SAPI5 设置", border_style="magenta"), hotkeys


def _build_http_voice_panel(
    config: AppConfig,
    tts: TTSManager,
    cache_text: str,
) -> tuple[Panel, str]:
    http_cfg = config.data.get("http_tts", {})
    outer = Table.grid(expand=True, padding=(0, 1))
    outer.add_column(ratio=1)
    outer.add_row(
        f"当前引擎: [bold magenta]{tts.active_engine_display}[/] ([cyan]E[/]切换)  |  缓存: [cyan]{cache_text}[/]"
    )
    outer.add_row("")
    outer.add_row(f"接口地址 (url):       [cyan]{http_cfg.get('url', '')}[/]")
    outer.add_row(f"模型名称 (model):     [cyan]{http_cfg.get('model', '')}[/]")
    outer.add_row(f"音色名称 (voice):     [cyan]{http_cfg.get('voice', '')}[/]")
    outer.add_row(f"返回格式 (format):    [bold yellow]{http_cfg.get('response_format', 'wav')}[/]  [dim](按 Enter 切换 wav/mp3)[/]")
    outer.add_row(f"超时时间 (timeout):   [cyan]{http_cfg.get('timeout_sec', 10.0)} 秒[/]")
    outer.add_row("")
    outer.add_row("[dim]提示: 如需修改 URL / API Key / 模型名，可直接编辑项目根目录下的 config.json。请求失败时将自动回退到本地 Sherpa-ONNX 或 SAPI5。[/]")

    hotkeys = (
        "[bold cyan][Enter][/]切换 wav/mp3  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][C][/]清缓存  "
        "[bold cyan][E][/]切引擎  "
        "[bold yellow][Esc/S][/]返回"
    )
    return Panel(outer, title="语音管理 · 外部 HTTP / OpenAI 兼容接口", border_style="magenta"), hotkeys


def _build_voice_pack_panel(
    config: AppConfig,
    tts: TTSManager,
    cache_text: str,
) -> tuple[Panel, str]:
    pack_cfg = config.data.get("voice_pack", {})
    outer = Table.grid(expand=True, padding=(0, 1))
    outer.add_column(ratio=1)
    outer.add_row(
        f"当前引擎: [bold magenta]{tts.active_engine_display}[/] ([cyan]E[/]切换)  |  缓存: [cyan]{cache_text}[/]"
    )
    outer.add_row("")
    outer.add_row(f"语音包目录:           [cyan]{tts.voice_pack_engine.pack_dir}[/]")
    outer.add_row(f"已加载词条映射数:     [cyan]{len(tts.voice_pack_engine._manifest)}[/]")
    outer.add_row(
        f"缺失词条回退引擎:     [bold yellow]{pack_cfg.get('fallback_engine', 'sherpa')}[/]  [dim](按 Enter 切换 sherpa/sapi/edge)[/]"
    )
    outer.add_row("")
    outer.add_row("[dim]将 .wav / .ogg 语音切片及可选 manifest.json 放入上述目录，按 L 可热重载词条清单。[/]")

    hotkeys = (
        "[bold cyan][Enter][/]切换回退引擎  "
        "[bold cyan][L][/]重载清单  "
        "[bold cyan][T][/]试听  "
        "[bold cyan][E][/]切引擎  "
        "[bold yellow][Esc/S][/]返回"
    )
    return Panel(outer, title="语音管理 · 自定义本地切片语音包", border_style="magenta"), hotkeys


class TerminalRawMode:
    """Context manager enabling non-blocking single-key input on POSIX (no-op on Windows)."""

    def __init__(self) -> None:
        self._old_settings = None

    def __enter__(self) -> "TerminalRawMode":
        if sys.platform != "win32" and sys.stdin.isatty():
            import termios
            import tty

            self._old_settings = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
        return self

    def __exit__(self, *args: object) -> None:
        if self._old_settings is not None and sys.platform != "win32":
            import termios

            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._old_settings)
            self._old_settings = None
