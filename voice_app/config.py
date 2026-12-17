"""Configuration loading, validation, and atomic persistence to config.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "tts_engine": "sapi",
    "verbosity": "detailed",
    "volume": 0.9,
    "rate": 1.0,
    "muted": False,
    "route_mode": "best",
    "telemetry_ws_url": "ws://127.0.0.1:30001",
    "bridge_interval_ms": 200,
    "edge_tts": {
        "voice": "zh-CN-XiaoxiaoNeural",
    },
    "sapi_tts": {
        "voice_hint": "Chinese",
    },
    "http_tts": {
        "url": "http://127.0.0.1:8880/v1/audio/speech",
        "api_key": "",
        "model": "kokoro",
        "voice": "zf_xiaoxiao",
        "response_format": "wav",
        "timeout_sec": 10.0,
    },
    "voice_pack": {
        "enabled": False,
        "directory": "voice_packs/default",
        "fallback_engine": "sapi",
    },
    "alerts": {
        "overspeed_tolerance_kmh": 5,
        "overspeed_cooldown_sec": 25,
        "low_fuel_percent": 15,
        "low_fuel_range_km": 150,
        "fatigue_warning_minutes": 90,
        "long_straight_min_meters": 2000,
        "chained_turn_gap_meters": 250,
    },
}

TTS_ENGINES = ("sapi", "edge", "http", "voice_pack")
VERBOSITY_LEVELS = ("concise", "standard", "detailed")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class AppConfig:
    """Mutable configuration wrapper with automatic persistence to config.json."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else Path.cwd() / "config.json"
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = _deep_merge(DEFAULT_CONFIG, loaded)
            except Exception:
                self.data = copy.deepcopy(DEFAULT_CONFIG)
        else:
            self.save()
        self._clamp()

    def _clamp(self) -> None:
        if self.data.get("tts_engine") not in TTS_ENGINES:
            self.data["tts_engine"] = "sapi"
        if self.data.get("verbosity") not in VERBOSITY_LEVELS:
            self.data["verbosity"] = "detailed"
        self.data["volume"] = round(max(0.1, min(1.0, float(self.data.get("volume", 0.9)))), 2)
        self.data["rate"] = round(max(0.6, min(1.8, float(self.data.get("rate", 1.0)))), 2)
        self.data["muted"] = bool(self.data.get("muted", False))

    def save(self) -> None:
        self._clamp()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def cycle_tts_engine(self) -> str:
        current = self.data["tts_engine"]
        idx = TTS_ENGINES.index(current) if current in TTS_ENGINES else 0
        nxt = TTS_ENGINES[(idx + 1) % len(TTS_ENGINES)]
        self.data["tts_engine"] = nxt
        self.save()
        return nxt

    def cycle_verbosity(self) -> str:
        current = self.data["verbosity"]
        idx = VERBOSITY_LEVELS.index(current) if current in VERBOSITY_LEVELS else 0
        nxt = VERBOSITY_LEVELS[(idx + 1) % len(VERBOSITY_LEVELS)]
        self.data["verbosity"] = nxt
        self.save()
        return nxt

    def adjust_volume(self, delta: float) -> float:
        self.data["volume"] = round(max(0.1, min(1.0, float(self.data["volume"]) + delta)), 2)
        self.save()
        return self.data["volume"]

    def adjust_rate(self, delta: float) -> float:
        self.data["rate"] = round(max(0.6, min(1.8, float(self.data["rate"]) + delta)), 2)
        self.save()
        return self.data["rate"]

    def toggle_mute(self) -> bool:
        self.data["muted"] = not bool(self.data["muted"])
        self.save()
        return self.data["muted"]
