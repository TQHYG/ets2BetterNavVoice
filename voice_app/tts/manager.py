"""Hot-swappable TTS manager with sherpa-onnx, unified audio cache, priority queue, and smart fallback."""

from __future__ import annotations

import datetime
import heapq
import threading
from collections import deque
from pathlib import Path
from typing import Callable

from ..config import AppConfig
from ..models import PRIORITY_NORMAL, SpokenRecord, VoicePrompt
from .audio_cache import AudioCache
from .audio_player import AudioPlayer
from .base import BaseTTSEngine
from .edge_tts_engine import EdgeTTSEngine
from .http_tts import HttpTTSEngine
from .model_manager import SherpaModelManager
from .sapi_tts import SapiTTSEngine
from .sherpa_tts import SherpaOnnxTTSEngine
from .voice_pack import VoicePackEngine


class TTSManager:
    """Manages pluggable TTS backends, unified audio cache, priority scheduling, and fallback."""

    def __init__(
        self,
        config: AppConfig,
        project_root: Path | None = None,
        on_spoken: Callable[[SpokenRecord], None] | None = None,
    ) -> None:
        self.config = config
        self.project_root = project_root or Path.cwd()
        self.on_spoken = on_spoken
        self.player = AudioPlayer()

        cache_cfg = self.config.data.get("tts_cache", {})
        cache_dir = Path(str(cache_cfg.get("directory", ".tts_cache")))
        if not cache_dir.is_absolute():
            cache_dir = self.project_root / cache_dir
        self.cache = AudioCache(
            cache_dir=cache_dir,
            enabled=bool(cache_cfg.get("enabled", True)),
            max_entries=int(cache_cfg.get("max_entries", 500)),
        )

        sherpa_cfg = self.config.data.get("sherpa_tts", {})
        models_dir = Path(str(sherpa_cfg.get("models_dir", "models/tts")))
        if not models_dir.is_absolute():
            models_dir = self.project_root / models_dir
        self.model_manager = SherpaModelManager(models_dir)

        self._engines: dict[str, BaseTTSEngine] = {}
        self._init_engines()

        self._cond = threading.Condition()
        # Heap entries: (-priority, seq, VoicePrompt)
        self._queue: list[tuple[int, int, VoicePrompt]] = []
        self._seq = 0
        self._running = False
        self._worker: threading.Thread | None = None

        self._current_priority: int = -1
        self._current_stop_event = threading.Event()
        self.history: deque[SpokenRecord] = deque(maxlen=10)

    def _init_engines(self) -> None:
        cfg = self.config.data
        sapi_cfg = cfg.get("sapi_tts", {})
        edge_cfg = cfg.get("edge_tts", {})
        http_cfg = cfg.get("http_tts", {})
        pack_cfg = cfg.get("voice_pack", {})
        sherpa_cfg = cfg.get("sherpa_tts", {})

        self._engines["sherpa"] = SherpaOnnxTTSEngine(
            player=self.player,
            model_manager=self.model_manager,
            model_id=str(sherpa_cfg.get("model_id", "vits-melo-tts-zh_en")),
            sid=int(sherpa_cfg.get("sid", 0)),
            num_threads=int(sherpa_cfg.get("num_threads", 2)),
        )
        self._engines["sapi"] = SapiTTSEngine(
            voice_hint=str(sapi_cfg.get("voice_hint", "Chinese")),
        )
        self._engines["edge"] = EdgeTTSEngine(
            player=self.player,
            voice=str(edge_cfg.get("voice", "zh-CN-XiaoxiaoNeural")),
            timeout_sec=float(edge_cfg.get("timeout_sec", 6.0)),
        )
        self._engines["http"] = HttpTTSEngine(
            player=self.player,
            url=str(http_cfg.get("url", "http://127.0.0.1:8880/v1/audio/speech")),
            api_key=str(http_cfg.get("api_key", "")),
            model=str(http_cfg.get("model", "kokoro")),
            voice=str(http_cfg.get("voice", "zf_xiaoxiao")),
            response_format=str(http_cfg.get("response_format", "wav")),
            timeout_sec=float(http_cfg.get("timeout_sec", 10.0)),
        )

        pack_dir = Path(str(pack_cfg.get("directory", "voice_packs/default")))
        if not pack_dir.is_absolute():
            pack_dir = self.project_root / pack_dir

        def get_fallback() -> BaseTTSEngine:
            fb_name = str(self.config.data.get("voice_pack", {}).get("fallback_engine", "sherpa"))
            if fb_name == "sherpa" and self.sherpa_engine.is_ready():
                return self.sherpa_engine
            if fb_name != "voice_pack" and fb_name in self._engines and fb_name != "sherpa":
                return self._engines[fb_name]
            return self._engines["sapi"]

        self._engines["voice_pack"] = VoicePackEngine(
            player=self.player,
            pack_dir=pack_dir,
            fallback_provider=get_fallback,
        )

    @property
    def sherpa_engine(self) -> SherpaOnnxTTSEngine:
        return self._engines["sherpa"]  # type: ignore[return-value]

    @property
    def edge_engine(self) -> EdgeTTSEngine:
        return self._engines["edge"]  # type: ignore[return-value]

    @property
    def sapi_engine(self) -> SapiTTSEngine:
        return self._engines["sapi"]  # type: ignore[return-value]

    @property
    def http_engine(self) -> HttpTTSEngine:
        return self._engines["http"]  # type: ignore[return-value]

    @property
    def voice_pack_engine(self) -> VoicePackEngine:
        return self._engines["voice_pack"]  # type: ignore[return-value]

    def sync_from_config(self) -> None:
        """Apply updated config.json fields live to all engines and the cache."""
        cfg = self.config.data
        sherpa_cfg = cfg.get("sherpa_tts", {})
        self.sherpa_engine.configure(
            model_id=str(sherpa_cfg.get("model_id", "vits-melo-tts-zh_en")),
            sid=int(sherpa_cfg.get("sid", 0)),
            num_threads=int(sherpa_cfg.get("num_threads", 2)),
        )

        edge_cfg = cfg.get("edge_tts", {})
        self.edge_engine.voice = str(edge_cfg.get("voice", "zh-CN-XiaoxiaoNeural"))
        self.edge_engine.timeout_sec = max(2.0, float(edge_cfg.get("timeout_sec", 6.0)))

        sapi_cfg = cfg.get("sapi_tts", {})
        self.sapi_engine.set_voice_hint(str(sapi_cfg.get("voice_hint", "Chinese")))

        http_cfg = cfg.get("http_tts", {})
        self.http_engine.url = str(http_cfg.get("url", self.http_engine.url))
        self.http_engine.model = str(http_cfg.get("model", self.http_engine.model))
        self.http_engine.voice = str(http_cfg.get("voice", self.http_engine.voice))
        self.http_engine.response_format = str(http_cfg.get("response_format", "wav"))

        cache_cfg = cfg.get("tts_cache", {})
        self.cache.enabled = bool(cache_cfg.get("enabled", True))
        self.cache.max_entries = max(50, int(cache_cfg.get("max_entries", 500)))

    @property
    def active_engine_name(self) -> str:
        name = str(self.config.data.get("tts_engine", "sherpa"))
        return name if name in self._engines else "sapi"

    @property
    def active_engine(self) -> BaseTTSEngine:
        return self._engines[self.active_engine_name]

    @property
    def active_engine_display(self) -> str:
        return self.active_engine.display_name

    def active_voice_summary(self) -> str:
        """Human-readable active engine + loaded voice/model label for the TUI header."""
        name = self.active_engine_name
        if name == "sherpa":
            return f"Sherpa-ONNX · {self.sherpa_engine.active_model_label()}"
        if name == "edge":
            return f"Edge-TTS · {self.edge_engine.voice}"
        if name == "http":
            return f"HTTP · {self.http_engine.model}/{self.http_engine.voice}"
        if name == "voice_pack":
            pack_name = self.voice_pack_engine.pack_dir.name
            return f"语音包 · {pack_name}"
        return f"SAPI5 · {self.sapi_engine.voice_hint}"

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker = threading.Thread(
            target=self._run_loop,
            name="ets2-tts-worker",
            daemon=True,
        )
        self._worker.start()

    def enqueue(self, prompt: VoicePrompt) -> None:
        if not prompt.text.strip():
            return
        if bool(self.config.data.get("muted", False)):
            return

        with self._cond:
            if (
                self._current_priority >= 0
                and prompt.interrupt_below > 0
                and self._current_priority <= prompt.interrupt_below
            ):
                self._current_stop_event.set()
                try:
                    self.active_engine.stop()
                except Exception:
                    pass
                self._queue = [
                    item
                    for item in self._queue
                    if item[2].priority > prompt.interrupt_below
                ]
                heapq.heapify(self._queue)

            self._seq += 1
            heapq.heappush(self._queue, (-prompt.priority, self._seq, prompt))
            if len(self._queue) > 8:
                self._queue = heapq.nsmallest(6, self._queue)
                heapq.heapify(self._queue)
            self._cond.notify()

    def speak_test(self, custom_text: str | None = None) -> None:
        text = custom_text or "语音测试正常，前方 400 米靠右驶出高速，驶出后 200 米进入环岛，走第 2 出口。"
        self.enqueue(
            VoicePrompt(
                text=text,
                priority=PRIORITY_NORMAL + 10,
                category="test",
                interrupt_below=PRIORITY_NORMAL,
            )
        )

    def clear_and_stop(self) -> None:
        with self._cond:
            self._queue.clear()
            self._current_stop_event.set()
        try:
            self.active_engine.stop()
        except Exception:
            pass
        self.player.stop()

    def shutdown(self) -> None:
        self._running = False
        with self._cond:
            self._queue.clear()
            self._current_stop_event.set()
            self._cond.notify_all()
        for eng in self._engines.values():
            try:
                eng.close()
            except Exception:
                pass
        self.player.stop()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=1.5)

    def _speak_with_cache(
        self,
        engine: BaseTTSEngine,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        """Play from unified local .wav cache when available; otherwise synthesize & cache."""
        if stop_event.is_set():
            return False

        # VoicePack uses direct local clip stitching; bypass text-hash cache
        if engine.name == "voice_pack":
            return engine.speak(prompt, volume=volume, rate=rate, stop_event=stop_event)

        model_id, voice_id = engine.cache_identity()
        cached = self.cache.get(engine.name, model_id, voice_id, rate, prompt.text)
        if cached is not None:
            return self.player.play_bytes(cached, volume=volume, stop_event=stop_event)

        # Synthesize bytes if engine supports it -> cache -> play
        audio_bytes = engine.synthesize(prompt, volume=volume, rate=rate)
        if audio_bytes is not None:
            self.cache.put(engine.name, model_id, voice_id, rate, prompt.text, audio_bytes)
            if stop_event.is_set():
                return False
            return self.player.play_bytes(audio_bytes, volume=volume, stop_event=stop_event)

        # Fallback to engine's native speak() (e.g., Windows SAPI5 direct zero-latency stream)
        if engine.name == "sapi":
            return engine.speak(prompt, volume=volume, rate=rate, stop_event=stop_event)
        return False

    def _fallback_chain(self, primary_name: str) -> list[BaseTTSEngine]:
        """Build ordered fallback engines: local sherpa-onnx first (if ready), then Windows SAPI5."""
        chain: list[BaseTTSEngine] = []
        if primary_name != "sherpa" and self.sherpa_engine.is_ready():
            chain.append(self.sherpa_engine)
        if primary_name != "sapi":
            chain.append(self.sapi_engine)
        return chain

    def _run_loop(self) -> None:
        while self._running:
            with self._cond:
                while self._running and not self._queue:
                    self._cond.wait(timeout=0.25)
                if not self._running:
                    break
                _, _, prompt = heapq.heappop(self._queue)
                self._current_priority = prompt.priority
                self._current_stop_event = threading.Event()
                stop_ev = self._current_stop_event

            if bool(self.config.data.get("muted", False)):
                with self._cond:
                    self._current_priority = -1
                continue

            engine = self.active_engine
            vol = float(self.config.data.get("volume", 0.9))
            rate = float(self.config.data.get("rate", 1.0))

            record = SpokenRecord(
                timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
                text=prompt.text,
                priority=prompt.priority,
                engine=engine.name,
            )
            self.history.appendleft(record)
            if self.on_spoken:
                try:
                    self.on_spoken(record)
                except Exception:
                    pass

            ok = False
            try:
                ok = self._speak_with_cache(engine, prompt, volume=vol, rate=rate, stop_event=stop_ev)
            except Exception:
                ok = False

            # Automatic offline/timeout fallback: Edge/HTTP -> local sherpa-onnx -> Windows SAPI5
            if not ok and not stop_ev.is_set():
                for fb in self._fallback_chain(engine.name):
                    if stop_ev.is_set():
                        break
                    try:
                        if self._speak_with_cache(fb, prompt, volume=vol, rate=rate, stop_event=stop_ev):
                            break
                    except Exception:
                        continue

            with self._cond:
                self._current_priority = -1
