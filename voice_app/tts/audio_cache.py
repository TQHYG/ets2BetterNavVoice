"""Unified local audio cache (.wav) keyed by engine+model+voice+rate+text hash."""

from __future__ import annotations

import hashlib
import io
import threading
import wave
from pathlib import Path

try:
    import miniaudio  # type: ignore
except ImportError:
    miniaudio = None  # type: ignore


def _encode_pcm16_wav(pcm_bytes: bytes, sample_rate: int, nchannels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(nchannels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def normalize_to_wav(audio_bytes: bytes) -> bytes | None:
    """Ensure audio bytes are in standard RIFF WAV format when possible."""
    if not audio_bytes:
        return None
    if audio_bytes[:4] == b"RIFF":
        return audio_bytes
    if miniaudio is not None:
        try:
            decoded = miniaudio.decode(
                audio_bytes,
                output_format=miniaudio.SampleFormat.SIGNED16,
            )
            return _encode_pcm16_wav(
                bytes(decoded.samples),
                sample_rate=decoded.sample_rate,
                nchannels=decoded.nchannels,
            )
        except Exception:
            return None
    return None


class AudioCache:
    """Thread-safe disk cache storing synthesized navigation phrases as .wav files."""

    def __init__(
        self,
        cache_dir: Path | str,
        enabled: bool = True,
        max_entries: int = 500,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.enabled = enabled
        self.max_entries = max(50, int(max_entries))
        self._lock = threading.Lock()
        if self.enabled:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def make_key(
        engine: str,
        model: str,
        voice: str,
        rate: float,
        text: str,
    ) -> str:
        raw = f"{engine}|{model}|{voice}|{rate:.2f}|{text.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def _entry_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.wav"

    def _fallback_raw_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.bin"

    def get(
        self,
        engine: str,
        model: str,
        voice: str,
        rate: float,
        text: str,
    ) -> bytes | None:
        if not self.enabled:
            return None
        key = self.make_key(engine, model, voice, rate, text)
        with self._lock:
            for p in (self._entry_path(key), self._fallback_raw_path(key)):
                if p.is_file():
                    try:
                        p.touch(exist_ok=True)
                        return p.read_bytes()
                    except OSError:
                        return None
        return None

    def put(
        self,
        engine: str,
        model: str,
        voice: str,
        rate: float,
        text: str,
        audio_bytes: bytes,
    ) -> Path | None:
        if not self.enabled or not audio_bytes:
            return None
        key = self.make_key(engine, model, voice, rate, text)
        wav_bytes = normalize_to_wav(audio_bytes)
        target = self._entry_path(key) if wav_bytes is not None else self._fallback_raw_path(key)
        payload = wav_bytes if wav_bytes is not None else audio_bytes

        with self._lock:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(payload)
                tmp.replace(target)
                self._prune_if_needed()
                return target
            except OSError:
                return None

    def _prune_if_needed(self) -> None:
        try:
            files = [
                p
                for p in self.cache_dir.iterdir()
                if p.is_file() and p.suffix in (".wav", ".bin")
            ]
            if len(files) <= self.max_entries:
                return
            files.sort(key=lambda p: p.stat().st_mtime)
            excess = len(files) - int(self.max_entries * 0.85)
            for old in files[: max(1, excess)]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def stats(self) -> tuple[int, float]:
        """Return (entry_count, total_size_mb)."""
        if not self.cache_dir.is_dir():
            return 0, 0.0
        count = 0
        total_bytes = 0
        try:
            for p in self.cache_dir.iterdir():
                if p.is_file() and p.suffix in (".wav", ".bin"):
                    count += 1
                    total_bytes += p.stat().st_size
        except OSError:
            pass
        return count, round(total_bytes / (1024 * 1024), 2)

    def clear(self) -> int:
        removed = 0
        if not self.cache_dir.is_dir():
            return 0
        with self._lock:
            try:
                for p in self.cache_dir.iterdir():
                    if p.is_file() and p.suffix in (".wav", ".bin", ".tmp"):
                        p.unlink(missing_ok=True)
                        removed += 1
            except OSError:
                pass
        return removed
