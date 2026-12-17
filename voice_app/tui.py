"""Single-window interactive Rich TUI dashboard with non-blocking keyboard controls."""

from __future__ import annotations

import sys
from typing import Callable

from rich.console import Console
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .config import AppConfig
from .models import NavSnapshot, SpokenRecord
from .text_builder import format_distance_cn, turn_display_label

VERBOSITY_LABELS = {
    "concise": "简洁",
    "standard": "标准",
    "detailed": "详细 (高德啰嗦)",
}


def read_key_nonblocking() -> str | None:
    """Read a single keypress without blocking the render loop."""
    if sys.platform == "win32":
        import msvcrt

        if not msvcrt.kbhit():
            return None
        ch = msvcrt.getwch()
        # Handle special arrow/function key prefixes (0x00 or 0xe0)
        if ch in ("\x00", "\xe0"):
            if msvcrt.kbhit():
                msvcrt.getwch()
            return None
        return ch
    else:
        import select

        if not sys.stdin.isatty():
            return None
        rlist, _, _ = select.select([sys.stdin], [], [], 0)
        if rlist:
            return sys.stdin.read(1)
        return None


def _format_eta(minutes: int) -> str:
    if minutes <= 0:
        return "--"
    h = minutes // 60
    m = minutes % 60
    if h > 0:
        return f"{h}小时{m:02d}分"
    return f"{m}分钟"


def _format_rest(minutes: int) -> str:
    if minutes <= 0:
        return "--:--"
    h = minutes // 60
    m = minutes % 60
    return f"{h:02d}:{m:02d}"


def build_dashboard(
    snap: NavSnapshot,
    config: AppConfig,
    telemetry_alive: bool,
    telemetry_status: str,
    bridge_alive: bool,
    bridge_status: str,
    ts_runtime_label: str,
    tts_display: str,
    recent_spoken: list[SpokenRecord],
    status_toast: str = "",
) -> Layout:
    """Build the complete single-window Rich Layout."""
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

    # --- 1) Top System Health Bar ---
    game_badge = (
        "[bold green]● 欧卡2 已连接[/]"
        if snap.game_connected
        else ("[yellow]● 遥测已连/等待进游戏[/]" if snap.ws_connected else "[red]○ 等待欧卡2[/]")
    )
    telem_badge = (
        "[green]运行中[/]" if telemetry_alive else f"[yellow]{telemetry_status}[/]"
    )
    bridge_badge = (
        "[green]运行中[/]" if bridge_alive else f"[red]{bridge_status}[/]"
    )
    verb_label = VERBOSITY_LABELS.get(str(config.data.get("verbosity")), "详细")
    vol_pct = int(round(float(config.data.get("volume", 0.9)) * 100))
    rate_val = float(config.data.get("rate", 1.0))
    mute_badge = "[bold red]已静音[/]" if config.data.get("muted") else "[green]正常[/]"

    header_table = Table.grid(expand=True, padding=(0, 2))
    header_table.add_column(ratio=1)
    header_table.add_column(ratio=1)
    header_table.add_column(ratio=1)
    header_table.add_row(
        f"游戏状态: {game_badge}",
        f"遥测桥: {telem_badge}",
        f"算路桥: {bridge_badge}",
    )
    header_table.add_row(
        f"TS运行时: [cyan]{ts_runtime_label}[/]",
        f"TTS引擎: [bold magenta]{tts_display}[/]",
        f"啰嗦度: [cyan]{verb_label}[/] | 音量:{vol_pct}% 语速:{rate_val:.1f}x | {mute_badge}",
    )
    layout["header"].update(
        Panel(header_table, title="[bold cyan]ets2BetterNavVoice · 高德风实时语音导航[/]", border_style="cyan")
    )

    # --- 2) Left: Navigation Preview + Upcoming 3~5 Turns + Recent Spoken Log ---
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

    job_text = Text.from_markup(f"{route_line}\n{eta_line}")
    nav_layout["job_info"].update(Panel(job_text, title="当前货运与路线", border_style="blue"))

    # Upcoming 3~5 turns table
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
            if t.gap_to_next_meters is not None and t.gap_to_next_meters < 250:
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

    # Recent 3~5 spoken voice logs
    log_tbl = Table.grid(expand=True)
    log_tbl.add_column(width=10, style="dim")
    log_tbl.add_column(ratio=1)
    if recent_spoken:
        for rec in recent_spoken[:5]:
            log_tbl.add_row(f"[{rec.timestamp}]", rec.text)
    else:
        log_tbl.add_row("", "[dim]尚未播报语音（按 T 可立即测试播报）[/]")
    nav_layout["voice_log"].update(Panel(log_tbl, title="最近语音播报记录", border_style="magenta"))

    layout["nav_panel"].update(nav_layout)

    # --- 3) Right: Vehicle Gauges ---
    tol = int(config.data.get("alerts", {}).get("overspeed_tolerance_kmh", 5))
    is_overspeed = snap.speed_limit_kmh > 0 and snap.speed_kmh > snap.speed_limit_kmh + tol
    speed_style = "bold white on red" if is_overspeed else "bold green"
    overspeed_tag = "  [bold red]⚠ 超速![/]" if is_overspeed else ""

    fuel_pct = snap.fuel_percent
    fuel_style = "bold red" if (snap.fuel_capacity_liters > 0 and fuel_pct <= 15) else "bold cyan"

    rest_style = (
        "bold red"
        if (0 < snap.rest_stop_minutes <= 30)
        else ("bold yellow" if (0 < snap.rest_stop_minutes <= 90) else "bold green")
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

    # --- 4) Bottom Hotkey Bar ---
    hotkeys = (
        "[bold cyan][E][/]切换TTS  "
        "[bold cyan][V][/]啰嗦等级  "
        "[bold cyan][+]/[-][/]音量  "
        "[bold cyan][]]/[[/]语速  "
        "[bold cyan][M][/]静音  "
        "[bold cyan][T][/]测试播报  "
        "[bold cyan][R][/]重算路线  "
        "[bold red][Q][/]退出"
    )
    footer_text = f"{hotkeys}\n[yellow]{status_toast}[/]" if status_toast else hotkeys
    layout["footer"].update(Panel(Text.from_markup(footer_text), border_style="dim"))

    return layout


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
