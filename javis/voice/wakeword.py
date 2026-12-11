"""唤醒词：

- openwakeword：本地神经网络唤醒词，自带 "hey jarvis" 预训练模型（英文发音，约 1MB，CPU 占用极低，推荐）
- keyword      ：VAD 截取短句 → STT → 匹配关键词（支持中文"贾维斯"，且"贾维斯，今天天气怎么样"一句话即可直接提问）
- none         ：不监听唤醒词，只用菜单栏「按下说话」
"""
from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np

from .audio import FRAME_MS, VAD
from .stt import STT

log = logging.getLogger(__name__)

OWW_CHUNK = 1280  # 80ms @16k，openWakeWord 推荐的输入长度


@dataclass
class WakeEvent:
    text_after: str = ""  # 关键词唤醒时，唤醒词后面紧跟的话（可直接当作第一句指令）


class WakeWord(ABC):
    @abstractmethod
    def process(self, frame: bytes) -> WakeEvent | None: ...

    def reset(self) -> None:
        pass


def ensure_oww_model(model: str) -> None:
    import os

    import openwakeword
    from openwakeword import utils

    info = openwakeword.MODELS.get(model)
    if info and not os.path.exists(info["model_path"].replace(".tflite", ".onnx")):
        log.info("下载 openWakeWord 模型：%s", model)
        utils.download_models(model_names=[model])


class OpenWakeWord(WakeWord):
    def __init__(self, model: str = "hey_jarvis", threshold: float = 0.5):
        from openwakeword.model import Model

        ensure_oww_model(model)
        self.model = Model(wakeword_models=[model], inference_framework="onnx")
        self.threshold = threshold
        self._buf = b""

    def score(self, chunk: bytes) -> float:
        scores = self.model.predict(np.frombuffer(chunk, np.int16))
        return max(scores.values(), default=0.0)

    def process(self, frame: bytes) -> WakeEvent | None:
        self._buf += frame
        hit = False
        while len(self._buf) >= OWW_CHUNK * 2:
            chunk, self._buf = self._buf[:OWW_CHUNK * 2], self._buf[OWW_CHUNK * 2:]
            hit = self.score(chunk) >= self.threshold or hit
        if hit:
            self.reset()
            return WakeEvent()
        return None

    def reset(self) -> None:
        self.model.reset()
        self._buf = b""


def _norm(text: str) -> str:
    return re.sub(r"[\s,，。.!！?？、:：;；\"'“”‘’]+", "", text.lower())


class KeywordWake(WakeWord):
    """把短句送去识别，命中关键词即唤醒。适合中文唤醒词，代价是每句话都要跑一次本地识别。"""

    def __init__(self, stt: STT, keywords: list[str], max_seconds: float = 6.0):
        self.stt, self.vad = stt, VAD()
        self.keywords = [_norm(k) for k in keywords if k.strip()]
        self.max_frames = int(max_seconds * 1000 / FRAME_MS)
        self._frames: list[bytes] = []
        self._silence = 0

    def process(self, frame: bytes) -> WakeEvent | None:
        speech = self.vad.is_speech(frame)
        if speech or self._frames:
            self._frames.append(frame)
        self._silence = 0 if speech else self._silence + 1
        ended = self._frames and (self._silence * FRAME_MS >= 600 or len(self._frames) >= self.max_frames)
        if not ended:
            return None
        pcm, self._frames, self._silence = b"".join(self._frames), [], 0
        if len(pcm) < 16000 * 2 * 0.3:  # 短于 0.3 秒视为噪声
            return None
        text = self.stt.transcribe(pcm)
        normalized = _norm(text)
        for kw in self.keywords:
            if kw and kw in normalized:
                # 取原文中关键词之后的内容作为第一句指令
                raw_after = re.split("|".join(re.escape(k) for k in self.keywords), text.lower(), maxsplit=1)
                after = raw_after[1].strip(" ,，。.!！?？、") if len(raw_after) > 1 else ""
                return WakeEvent(after)
        return None


def create_wakeword(cfg: dict, stt_factory) -> WakeWord | None:
    kind = cfg.get("wake_word", "openwakeword")
    if kind == "openwakeword":
        return OpenWakeWord(cfg.get("wake_model", "hey_jarvis"), float(cfg.get("wake_threshold", 0.5)))
    if kind == "keyword":
        return KeywordWake(stt_factory(), cfg.get("keywords", ["贾维斯", "jarvis", "javis"]))
    if kind == "none":
        return None
    raise ValueError(f"未知的 wake_word：{kind}")
