"""In-process pure-CPU sherpa-onnx offline TTS engine (zero VRAM, 2~4 CPU threads)."""

from __future__ import annotations

import array
import io
import threading
import wave
from pathlib import Path
from typing import Any

from ..models import VoicePrompt
from .audio_player import AudioPlayer
from .base import BaseTTSEngine
from .model_manager import SherpaModelManager, resolve_model_files

try:
    import sherpa_onnx  # type: ignore
except ImportError:
    sherpa_onnx = None  # type: ignore


def _float_samples_to_wav(samples: Any, sample_rate: int) -> bytes:
    pcm = array.array("h")
    for s in samples:
        v = max(-1.0, min(1.0, float(s)))
        pcm.append(int(v * 32767.0))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


class SherpaOnnxTTSEngine(BaseTTSEngine):
    """Offline pure-CPU sherpa-onnx TTS backend supporting VITS and Kokoro models."""

    name = "sherpa"
    display_name = "Sherpa-ONNX (本地离线CPU)"

    def __init__(
        self,
        player: AudioPlayer,
        model_manager: SherpaModelManager,
        model_id: str = "vits-melo-tts-zh_en",
        sid: int = 0,
        num_threads: int = 2,
    ) -> None:
        self.player = player
        self.model_manager = model_manager
        self.model_id = model_id
        self.sid = max(0, int(sid))
        self.num_threads = max(1, min(4, int(num_threads)))

        self._lock = threading.Lock()
        self._tts: Any = None
        self._loaded_key: tuple[str, int] | None = None
        self.last_error: str = ""

    @staticmethod
    def is_package_available() -> bool:
        return sherpa_onnx is not None

    def is_ready(self) -> bool:
        if sherpa_onnx is None:
            return False
        spec = self.model_manager.get_model(self.model_id)
        if spec and spec.installed:
            return True
        return self.model_manager.first_installed_model() is not None

    def active_model_label(self) -> str:
        spec = self.model_manager.get_model(self.model_id)
        if spec and spec.installed:
            if spec.max_sid > 0:
                return f"{spec.id} (#{self.sid})"
            return spec.id
        first = self.model_manager.first_installed_model()
        if first:
            return f"{first.id} (#{self.sid})"
        return "未安装模型"

    def configure(
        self,
        model_id: str | None = None,
        sid: int | None = None,
        num_threads: int | None = None,
    ) -> None:
        with self._lock:
            if model_id is not None and model_id != self.model_id:
                self.model_id = model_id
                self._tts = None
                self._loaded_key = None
            if sid is not None:
                self.sid = max(0, int(sid))
            if num_threads is not None:
                clamped = max(1, min(4, int(num_threads)))
                if clamped != self.num_threads:
                    self.num_threads = clamped
                    self._tts = None
                    self._loaded_key = None

    def unload(self) -> None:
        with self._lock:
            self._tts = None
            self._loaded_key = None

    def _ensure_loaded(self) -> Any:
        if sherpa_onnx is None:
            self.last_error = "未安装 sherpa-onnx Python 包"
            return None

        target_id = self.model_id
        spec = self.model_manager.get_model(target_id)
        if not spec or not spec.installed or not spec.local_dir:
            fallback_spec = self.model_manager.first_installed_model()
            if not fallback_spec or not fallback_spec.local_dir:
                self.last_error = "models/tts/ 下暂无已安装的离线语音包"
                return None
            spec = fallback_spec
            target_id = spec.id

        desired_key = (target_id, self.num_threads)
        with self._lock:
            if self._tts is not None and self._loaded_key == desired_key:
                return self._tts

            files = resolve_model_files(spec.local_dir)
            if not files:
                self.last_error = f"模型目录无效: {spec.local_dir}"
                return None

            candidates = list(files.get("model_candidates") or [str(files["model"])])
            last_exc: Exception | None = None
            for model_path in candidates:
                try:
                    if files["arch"] == "kokoro":
                        model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                                model=str(model_path),
                                voices=str(files["voices"]),
                                tokens=str(files["tokens"]),
                                data_dir=str(files["data_dir"]),
                                dict_dir=str(files["dict_dir"]),
                                lexicon=str(files["lexicon"]),
                            ),
                            provider="cpu",
                            num_threads=self.num_threads,
                            debug=False,
                        )
                    else:
                        model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                                model=str(model_path),
                                lexicon=str(files["lexicon"]),
                                tokens=str(files["tokens"]),
                                data_dir=str(files["data_dir"]),
                                dict_dir=str(files["dict_dir"]),
                            ),
                            provider="cpu",
                            num_threads=self.num_threads,
                            debug=False,
                        )

                    tts_cfg = sherpa_onnx.OfflineTtsConfig(
                        model=model_cfg,
                        rule_fsts=str(files.get("rule_fsts", "")),
                        max_num_sentences=1,
                    )
                    if not tts_cfg.validate():
                        last_exc = RuntimeError(f"sherpa-onnx 配置校验失败: {target_id}")
                        continue

                    self._tts = sherpa_onnx.OfflineTts(tts_cfg)
                    self._loaded_key = desired_key
                    self.last_error = ""
                    return self._tts
                except Exception as exc:
                    last_exc = exc
                    continue

            err_detail = str(last_exc) if last_exc else "未知错误"
            if "Protobuf parsing failed" in err_detail:
                err_detail += "（模型文件损坏或下载不完整，请按 X 删除后按 D 重新下载）"
            self.last_error = f"加载模型失败: {err_detail}"
            self._tts = None
            self._loaded_key = None
            return None

    def cache_identity(self) -> tuple[str, str]:
        return self.model_id, f"sid{self.sid}"

    def synthesize(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
    ) -> bytes | None:
        tts = self._ensure_loaded()
        if tts is None:
            return None
        try:
            audio = tts.generate(
                prompt.text,
                sid=self.sid,
                speed=max(0.5, min(2.0, float(rate))),
            )
            if not audio or not getattr(audio, "samples", None):
                return None
            return _float_samples_to_wav(audio.samples, audio.sample_rate)
        except Exception as exc:
            self.last_error = f"推理失败: {exc}"
            return None

    def speak(
        self,
        prompt: VoicePrompt,
        volume: float,
        rate: float,
        stop_event: threading.Event,
    ) -> bool:
        if stop_event.is_set():
            return False
        wav_bytes = self.synthesize(prompt, volume=volume, rate=rate)
        if not wav_bytes or stop_event.is_set():
            return False
        return self.player.play_bytes(wav_bytes, volume=volume, stop_event=stop_event)

    def stop(self) -> None:
        self.player.stop()

    def close(self) -> None:
        self.stop()
        self.unload()
