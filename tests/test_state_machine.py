"""Unit tests for the Amap-style voice navigation state machine and text builder."""

from __future__ import annotations

import unittest

from voice_app.models import (
    NavSnapshot,
    PRIORITY_CRITICAL,
    PRIORITY_HIGH,
    PRIORITY_LOW,
    UpcomingTurn,
)
from voice_app.state_machine import NavigationStateMachine


def _base_snap(**kwargs) -> NavSnapshot:
    defaults = dict(
        bridge_ready=True,
        ws_connected=True,
        game_connected=True,
        paused=False,
        has_active_job=True,
        source_city="Berlin",
        destination_city="Hamburg",
        destination_company="Stokes",
        speed_kmh=85,
        speed_limit_kmh=90,
        fuel_liters=500,
        fuel_capacity_liters=800,
        fuel_range_km=1200,
        rest_stop_minutes=400,
        scale=19.0,
        route_active=True,
        route_remaining_km=280,
        eta_minutes=210,
        upcoming_turns=[],
    )
    defaults.update(kwargs)
    return NavSnapshot(**defaults)


class TestNavigationStateMachine(unittest.TestCase):
    def test_highway_three_tier_exit_with_lane_advice_and_dedup(self) -> None:
        sm = NavigationStateMachine()

        # First tick: depart + tier 3 (~1000m) highway exit
        turn_far = UpcomingTurn(id=101, type="exit-highway", distance_meters=1000)
        prompts = sm.process(_base_snap(speed_kmh=85, upcoming_turns=[turn_far]), verbosity="detailed", now_ts=1.0)
        texts = [p.text for p in prompts]
        self.assertTrue(any("导航开始" in t for t in texts))
        self.assertTrue(any("1 公里" in t and "最右侧车道" in t for t in texts), texts)

        # Same tier again -> deduplicated (no turn prompt)
        turn_far_2 = UpcomingTurn(id=101, type="exit-highway", distance_meters=920)
        prompts2 = sm.process(_base_snap(speed_kmh=85, upcoming_turns=[turn_far_2]), verbosity="detailed", now_ts=2.0)
        self.assertEqual([p for p in prompts2 if p.category == "turn"], [])

        # Tier 2 (~400m)
        turn_mid = UpcomingTurn(id=101, type="exit-highway", distance_meters=400)
        prompts3 = sm.process(_base_snap(speed_kmh=85, upcoming_turns=[turn_mid]), verbosity="detailed", now_ts=3.0)
        turn_p3 = [p for p in prompts3 if p.category == "turn"]
        self.assertEqual(len(turn_p3), 1)
        self.assertIn("400 米", turn_p3[0].text)
        self.assertEqual(turn_p3[0].priority, PRIORITY_HIGH)

        # Tier 1 (~120m execute)
        turn_exec = UpcomingTurn(id=101, type="exit-highway", distance_meters=120)
        prompts4 = sm.process(_base_snap(speed_kmh=85, upcoming_turns=[turn_exec]), verbosity="detailed", now_ts=4.0)
        turn_p4 = [p for p in prompts4 if p.category == "turn"]
        self.assertEqual(len(turn_p4), 1)
        self.assertEqual(turn_p4[0].priority, PRIORITY_CRITICAL)

    def test_urban_roundabout_early_announcement_and_chained_turn(self) -> None:
        sm = NavigationStateMachine()
        # Prime route active
        sm.process(_base_snap(speed_kmh=50, upcoming_turns=[]), verbosity="detailed", now_ts=1.0)

        t1 = UpcomingTurn(id=201, type="left", distance_meters=350, gap_to_next_meters=150)
        t2 = UpcomingTurn(id=202, type="roundabout", exit_count=2, distance_meters=500, gap_to_next_meters=800)

        prompts = sm.process(_base_snap(speed_kmh=50, upcoming_turns=[t1, t2]), verbosity="detailed", now_ts=2.0)
        turn_p = [p for p in prompts if p.category == "turn"]
        self.assertEqual(len(turn_p), 1)
        self.assertIn("左转", turn_p[0].text)
        self.assertIn("左转后", turn_p[0].text)
        self.assertIn("第 2 出口", turn_p[0].text)

        # Roundabout as primary turn gets early tier-3 announcement at 400m (fixing upstream gap)
        t_rb = UpcomingTurn(id=301, type="roundabout", exit_count=3, distance_meters=380, gap_to_next_meters=900)
        prompts_rb = sm.process(_base_snap(speed_kmh=45, upcoming_turns=[t_rb]), verbosity="standard", now_ts=3.0)
        rb_p = [p for p in prompts_rb if p.category == "turn"]
        self.assertEqual(len(rb_p), 1)
        self.assertIn("环岛", rb_p[0].text)
        self.assertIn("第 3 出口", rb_p[0].text)

    def test_long_straight_and_status_alerts_and_reroute(self) -> None:
        sm = NavigationStateMachine()
        sm.process(_base_snap(speed_kmh=80, speed_limit_kmh=90), verbosity="detailed", now_ts=1.0)

        # Long straight > 2000m in detailed mode
        far_turn = UpcomingTurn(id=401, type="right", distance_meters=3500)
        p_straight = sm.process(
            _base_snap(speed_kmh=80, speed_limit_kmh=90, upcoming_turns=[far_turn]),
            verbosity="detailed",
            now_ts=2.0,
        )
        self.assertTrue(any(p.category == "straight" and "3.5 公里" in p.text for p in p_straight))
        self.assertTrue(any(p.priority == PRIORITY_LOW for p in p_straight))

        # Speed limit sharp drop 90 -> 60 + overspeed
        p_speed = sm.process(
            _base_snap(speed_kmh=80, speed_limit_kmh=60, upcoming_turns=[far_turn]),
            verbosity="detailed",
            now_ts=30.0,
        )
        self.assertTrue(any(p.category == "speed_drop" and "60" in p.text for p in p_speed))
        self.assertTrue(any(p.category == "overspeed" for p in p_speed))

        # Overspeed cooldown prevents spam at t=35s
        p_speed_cool = sm.process(
            _base_snap(speed_kmh=80, speed_limit_kmh=60, upcoming_turns=[far_turn]),
            verbosity="detailed",
            now_ts=35.0,
        )
        self.assertFalse(any(p.category == "overspeed" for p in p_speed_cool))

        # Low fuel & fatigue & reroute
        p_alerts = sm.process(
            _base_snap(
                speed_kmh=55,
                speed_limit_kmh=60,
                fuel_liters=80,
                fuel_capacity_liters=800,
                fuel_range_km=120,
                rest_stop_minutes=60,
                rerouted=True,
                upcoming_turns=[far_turn],
            ),
            verbosity="detailed",
            now_ts=40.0,
        )
        cats = {p.category for p in p_alerts}
        self.assertIn("fuel", cats)
        self.assertIn("fatigue", cats)
        self.assertIn("reroute", cats)


if __name__ == "__main__":
    unittest.main()
