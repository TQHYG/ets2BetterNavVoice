"""Sherpa-ONNX offline TTS model catalog, local scanner, downloader, and extractor."""

from __future__ import annotations

import shutil
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

OFFICIAL_RELEASE_PREFIX = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
)

PRESET_MIRRORS: tuple[tuple[str, str], ...] = (
    ("官方直连 (GitHub)", ""),
    ("镜像 ghfast.top", "https://ghfast.top/"),
    ("镜像 ghproxy.net", "https://ghproxy.net/"),
)


@dataclass
class SherpaModelSpec:
    id: str
    name: str
    archive: str
    arch: str  # "vits" | "kokoro"
    description: str
    size_hint: str
    default_sid: int = 0
    max_sid: int = 0
    builtin: bool = True
    installed: bool = False
    local_dir: Path | None = None


BUILTIN_SHERPA_MODELS: tuple[SherpaModelSpec, ...] = (
    SherpaModelSpec(
        id="vits-melo-tts-zh_en",
        name="MeloTTS 中英女声 (默认推荐)",
        archive="vits-melo-tts-zh_en.tar.bz2",
        arch="vits",
        description="默认推荐，中英自然女声，语调流畅清晰",
        size_hint="约 160 MB",
        default_sid=0,
        max_sid=0,
        builtin=True,
    ),
    SherpaModelSpec(
        id="vits-icefall-zh-aishell3",
        name="AISHELL3 轻量多音色 (174 说话人)",
        archive="vits-icefall-zh-aishell3.tar.bz2",
        arch="vits",
        description="超轻量多音色，支持 0~173 共 174 个说话人 ID",
        size_hint="约 50 MB",
        default_sid=0,
        max_sid=173,
        builtin=True,
    ),
    SherpaModelSpec(
        id="kokoro-multi-lang-v1_1",
        name="Kokoro 多语种高质量中文 (v1.1)",
        archive="kokoro-multi-lang-v1_1.tar.bz2",
        arch="kokoro",
        description="高质量轻量中文多音色，自然度极佳",
        size_hint="约 350 MB",
        default_sid=45,
        max_sid=102,
        builtin=True,
    ),
)


@dataclass
class DownloadState:
    active: bool = False
    model_id: str = ""
    stage: str = ""  # "downloading" | "extracting" | "done" | "error"
    downloaded_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    error: str = ""

    @property
    def percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.downloaded_bytes / self.total_bytes) * 100.0)


def build_download_url(archive: str, mirror_prefix: str = "") -> str:
    official = f"{OFFICIAL_RELEASE_PREFIX}{archive}"
    prefix = (mirror_prefix or "").strip()
    if not prefix:
        return official
    if not prefix.endswith("/"):
        prefix += "/"
    return f"{prefix}{official}"


