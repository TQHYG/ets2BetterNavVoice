"""Configuration loading, validation, and atomic persistence to config.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "tts_engine": "sherpa",
    "verbosity": "detailed",
    "volume": 0.9,
    "rate": 1.0,
    "muted": False,
    "route_mode": "best",
    "telemetry_ws_url": "ws://127.0.0.1:30001",
    "bridge_interval_ms": 200,
    "sherpa_tts": {
        "models_dir": "models/tts",
        "model_id": "vits-melo-tts-zh_en",
        "sid": 0,
        "num_threads": 2,
        "github_mirror_prefix": "",
    },
    "tts_cache": {
        "enabled": True,
        "directory": ".tts_cache",
        "max_entries": 500,
    },
    "edge_tts": {
        "voice": "zh-CN-XiaoxiaoNeural",
        "timeout_sec": 6.0,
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
        "fallback_engine": "sherpa",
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

TTS_ENGINES = ("sherpa", "sapi", "edge", "http", "voice_pack")
VERBOSITY_LEVELS = ("concise", "standard", "detailed")
ROUTE_MODES = ("best", "shortest", "scenic")
SHERPA_THREAD_OPTIONS = (2, 3, 4)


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
            self.data["tts_engine"] = "sherpa"
        if self.data.get("verbosity") not in VERBOSITY_LEVELS:
            self.data["verbosity"] = "detailed"
        if self.data.get("route_mode") not in ROUTE_MODES:
            self.data["route_mode"] = "best"
        self.data["volume"] = round(max(0.1, min(1.0, float(self.data.get("volume", 0.9)))), 2)
        self.data["rate"] = round(max(0.6, min(1.8, float(self.data.get("rate", 1.0)))), 2)
        self.data["muted"] = bool(self.data.get("muted", False))

        sherpa = self.data.setdefault("sherpa_tts", copy.deepcopy(DEFAULT_CONFIG["sherpa_tts"]))
        sherpa["num_threads"] = max(1, min(4, int(sherpa.get("num_threads", 2))))
        sherpa["sid"] = max(0, int(sherpa.get("sid", 0)))

    def save(self) -> None:
        self._clamp()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def set_tts_engine(self, engine: str) -> str:
        if engine in TTS_ENGINES:
            self.data["tts_engine"] = engine
            self.save()
        return str(self.data["tts_engine"])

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

    def cycle_route_mode(self) -> str:
        current = self.data.get("route_mode", "best")
        idx = ROUTE_MODES.index(current) if current in ROUTE_MODES else 0
        nxt = ROUTE_MODES[(idx + 1) % len(ROUTE_MODES)]
        self.data["route_mode"] = nxt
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

    def toggle_cache_enabled(self) -> bool:
        cache_cfg = self.data.setdefault("tts_cache", copy.deepcopy(DEFAULT_CONFIG["tts_cache"]))
        cache_cfg["enabled"] = not bool(cache_cfg.get("enabled", True))
        self.save()
        return bool(cache_cfg["enabled"])

    def set_sherpa_model(self, model_id: str, default_sid: int | None = None) -> None:
        sherpa = self.data.setdefault("sherpa_tts", copy.deepcopy(DEFAULT_CONFIG["sherpa_tts"]))
        sherpa["model_id"] = model_id
        if default_sid is not None:
            sherpa["sid"] = max(0, int(default_sid))
        self.save()

    def adjust_sherpa_sid(self, delta: int, max_sid: int = 200) -> int:
        sherpa = self.data.setdefault("sherpa_tts", copy.deepcopy(DEFAULT_CONFIG["sherpa_tts"]))
        upper = max(0, int(max_sid))
        new_sid = max(0, min(upper, int(sherpa.get("sid", 0)) + delta))
        sherpa["sid"] = new_sid
        self.save()
        return new_sid

    def cycle_sherpa_threads(self) -> int:
        sherpa = self.data.setdefault("sherpa_tts", copy.deepcopy(DEFAULT_CONFIG["sherpa_tts"]))
        cur = int(sherpa.get("num_threads", 2))
        idx = SHERPA_THREAD_OPTIONS.index(cur) if cur in SHERPA_THREAD_OPTIONS else 0
        nxt = SHERPA_THREAD_OPTIONS[(idx + 1) % len(SHERPA_THREAD_OPTIONS)]
        sherpa["num_threads"] = nxt
        self.save()
        return nxt

    def cycle_github_mirror(self, mirrors: tuple[tuple[str, str], ...]) -> tuple[str, str]:
        sherpa = self.data.setdefault("sherpa_tts", copy.deepcopy(DEFAULT_CONFIG["sherpa_tts"]))
        cur = str(sherpa.get("github_mirror_prefix", ""))
        urls = [m[1] for m in mirrors]
        idx = urls.index(cur) if cur in urls else 0
        nxt = mirrors[(idx + 1) % len(mirrors)]
        sherpa["github_mirror_prefix"] = nxt[1]
        self.save()
        return nxt

    def cycle_edge_voice(self, voices: tuple[tuple[str, str], ...]) -> tuple[str, str]:
        edge = self.data.setdefault("edge_tts", copy.deepcopy(DEFAULT_CONFIG["edge_tts"]))
        cur = str(edge.get("voice", voices[0][0]))
        ids = [v[0] for v in voices]
        idx = ids.index(cur) if cur in ids else 0
        nxt = voices[(idx + 1) % len(voices)]
        edge["voice"] = nxt[0]
        self.save()
        return nxt

    def cycle_sapi_hint(self, hints: tuple[str, ...]) -> str:
        sapi = self.data.setdefault("sapi_tts", copy.deepcopy(DEFAULT_CONFIG["sapi_tts"]))
        cur = str(sapi.get("voice_hint", hints[0]))
        idx = hints.index(cur) if cur in hints else 0
        nxt = hints[(idx + 1) % len(hints)]
        sapi["voice_hint"] = nxt
        self.save()
        return nxt

    def cycle_http_format(self) -> str:
        http = self.data.setdefault("http_tts", copy.deepcopy(DEFAULT_CONFIG["http_tts"]))
        cur = str(http.get("response_format", "wav"))
        nxt = "mp3" if cur == "wav" else "wav"
        http["response_format"] = nxt
        self.save()
        return nxt

    def cycle_voice_pack_fallback(self) -> str:
        pack = self.data.setdefault("voice_pack", copy.deepcopy(DEFAULT_CONFIG["voice_pack"]))
        options = ("sherpa", "sapi", "edge")
        cur = str(pack.get("fallback_engine", "sherpa"))
        idx = options.index(cur) if cur in options else 0
        nxt = options[(idx + 1) % len(options)]
        pack["fallback_engine"] = nxt
        self.save()
        return nxt

    def cycle_alert_option(self, key: str, options: tuple[int, ...]) -> int:
        alerts = self.data.setdefault("alerts", copy.deepcopy(DEFAULT_CONFIG["alerts"]))
        cur = int(alerts.get(key, options[0]))
        idx = options.index(cur) if cur in options else 0
        nxt = options[(idx + 1) % len(options)]
        alerts[key] = nxt
        self.save()
        return nxt
