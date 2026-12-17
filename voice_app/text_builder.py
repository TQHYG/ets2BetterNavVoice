"""Amap-style (高德风) Chinese natural voice text builder for ETS2 navigation."""

from __future__ import annotations

from .models import UpcomingTurn, VerbosityLevel

TURN_ACTION_CN: dict[str, str] = {
    "left": "左转",
    "right": "右转",
    "slight-left": "靠左行驶",
    "slight-right": "靠右行驶",
    "sharp-left": "向左急转",
    "sharp-right": "向右急转",
    "exit-highway": "靠右驶出高速",
    "ferry": "前往渡轮码头",
    "roundabout": "进入环岛",
    "destination": "到达目的地",
    "straight": "直行",
}

TURN_SHORT_LABEL_CN: dict[str, str] = {
    "left": "左转",
    "right": "右转",
    "slight-left": "微左",
    "slight-right": "微右",
    "sharp-left": "急左",
    "sharp-right": "急右",
    "exit-highway": "下高速",
    "ferry": "渡轮",
    "roundabout": "环岛",
    "destination": "终点",
    "straight": "直行",
}


def format_distance_cn(meters: int) -> str:
    """Format meters into crisp Amap-style Chinese distance phrase."""
    m = max(0, int(meters))
    if m >= 10000:
        km = round(m / 1000)
        return f"{km} 公里"
    if m >= 950:
        km = round(m / 100) / 10.0
        if abs(km - round(km)) < 0.05:
            return f"{int(round(km))} 公里"
        return f"{km:.1f} 公里"
    if m >= 100:
        rounded = int(round(m / 50.0) * 50)
        rounded = max(100, min(950, rounded))
        return f"{rounded} 米"
    if m >= 20:
        rounded = int(round(m / 10.0) * 10)
        return f"{rounded} 米"
    return "前方"


def turn_display_label(turn: UpcomingTurn) -> str:
    """Short Chinese label for TUI turn list."""
    if turn.type == "roundabout":
        if turn.exit_count > 0:
            return f"环岛第 {turn.exit_count} 出口"
        return "进入环岛"
    return TURN_SHORT_LABEL_CN.get(turn.type, turn.type)


def describe_action(turn: UpcomingTurn, execute_now: bool = False) -> str:
    """Describe a single maneuver action in natural Chinese."""
    t = turn.type
    if t == "roundabout":
        if turn.exit_count > 0:
            if execute_now:
                return f"进入环岛，走第 {turn.exit_count} 出口"
            return f"进入环岛，从第 {turn.exit_count} 出口驶出"
        return "进入环岛"
    return TURN_ACTION_CN.get(t, "继续行驶")


def _after_action_connector(first: UpcomingTurn) -> str:
    t = first.type
    if t == "exit-highway":
        return "驶出高速后"
    if t == "roundabout":
        return "出环岛后"
    if t in ("left", "sharp-left"):
        return "左转后"
    if t in ("right", "sharp-right"):
        return "右转后"
    if t == "slight-left":
        return "靠左后"
    if t == "slight-right":
        return "靠右后"
    return "随后"


def _lane_advice(turn: UpcomingTurn, is_highway: bool, tier: int, verbosity: VerbosityLevel) -> str:
    if verbosity == "concise":
        return ""
    t = turn.type
    if t == "exit-highway":
        if tier == 3:
            return "，请提前变道至最右侧车道"
        if tier == 2:
            return "，请注意靠右变道"
        return ""
    if t in ("sharp-left", "sharp-right"):
        if tier >= 2:
            return "，弯道较急，请注意减速"
        return "，注意减速"
    if t == "left" and (is_highway or verbosity == "detailed") and tier == 3:
        return "，请提前靠左侧车道行驶"
    if t == "right" and (is_highway or verbosity == "detailed") and tier == 3:
        return "，请提前靠右侧车道行驶"
    if t == "roundabout" and tier == 3 and verbosity == "detailed":
        return "，请注意观察环岛内来车"
    return ""


