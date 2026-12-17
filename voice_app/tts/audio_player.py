"""Lightweight low-latency audio playback (WAV/MP3/OGG) with instant stop/interrupt."""

from __future__ import annotations

import array
import io
import sys
import threading
import time
from pathlib import Path

try:
    import miniaudio  # type: ignore
except ImportError:
    miniaudio = None  # type: ignore

if sys.platform == "win32":
    import winsound
else:
    winsound = None  # type: ignore


def _scale_pcm16(raw_bytes: bytes, volume: float) -> bytes:
    vol = max(0.0, min(1.0, float(volume)))
    if vol >= 0.99:
        return raw_bytes
    samples = array.array("h")
    samples.frombytes(raw_bytes)
    for i in range(len(samples)):
        samples[i] = int(samples[i] * vol)
    return samples.tobytes()


class AudioPlayer:
    """Thread-safe interruptible audio player for memory bytes or local files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_device: object | None = None

    def stop(self) -> None:
        with self._lock:
            dev = self._active_device
            self._active_device = None
        if dev is not None:
            try:
                dev.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

    def play_bytes(
        self,
        audio_bytes: bytes,
        volume: float = 0.9,
        stop_event: threading.Event | None = None,
    ) -> bool:
        if not audio_bytes:
            return False
        if stop_event and stop_event.is_set():
            return False

        if miniaudio is not None:
            return self._play_with_miniaudio(audio_bytes, volume, stop_event)

        # Fallback on Windows for raw WAV bytes
        if winsound is not None and audio_bytes[:4] == b"RIFF":
            return self._play_wav_winsound(audio_bytes, stop_event)

        return False

    def play_file(
        self,
        file_path: Path | str,
        volume: float = 0.9,
        stop_event: threading.Event | None = None,
    ) -> bool:
        path = Path(file_path)
        if not path.is_file():
            return False
        try:
            data = path.read_bytes()
        except OSError:
            return False
        return self.play_bytes(data, volume=volume, stop_event=stop_event)

    def _play_with_miniaudio(
        self,
        audio_bytes: bytes,
        volume: float,
        stop_event: threading.Event | None,
    ) -> bool:
        try:
            decoded = miniaudio.decode(
                audio_bytes,
                output_format=miniaudio.SampleFormat.SIGNED16,
            )
        except Exception:
            return False

        pcm_bytes = _scale_pcm16(bytes(decoded.samples), volume)
        sample_rate = decoded.sample_rate
        nchannels = decoded.nchannels
        frame_bytes = nchannels * 2
        total_frames = len(pcm_bytes) // frame_bytes
        if total_frames <= 0:
            return False

        done_event = threading.Event()
        cursor = 0

        def stream_generator():
            nonlocal cursor
            required_frames = yield b""
            while cursor < len(pcm_bytes):
                if stop_event and stop_event.is_set():
                    break
                chunk_bytes = required_frames * frame_bytes
                chunk = pcm_bytes[cursor : cursor + chunk_bytes]
                cursor += len(chunk)
                if not chunk:
                    break
                required_frames = yield chunk
            done_event.set()

        gen = stream_generator()
        next(gen)

        device = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=nchannels,
            sample_rate=sample_rate,
        )
        with self._lock:
            self._active_device = device

        try:
            device.start(gen)
            est_sec = total_frames / float(sample_rate) + 1.5
            deadline = time.monotonic() + est_sec
            while not done_event.is_set() and time.monotonic() < deadline:
                if stop_event and stop_event.is_set():
                    break
                time.sleep(0.03)
            # Small tail buffer drain if not interrupted
            if not (stop_event and stop_event.is_set()):
                time.sleep(0.08)
            return True
        except Exception:
            return False
        finally:
            with self._lock:
                if self._active_device is device:
                    self._active_device = None
            try:
                device.close()
            except Exception:
                pass

    def _play_wav_winsound(
        self,
        wav_bytes: bytes,
        stop_event: threading.Event | None,
    ) -> bool:
        try:
            # Parse duration from WAV header if possible, else play synchronously
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
            # Estimate duration from RIFF/WAVE fmt + data chunk
            duration = _estimate_wav_duration(wav_bytes)
            deadline = time.monotonic() + duration
            while time.monotonic() < deadline:
                if stop_event and stop_event.is_set():
                    winsound.PlaySound(None, winsound.SND_PURGE)
                    return False
                time.sleep(0.03)
            return True
        except Exception:
            return False


def _estimate_wav_duration(wav_bytes: bytes) -> float:
    try:
        import wave

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return frames / float(rate) + 0.05
    except Exception:
        pass
    return 1.5
