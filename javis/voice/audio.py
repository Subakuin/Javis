"""麦克风采集与语音端点检测（VAD）。依赖：sounddevice、numpy；webrtcvad 可选（没有则用能量阈值）。"""
from __future__ import annotations

import queue
import threading
import wave
from collections import deque
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 480


class Microphone:
    def __init__(self, device: int | str | None = None):
        import sounddevice as sd

        self.q: queue.Queue[bytes] = queue.Queue(maxsize=2000)
        self.muted = False  # 播报时屏蔽输入，避免把自己的声音当成用户说话
        self.stream = sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                        blocksize=FRAME_SAMPLES, device=device, callback=self._callback)

    def _callback(self, indata, frames, time_info, status) -> None:
        if not self.muted:
            try:
                self.q.put_nowait(bytes(indata))
            except queue.Full:
                pass

    def start(self) -> "Microphone":
        self.stream.start()
        return self

    def close(self) -> None:
        self.stream.stop()
        self.stream.close()

    def drain(self) -> None:
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def frames(self, stop: threading.Event | None = None) -> Iterator[bytes]:
        while not (stop and stop.is_set()):
            try:
                yield self.q.get(timeout=0.5)
            except queue.Empty:
                continue


class VAD:
    def __init__(self, aggressiveness: int = 2, energy_threshold: float = 500.0):
        try:
            import webrtcvad

            self._vad = webrtcvad.Vad(aggressiveness)
        except ImportError:
            self._vad = None
        self.energy_threshold = energy_threshold

    def is_speech(self, frame: bytes) -> bool:
        if self._vad is not None and len(frame) == FRAME_SAMPLES * 2:
            return self._vad.is_speech(frame, SAMPLE_RATE)
        samples = np.frombuffer(frame, np.int16).astype(np.float32)
        return bool(samples.size) and float(np.sqrt(np.mean(samples ** 2))) > self.energy_threshold


def record_utterance(frames: Iterable[bytes], vad: VAD, *, start_timeout: float = 6.0, silence_ms: int = 900,
                     max_seconds: float = 20.0, preroll_ms: int = 300, min_speech_ms: int = 90) -> bytes | None:
    """从帧流里截取一句话：等待开口（超时返回 None）→ 收音 → 连续静音 silence_ms 后结束。"""
    pre: deque[bytes] = deque(maxlen=max(1, preroll_ms // FRAME_MS))
    voiced: list[bytes] = []
    started, run, silence, elapsed = False, 0, 0, 0
    for frame in frames:
        elapsed += FRAME_MS
        speech = vad.is_speech(frame)
        if not started:
            pre.append(frame)
            run = run + FRAME_MS if speech else 0
            if run >= min_speech_ms:
                started = True
                voiced.extend(pre)
            elif elapsed >= start_timeout * 1000:
                return None
            continue
        voiced.append(frame)
        silence = 0 if speech else silence + FRAME_MS
        if silence >= silence_ms or len(voiced) * FRAME_MS >= max_seconds * 1000:
            break
    return b"".join(voiced) if started else None


def pcm_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0


def write_wav(path: Path, pcm: bytes) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return path


def read_wav(path: Path) -> bytes:
    """读取 16k/16bit/单声道 WAV（测试与离线识别用）。"""
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (SAMPLE_RATE, 2, 1):
            raise ValueError("需要 16kHz / 16bit / 单声道 WAV（可用 afconvert -f WAVE -d LEI16@16000 -c 1 转换）")
        return w.readframes(w.getnframes())


def split_frames(pcm: bytes) -> list[bytes]:
    step = FRAME_SAMPLES * 2
    return [pcm[i:i + step] for i in range(0, len(pcm) - step + 1, step)]