def build_turn_prompt(
    turn: UpcomingTurn,
    tier: int,
    is_highway: bool,
    verbosity: VerbosityLevel,
    next_turn: UpcomingTurn | None = None,
    chained_gap_threshold: int = 250,
) -> tuple[str, list[str]]:
    """Build Amap-style Chinese turn prompt and optional voice-pack clip keys.

    tier:
      3 = far advance (~1000m highway / ~400m urban)
      2 = mid reminder (~400m highway / ~150m urban)
      1 = immediate execute (~120m highway / ~40m urban)
    """
    clip_keys: list[str] = []
    dist_str = format_distance_cn(turn.distance_meters)
    execute_now = tier == 1 and turn.distance_meters <= 50

    if turn.type == "destination":
        if tier == 1:
            return ("即将到达目的地，请注意靠边停车。", ["arriving_now"])
        if tier == 2:
            return (f"前方 {dist_str}到达目的地，请准备进场卸货。", ["dist_near", "destination"])
        return (f"前方 {dist_str}即将到达目的地。", ["dist_far", "destination"])

    action = describe_action(turn, execute_now=(tier == 1))
    lane_tip = _lane_advice(turn, is_highway, tier, verbosity)

    if execute_now:
        base = f"现在{action}"
        clip_keys.append("now")
    elif tier == 1:
        base = f"前方 {dist_str}{action}"
        clip_keys.append("soon")
    elif tier == 2:
        if turn.type in ("left", "right", "sharp-left", "sharp-right"):
            base = f"前方 {dist_str}准备{action}"
        else:
            base = f"前方 {dist_str}{action}"
        clip_keys.append("prepare")
    else:
        base = f"前方 {dist_str}{action}"
        clip_keys.append("ahead")

    clip_keys.append(turn.type.replace("-", "_"))
    if turn.type == "roundabout" and turn.exit_count > 0:
        clip_keys.append(f"exit_{turn.exit_count}")

    # Check chained maneuver (连续路口串联播报)
    chained_clause = ""
    if (
        next_turn is not None
        and turn.gap_to_next_meters is not None
        and turn.gap_to_next_meters < chained_gap_threshold
        and next_turn.type != "depart"
    ):
        gap_str = format_distance_cn(turn.gap_to_next_meters)
        connector = _after_action_connector(turn)
        next_action = describe_action(next_turn, execute_now=True)
        if turn.gap_to_next_meters <= 120:
            chained_clause = f"，{connector}{gap_str}立即{next_action}"
        else:
            chained_clause = f"，{connector}{gap_str}{next_action}"
        clip_keys.append("then")
        clip_keys.append(next_turn.type.replace("-", "_"))

    if chained_clause:
        # When chaining two turns, keep the sentence crisp without burying the second turn
        if tier == 3 and turn.type == "exit-highway" and verbosity != "concise":
            text = f"{base}{lane_tip}{chained_clause}。"
        else:
            text = f"{base}{chained_clause}。"
    else:
        text = f"{base}{lane_tip}。"

    return text, clip_keys


def build_depart_prompt(
    dest_city: str,
    dest_company: str,
    remaining_km: int,
    verbosity: VerbosityLevel,
) -> str:
    dest_label = dest_city or "目的地"
    if dest_company and verbosity == "detailed":
        dest_label = f"{dest_city} {dest_company}".strip()
    if remaining_km > 0:
        if verbosity == "concise":
            return f"开始导航，前往{dest_label}，全程约 {remaining_km} 公里。"
        return f"导航开始，本次前往{dest_label}，全程约 {remaining_km} 公里，祝您一路平安。"
    return f"导航开始，前往{dest_label}。"


def build_arrived_prompt(dest_city: str, verbosity: VerbosityLevel) -> str:
    if verbosity == "concise":
        return "已到达目的地，导航结束。"
    place = f"{dest_city}目的地" if dest_city else "目的地"
    return f"已到达{place}附近，本次导航结束，辛苦了。"


def build_reroute_prompt(verbosity: VerbosityLevel) -> str:
    if verbosity == "concise":
        return "已重新规划路线。"
    return "您已偏离路线，已为您重新规划。"


def build_long_straight_prompt(distance_meters: int) -> str:
    dist_str = format_distance_cn(distance_meters)
    return f"请沿当前道路继续直行 {dist_str}。"


def build_speed_limit_drop_prompt(new_limit: int) -> str:
    return f"前方限速 {new_limit}，请注意减速。"


def build_overspeed_prompt(speed_kmh: int, limit_kmh: int, verbosity: VerbosityLevel) -> str:
    if verbosity == "detailed":
        return f"您已超速，当前车速 {speed_kmh}，限速 {limit_kmh}，请注意控制车速。"
    return f"您已超速，当前限速 {limit_kmh}，请注意减速。"


def build_low_fuel_prompt(fuel_percent: int, fuel_range_km: int) -> str:
    if fuel_range_km > 0:
        return f"油量较低，当前剩余约 {fuel_percent}%，预计还可行驶 {fuel_range_km} 公里，请注意及时加油。"
    return f"油量较低，当前剩余约 {fuel_percent}%，请注意及时加油。"


def build_fatigue_prompt(rest_minutes: int) -> str:
    if rest_minutes <= 30:
        return f"疲劳预警，距离必须休息仅剩 {rest_minutes} 分钟，请尽快寻找服务区休息。"
    return f"驾驶时间较长，距离下次休息还有约 {rest_minutes} 分钟，请注意提前规划服务区。"