def _is_valid_onnx_file(path: Path) -> bool:
    """Reject empty files, Git LFS pointer stubs, and HTML error pages."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        head = path.read_bytes()[:64]
        if head.startswith(b"version https://git-lfs.github.com"):
            return False
        stripped = head.lstrip()
        if stripped.startswith((b"<html", b"<!DOCTYPE", b"<!doctype")):
            return False
        return True
    except OSError:
        return False


def _ordered_onnx_candidates(model_dir: Path) -> list[Path]:
    """Return valid .onnx files ordered by preference: model.onnx -> model.int8.onnx -> largest."""
    valid = [p for p in model_dir.glob("*.onnx") if _is_valid_onnx_file(p)]

    def _rank(p: Path) -> tuple[int, int, str]:
        if p.name == "model.onnx":
            tier = 0
        elif p.name == "model.int8.onnx":
            tier = 1
        else:
            tier = 2
        try:
            size = -p.stat().st_size
        except OSError:
            size = 0
        return (tier, size, p.name)

    return sorted(valid, key=_rank)


def detect_model_arch(model_dir: Path) -> str | None:
    """Detect whether a directory contains a valid sherpa-onnx VITS or Kokoro model."""
    if not model_dir.is_dir():
        return None
    onnx_files = _ordered_onnx_candidates(model_dir)
    tokens = model_dir / "tokens.txt"
    if not onnx_files or not tokens.is_file():
        return None
    if (model_dir / "voices.bin").is_file():
        return "kokoro"
    return "vits"


def resolve_model_files(model_dir: Path) -> dict[str, object] | None:
    """Inspect a local sherpa-onnx model directory and return paths for OfflineTtsConfig."""
    arch = detect_model_arch(model_dir)
    if arch is None:
        return None

    onnx_candidates = _ordered_onnx_candidates(model_dir)
    if not onnx_candidates:
        return None
    preferred_onnx = onnx_candidates[0]

    tokens = model_dir / "tokens.txt"
    dict_dir = model_dir / "dict"
    data_dir = model_dir / "espeak-ng-data"
    fsts = sorted(model_dir.glob("*.fst"))

    if arch == "kokoro":
        lexicons = sorted(model_dir.glob("lexicon*.txt"))
        lexicon_str = ",".join(str(p) for p in lexicons)
        return {
            "arch": "kokoro",
            "model": str(preferred_onnx),
            "model_candidates": [str(p) for p in onnx_candidates],
            "voices": str(model_dir / "voices.bin"),
            "tokens": str(tokens),
            "data_dir": str(data_dir) if data_dir.is_dir() else "",
            "dict_dir": str(dict_dir) if dict_dir.is_dir() else "",
            "lexicon": lexicon_str,
            "rule_fsts": ",".join(str(p) for p in fsts),
        }

    lexicon = model_dir / "lexicon.txt"
    return {
        "arch": "vits",
        "model": str(preferred_onnx),
        "model_candidates": [str(p) for p in onnx_candidates],
        "tokens": str(tokens),
        "lexicon": str(lexicon) if lexicon.is_file() else "",
        "data_dir": str(data_dir) if data_dir.is_dir() else "",
        "dict_dir": str(dict_dir) if dict_dir.is_dir() else "",
        "rule_fsts": ",".join(str(p) for p in fsts),
    }


class SherpaModelManager:
    """Manages built-in and user-supplied sherpa-onnx models under models/tts/."""

    def __init__(self, models_root: Path | str) -> None:
        self.models_root = Path(models_root)
        self.models_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.download_state = DownloadState()
        self._download_thread: threading.Thread | None = None

    def list_models(self) -> list[SherpaModelSpec]:
        """Return all built-in models (with install status) plus any user-added models."""
        results: list[SherpaModelSpec] = []
        known_ids: set[str] = set()

        for base in BUILTIN_SHERPA_MODELS:
            known_ids.add(base.id)
            local_dir = self.models_root / base.id
            installed = detect_model_arch(local_dir) is not None
            results.append(
                SherpaModelSpec(
                    id=base.id,
                    name=base.name,
                    archive=base.archive,
                    arch=base.arch,
                    description=base.description,
                    size_hint=base.size_hint,
                    default_sid=base.default_sid,
                    max_sid=base.max_sid,
                    builtin=True,
                    installed=installed,
                    local_dir=local_dir if installed else None,
                )
            )

        # Auto-scan custom user-dropped models in models/tts/
        if self.models_root.is_dir():
            for child in sorted(self.models_root.iterdir()):
                if not child.is_dir() or child.name in known_ids or child.name.startswith("."):
                    continue
                arch = detect_model_arch(child)
                if arch is not None:
                    results.append(
                        SherpaModelSpec(
                            id=child.name,
                            name=f"{child.name} (自定义模型)",
                            archive="",
                            arch=arch,
                            description=f"用户本地放入的 {arch.upper()} 模型",
                            size_hint="本地",
                            default_sid=0,
                            max_sid=200,
                            builtin=False,
                            installed=True,
                            local_dir=child,
                        )
                    )

        return results

    def get_model(self, model_id: str) -> SherpaModelSpec | None:
        for m in self.list_models():
            if m.id == model_id:
                return m
        return None

    def first_installed_model(self) -> SherpaModelSpec | None:
        for m in self.list_models():
            if m.installed:
                return m
        return None

    def start_download(
        self,
        model_id: str,
        mirror_prefix: str = "",
        on_complete: Callable[[str, bool, str], None] | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            if self.download_state.active:
                return False, f"正在下载 {self.download_state.model_id}，请稍候..."

        spec = self.get_model(model_id)
        if spec is None or not spec.archive:
            return False, f"未找到可下载的模型: {model_id}"

        url = build_download_url(spec.archive, mirror_prefix)
        with self._lock:
            self.download_state = DownloadState(
                active=True,
                model_id=model_id,
                stage="downloading",
                message=f"正在连接下载 {spec.id}...",
            )

        def _worker() -> None:
            tmp_archive = self.models_root / f".{spec.archive}.part"
            try:
                self.models_root.mkdir(parents=True, exist_ok=True)
                with httpx.Client(follow_redirects=True, timeout=60.0) as client:
                    with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        total = int(resp.headers.get("content-length", "0") or "0")
                        downloaded = 0
                        with self._lock:
                            self.download_state.total_bytes = total
                            self.download_state.message = f"正在下载 {spec.archive}..."

                        with tmp_archive.open("wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 128):
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                downloaded += len(chunk)
                                with self._lock:
                                    self.download_state.downloaded_bytes = downloaded

                        if total > 0 and downloaded < total:
                            raise RuntimeError(
                                f"下载中断不完整 ({downloaded}/{total} 字节)，请重试或切换镜像"
                            )

                with self._lock:
                    self.download_state.stage = "extracting"
                    self.download_state.message = f"下载完成，正在解压 {spec.archive}..."

                self._extract_tar_bz2(tmp_archive, spec.id)
                tmp_archive.unlink(missing_ok=True)

                with self._lock:
                    self.download_state.active = False
                    self.download_state.stage = "done"
                    self.download_state.message = f"已成功安装 {spec.id}！"
                    self.download_state.error = ""

                if on_complete:
                    on_complete(model_id, True, f"模型 {spec.id} 安装完成")
            except Exception as exc:
                tmp_archive.unlink(missing_ok=True)
                err_msg = str(exc)
                with self._lock:
                    self.download_state.active = False
                    self.download_state.stage = "error"
                    self.download_state.error = err_msg
                    self.download_state.message = f"下载失败: {err_msg}"
                if on_complete:
                    on_complete(model_id, False, err_msg)

        self._download_thread = threading.Thread(
            target=_worker, name=f"sherpa-dl-{model_id}", daemon=True
        )
        self._download_thread.start()
        return True, f"开始下载 {spec.id}..."

    def _extract_tar_bz2(self, archive_path: Path, expected_id: str) -> None:
        target_dir = self.models_root / expected_id
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)

        with tarfile.open(archive_path, "r:bz2") as tf:
            # Safe extraction preventing path traversal
            root_resolved = self.models_root.resolve()
            members = tf.getmembers()
            for member in members:
                dest = (self.models_root / member.name).resolve()
                if not str(dest).startswith(str(root_resolved)):
                    raise ValueError(f"Unsafe archive path: {member.name}")
            tf.extractall(path=self.models_root, members=members)

        # Verify directory exists; if archive extracted under a different top-level folder, normalize
        if detect_model_arch(target_dir) is None:
            raise RuntimeError(f"解压完成但未在 {target_dir} 中检测到有效的 ONNX 模型文件")

    def delete_model(self, model_id: str) -> tuple[bool, str]:
        with self._lock:
            if self.download_state.active and self.download_state.model_id == model_id:
                return False, "该模型正在下载中，请稍后再试"
        target_dir = self.models_root / model_id
        if not target_dir.is_dir():
            return False, "该模型未安装"
        try:
            shutil.rmtree(target_dir)
            return True, f"已删除模型 {model_id}"
        except OSError as exc:
            return False, f"删除失败: {exc}"
