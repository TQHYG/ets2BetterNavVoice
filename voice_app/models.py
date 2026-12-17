"""Data models shared across the bridge reader, state machine, TTS, and TUI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

TurnType = Literal[
    "depart",
    "straight",
    "left",
    "right",
    "slight-left",
    "slight-right",
    "sharp-left",
    "sharp-right",
    "ferry",
    "roundabout",
    "destination",
    "exit-highway",
]

VerbosityLevel = Literal["concise", "standard", "detailed"]
TTSEngineName = Literal["sherpa", "sapi", "edge", "http", "voice_pack"]


@dataclass
class UpcomingTurn:
    id: int
    type: str
    exit_count: int = 0
    distance_meters: int = 0
    gap_to_next_meters: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UpcomingTurn":
        gap = data.get("gapToNextMeters")
        return cls(
            id=int(data.get("id", 0)),
            type=str(data.get("type", "straight")),
            exit_count=int(data.get("exitCount", 0) or 0),
            distance_meters=max(0, int(data.get("distanceMeters", 0) or 0)),
            gap_to_next_meters=int(gap) if gap is not None else None,
        )


@dataclass
class NavSnapshot:
    ts: int = 0
    bridge_ready: bool = False
    ws_connected: bool = False
    game_connected: bool = False
    paused: bool = False
    has_active_job: bool = False
    source_city: str = ""
    source_company: str = ""
    destination_city: str = ""
    destination_company: str = ""
    speed_kmh: int = 0
    speed_limit_kmh: int = 0
    fuel_liters: int = 0
    fuel_capacity_liters: int = 0
    fuel_range_km: int = 0
    rest_stop_minutes: int = 0
    scale: float = 19.0
    route_active: bool = False
    route_remaining_km: int = 0
    eta_minutes: int = 0
    rerouted: bool = False
    arrived: bool = False
    upcoming_turns: list[UpcomingTurn] = field(default_factory=list)

    @property
    def fuel_percent(self) -> int:
        if self.fuel_capacity_liters <= 0:
            return 0
        return max(0, min(100, round((self.fuel_liters / self.fuel_capacity_liters) * 100)))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NavSnapshot":
        turns_raw = data.get("upcomingTurns") or []
        turns = [UpcomingTurn.from_dict(t) for t in turns_raw if isinstance(t, dict)]
        return cls(
            ts=int(data.get("ts", 0) or 0),
            bridge_ready=bool(data.get("bridgeReady", False)),
            ws_connected=bool(data.get("wsConnected", False)),
            game_connected=bool(data.get("gameConnected", False)),
            paused=bool(data.get("paused", False)),
            has_active_job=bool(data.get("hasActiveJob", False)),
            source_city=str(data.get("sourceCity", "") or ""),
            source_company=str(data.get("sourceCompany", "") or ""),
            destination_city=str(data.get("destinationCity", "") or ""),
            destination_company=str(data.get("destinationCompany", "") or ""),
            speed_kmh=int(data.get("speedKmh", 0) or 0),
            speed_limit_kmh=int(data.get("speedLimitKmh", 0) or 0),
            fuel_liters=int(data.get("fuelLiters", 0) or 0),
            fuel_capacity_liters=int(data.get("fuelCapacityLiters", 0) or 0),
            fuel_range_km=int(data.get("fuelRangeKm", 0) or 0),
            rest_stop_minutes=int(data.get("restStopMinutes", 0) or 0),
            scale=float(data.get("scale", 19.0) or 19.0),
            route_active=bool(data.get("routeActive", False)),
            route_remaining_km=int(data.get("routeRemainingKm", 0) or 0),
            eta_minutes=int(data.get("etaMinutes", 0) or 0),
            rerouted=bool(data.get("rerouted", False)),
            arrived=bool(data.get("arrived", False)),
            upcoming_turns=turns,
        )


PRIORITY_LOW = 20
PRIORITY_NORMAL = 50
PRIORITY_HIGH = 80
PRIORITY_CRITICAL = 100


@dataclass
class VoicePrompt:
    text: str
    priority: int = PRIORITY_NORMAL
    category: str = "nav"
    clip_keys: list[str] = field(default_factory=list)
    interrupt_below: int = 0


@dataclass
class SpokenRecord:
    timestamp: str
    text: str
    priority: int
    engine: str
