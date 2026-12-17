"""Hot-swappable TTS manager with priority queue and real-time interruption."""

from __future__ import annotations

import datetime
import heapq
import threading
from collections import deque
from pathlib import Path
from typing import Callable

from ..config import AppConfig
from ..models import PRIORITY_NORMAL, SpokenRecord, VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine
from .edge_tts_engine import EdgeTTSEngine
from .http_tts import HttpTTSEngine
from .sapi_tts import SapiTTSEngine
from .voice_pack import VoicePackEngine


class TTSManager:
    """Manages pluggable TTS backends, priority scheduling, preemption, and spoken history."""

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

        self._engines["sapi"] = SapiTTSEngine(
            voice_hint=str(sapi_cfg.get("voice_hint", "Chinese")),
        )
        self._engines["edge"] = EdgeTTSEngine(
            player=self.player,
            voice=str(edge_cfg.get("voice", "zh-CN-XiaoxiaoNeural")),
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
            fb_name = str(pack_cfg.get("fallback_engine", "sapi"))
            if fb_name == "voice_pack" or fb_name not in self._engines:
                fb_name = "sapi"
            return self._engines[fb_name]

        self._engines["voice_pack"] = VoicePackEngine(
            player=self.player,
            pack_dir=pack_dir,
            fallback_provider=get_fallback,
        )

    @property
    def active_engine_name(self) -> str:
        name = str(self.config.data.get("tts_engine", "sapi"))
        return name if name in self._engines else "sapi"

    @property
    def active_engine(self) -> BaseTTSEngine:
        return self._engines[self.active_engine_name]

    @property
    def active_engine_display(self) -> str:
        return self.active_engine.display_name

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
            # High-priority prompt interrupts lower-priority currently speaking audio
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
                # Also drop queued items strictly below interrupt threshold
                self._queue = [
                    item
                    for item in self._queue
                    if item[2].priority > prompt.interrupt_below
                ]
                heapq.heapify(self._queue)

            self._seq += 1
            heapq.heappush(self._queue, (-prompt.priority, self._seq, prompt))
            # Prevent unbounded queue growth
            if len(self._queue) > 8:
                self._queue = heapq.nsmallest(6, self._queue)
                heapq.heapify(self._queue)
            self._cond.notify()

    def speak_test(self) -> None:
        text = "语音测试正常，前方 400 米靠右驶出高速，驶出后 200 米进入环岛，走第 2 出口。"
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
                ok = engine.speak(prompt, volume=vol, rate=rate, stop_event=stop_ev)
            except Exception:
                ok = False

            # Automatic safety fallback to SAPI if online/HTTP engine fails
            if not ok and not stop_ev.is_set() and engine.name != "sapi":
                try:
                    self._engines["sapi"].speak(
                        prompt, volume=vol, rate=rate, stop_event=stop_ev
                    )
                except Exception:
                    pass

            with self._cond:
                self._current_priority = -1
