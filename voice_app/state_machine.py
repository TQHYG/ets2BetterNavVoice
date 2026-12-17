"""Amap-style voice navigation state machine with 3-tier adaptive prompts & deduplication."""

from __future__ import annotations

import time
from typing import Any

from .models import (
    NavSnapshot,
    PRIORITY_CRITICAL,
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_NORMAL,
    UpcomingTurn,
    VerbosityLevel,
    VoicePrompt,
)
from .text_builder import (
    build_arrived_prompt,
    build_depart_prompt,
    build_fatigue_prompt,
    build_long_straight_prompt,
    build_low_fuel_prompt,
    build_overspeed_prompt,
    build_reroute_prompt,
    build_speed_limit_drop_prompt,
    build_turn_prompt,
)


class NavigationStateMachine:
    """Consumes NavSnapshot updates and emits deduplicated, prioritized VoicePrompts."""

    def __init__(self, alerts_config: dict[str, Any] | None = None) -> None:
        self.alerts = alerts_config or {}
        # Map of turn_key -> lowest tier already spoken (3=far, 2=mid, 1=execute)
        self._spoken_tiers: dict[str, int] = {}
        self._long_straight_announced_for: str | None = None

        self._was_route_active = False
        self._active_job_signature = ""

        # Driving state trackers
        self._last_speed_limit: int = 0
        self._last_overspeed_ts: float = 0.0
        self._last_speed_drop_ts: float = 0.0
        self._low_fuel_announced = False
        self._critical_fuel_announced = False
        self._fatigue_announced_stage = 0  # 0=none, 1=90m, 2=30m

    def reset_route_tracking(self) -> None:
        self._spoken_tiers.clear()
        self._long_straight_announced_for = None

    def _turn_key(self, turn: UpcomingTurn) -> str:
        return f"{turn.id}:{turn.type}:{turn.exit_count}"

    def _select_tier(self, turn: UpcomingTurn, speed_kmh: int) -> tuple[int | None, bool]:
        """Return (tier, is_highway) based on vehicle speed and maneuver type.

        Highway / fast (>= 70 km/h or exit-highway):
          tier 3: <= 1050m (advance ~1000m)
          tier 2: <= 420m  (mid ~400m)
          tier 1: <= 130m  (execute ~120m)

        Urban / normal (< 70 km/h):
          tier 3: <= 420m  (advance ~400m)
          tier 2: <= 160m  (mid ~150m)
          tier 1: <= 45m   (execute ~40m)
        """
        is_highway = speed_kmh >= 70 or turn.type == "exit-highway"
        d = turn.distance_meters

        if turn.type == "destination":
            if d <= 55:
                return 1, is_highway
            if d <= 200:
                return 2, is_highway
            if d <= 500:
                return 3, is_highway
            return None, is_highway

        if is_highway:
            if d <= 130:
                return 1, True
            if d <= 420:
                return 2, True
            if d <= 1050:
                return 3, True
            return None, True

        if d <= 45:
            return 1, False
        if d <= 160:
            return 2, False
        if d <= 420:
            return 3, False
        return None, False

    def process(
        self,
        snap: NavSnapshot,
        verbosity: VerbosityLevel = "detailed",
        now_ts: float | None = None,
    ) -> list[VoicePrompt]:
        """Evaluate a new telemetry/routing snapshot and return any prompts to speak."""
        now = now_ts if now_ts is not None else time.monotonic()
        prompts: list[VoicePrompt] = []

        if not snap.game_connected or snap.paused:
            return prompts

        # 1) Arrival event
        if snap.arrived:
            prompts.append(
                VoicePrompt(
                    text=build_arrived_prompt(snap.destination_city, verbosity),
                    priority=PRIORITY_CRITICAL,
                    category="arrive",
                    clip_keys=["arrived"],
                    interrupt_below=PRIORITY_HIGH,
                )
            )
            self._was_route_active = False
            self.reset_route_tracking()
            return prompts

        # 2) Route start / job change / reroute
        job_sig = (
            f"{snap.destination_city}|{snap.destination_company}"
            if snap.has_active_job
            else ""
        )
        if snap.route_active:
            if snap.rerouted:
                self.reset_route_tracking()
                prompts.append(
                    VoicePrompt(
                        text=build_reroute_prompt(verbosity),
                        priority=PRIORITY_HIGH,
                        category="reroute",
                        clip_keys=["rerouted"],
                        interrupt_below=PRIORITY_HIGH,
                    )
                )
            elif not self._was_route_active or (job_sig and job_sig != self._active_job_signature):
                self.reset_route_tracking()
                self._active_job_signature = job_sig
                prompts.append(
                    VoicePrompt(
                        text=build_depart_prompt(
                            snap.destination_city,
                            snap.destination_company,
                            snap.route_remaining_km,
                            verbosity,
                        ),
                        priority=PRIORITY_NORMAL,
                        category="depart",
                        clip_keys=["start_route"],
                    )
                )
            self._was_route_active = True
        else:
            if self._was_route_active:
                self._was_route_active = False
                self._active_job_signature = ""
                self.reset_route_tracking()

        # 3) Upcoming turns (3-tier adaptive + chained turns + long straight)
        if snap.route_active and snap.upcoming_turns:
            primary = snap.upcoming_turns[0]
            secondary = snap.upcoming_turns[1] if len(snap.upcoming_turns) > 1 else None
            turn_key = self._turn_key(primary)

            tier, is_highway = self._select_tier(primary, snap.speed_kmh)
            last_spoken_tier = self._spoken_tiers.get(turn_key, 99)

            if tier is not None and tier < last_spoken_tier:
                # In concise mode, skip tier 3 on urban roads to stay brief
                skip_tier = verbosity == "concise" and tier == 3 and not is_highway
                self._spoken_tiers[turn_key] = tier
                if len(self._spoken_tiers) > 64:
                    oldest_key = next(iter(self._spoken_tiers))
                    self._spoken_tiers.pop(oldest_key, None)

                if not skip_tier:
                    chained_gap = int(self.alerts.get("chained_turn_gap_meters", 250))
                    text, clips = build_turn_prompt(
                        primary,
                        tier=tier,
                        is_highway=is_highway,
                        verbosity=verbosity,
                        next_turn=secondary,
                        chained_gap_threshold=chained_gap,
                    )
                    if tier == 1 or primary.type in ("sharp-left", "sharp-right"):
                        priority = PRIORITY_CRITICAL
                        interrupt_below = PRIORITY_HIGH
                    elif tier == 2:
                        priority = PRIORITY_HIGH
                        interrupt_below = PRIORITY_NORMAL
                    else:
                        priority = PRIORITY_NORMAL
                        interrupt_below = PRIORITY_LOW

                    prompts.append(
                        VoicePrompt(
                            text=text,
                            priority=priority,
                            category="turn",
                            clip_keys=clips,
                            interrupt_below=interrupt_below,
                        )
                    )
            else:
                # Long straight reassurance (only in detailed mode)
                long_straight_m = int(self.alerts.get("long_straight_min_meters", 2000))
                if (
                    verbosity == "detailed"
                    and primary.distance_meters >= long_straight_m
                    and self._long_straight_announced_for != turn_key
                    and snap.speed_kmh >= 25
                ):
                    self._long_straight_announced_for = turn_key
                    prompts.append(
                        VoicePrompt(
                            text=build_long_straight_prompt(primary.distance_meters),
                            priority=PRIORITY_LOW,
                            category="straight",
                            clip_keys=["keep_straight"],
                        )
                    )

        # 4) Driving status callouts (speed limit drop, overspeed, fuel, fatigue)
        self._check_speed_alerts(snap, verbosity, now, prompts)
        self._check_fuel_and_fatigue(snap, verbosity, prompts)

        return prompts

    def _check_speed_alerts(
        self,
        snap: NavSnapshot,
        verbosity: VerbosityLevel,
        now: float,
        prompts: list[VoicePrompt],
    ) -> None:
        limit = snap.speed_limit_kmh
        speed = snap.speed_kmh

        # Speed limit sharp drop (e.g., 90 -> 60 or 80 -> 50, drop >= 20 km/h)
        if limit > 0 and self._last_speed_limit > 0:
            drop = self._last_speed_limit - limit
            if (
                verbosity != "concise"
                and drop >= 20
                and speed > limit
                and (now - self._last_speed_drop_ts) >= 12.0
            ):
                self._last_speed_drop_ts = now
                prompts.append(
                    VoicePrompt(
                        text=build_speed_limit_drop_prompt(limit),
                        priority=PRIORITY_HIGH,
                        category="speed_drop",
                        clip_keys=["speed_limit_drop"],
                        interrupt_below=PRIORITY_NORMAL,
                    )
                )
        if limit > 0:
            self._last_speed_limit = limit

        # Overspeed reminder with cooldown
        tol = int(self.alerts.get("overspeed_tolerance_kmh", 5))
        cooldown = float(self.alerts.get("overspeed_cooldown_sec", 25))
        if (
            verbosity != "concise"
            and limit > 0
            and speed > limit + tol
            and (now - self._last_overspeed_ts) >= cooldown
        ):
            self._last_overspeed_ts = now
            prompts.append(
                VoicePrompt(
                    text=build_overspeed_prompt(speed, limit, verbosity),
                    priority=PRIORITY_NORMAL,
                    category="overspeed",
                    clip_keys=["overspeed"],
                )
            )

    def _check_fuel_and_fatigue(
        self,
        snap: NavSnapshot,
        verbosity: VerbosityLevel,
        prompts: list[VoicePrompt],
    ) -> None:
        # Low fuel
        if snap.fuel_capacity_liters > 0:
            pct = snap.fuel_percent
            low_pct = int(self.alerts.get("low_fuel_percent", 15))
            low_range = int(self.alerts.get("low_fuel_range_km", 150))

            if pct > low_pct + 5:
                self._low_fuel_announced = False
                self._critical_fuel_announced = False
            elif pct <= 8 and not self._critical_fuel_announced:
                self._critical_fuel_announced = True
                prompts.append(
                    VoicePrompt(
                        text=build_low_fuel_prompt(pct, snap.fuel_range_km),
                        priority=PRIORITY_HIGH,
                        category="fuel",
                        clip_keys=["low_fuel"],
                    )
                )
            elif (
                (pct <= low_pct or (0 < snap.fuel_range_km <= low_range))
                and not self._low_fuel_announced
            ):
                self._low_fuel_announced = True
                prompts.append(
                    VoicePrompt(
                        text=build_low_fuel_prompt(pct, snap.fuel_range_km),
                        priority=PRIORITY_LOW,
                        category="fuel",
                        clip_keys=["low_fuel"],
                    )
                )

        # Fatigue warning
        rest = snap.rest_stop_minutes
        warn_mins = int(self.alerts.get("fatigue_warning_minutes", 90))
        if rest > warn_mins + 30:
            self._fatigue_announced_stage = 0
        elif 0 < rest <= 30 and self._fatigue_announced_stage < 2:
            self._fatigue_announced_stage = 2
            prompts.append(
                VoicePrompt(
                    text=build_fatigue_prompt(rest),
                    priority=PRIORITY_HIGH,
                    category="fatigue",
                    clip_keys=["fatigue"],
                )
            )
        elif (
            verbosity != "concise"
            and 30 < rest <= warn_mins
            and self._fatigue_announced_stage < 1
        ):
            self._fatigue_announced_stage = 1
            prompts.append(
                VoicePrompt(
                    text=build_fatigue_prompt(rest),
                    priority=PRIORITY_LOW,
                    category="fatigue",
                    clip_keys=["fatigue"],
                )
            )
