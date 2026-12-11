"""语音合成（TTS），可插拔：

- say           ：macOS 自带（本地、隐私、零依赖，默认）
- edge          ：微软 Edge 在线神经语音（免费、自然，需联网；文本会发送到微软服务）
                  中文推荐 zh-CN-YunxiNeural / zh-CN-YunjianNeural，英式管家感可用 en-GB-RyanNeural
- elevenlabs    ：ElevenLabs（云端，音色最接近电影质感，需要 ELEVENLABS_API_KEY）
- openai_compat ：任何 /audio/speech 接口
所有在线方案失败时自动退回 say。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path

from ..net import urlopen

log = logging.getLogger(__name__)


def clean_for_speech(text: str, max_chars: int = 400) -> str:
    """去掉 Markdown、代码与链接，截断到句子边界，便于朗读。"""
    t = re.sub(r"```.*?```", "（代码略）", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "（链接）", t)
    t = re.sub(r"^\s*(#{1,6}|[-*+]|\d+\.)\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~|>#]+", "", t)
    t = re.sub(r"\s*\n\s*", "，", t.strip())
    t = re.sub(r"，{2,}", "，", t)
    if len(t) > max_chars:
        cut = max(t.rfind(p, 0, max_chars) for p in "。！？.!?")
        t = t[: cut + 1 if cut > max_chars // 2 else max_chars] + " 详细内容我发到通知里了。"
    return t


class TTS(ABC):
    name = "base"

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    @abstractmethod
    def _command(self, text: str) -> list[str]:
        """返回播放命令（可能先合成音频文件）。"""

    def speak(self, text: str, block: bool = True) -> None:
        text = text.strip()
        if not text:
            return
        self.stop()
        cmd = self._command(text)
        with self._lock:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc = self._proc
        if block:
            proc.wait()

    def stop(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
            self._proc = None

    @property
    def speaking(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)


class SayTTS(TTS):
    name = "say"

    def __init__(self, voice: str = "", rate: int = 0):
        super().__init__()
        self.voice, self.rate = voice, rate

    def _command(self, text: str) -> list[str]:
        cmd = ["say"]
        if self.voice:
            cmd += ["-v", self.voice]
        if self.rate:
            cmd += ["-r", str(self.rate)]
        return cmd + [text]


class _FileTTS(TTS):
    """先合成到 mp3 再用 afplay 播放；失败时退回 say。"""

    def __init__(self, fallback: SayTTS):
        super().__init__()
        self.fallback = fallback
        self.tmp = Path(tempfile.gettempdir()) / f"javis-tts-{os.getpid()}.mp3"

    @abstractmethod
    def synthesize(self, text: str, path: Path) -> None: ...

    def _command(self, text: str) -> list[str]:
        try:
            self.synthesize(text, self.tmp)
            return ["afplay", str(self.tmp)]
        except Exception as e:  # noqa: BLE001
            log.warning("%s 合成失败，改用系统 say：%s", self.name, e)
            return self.fallback._command(text)


class EdgeTTS(_FileTTS):
    name = "edge"

    def __init__(self, voice: str, rate: str, fallback: SayTTS):
        super().__init__(fallback)
        import edge_tts  # noqa: F401

        self.voice, self.rate = voice or "zh-CN-YunxiNeural", rate or "+0%"

    def synthesize(self, text: str, path: Path) -> None:
        import edge_tts

        edge_tts.Communicate(text, self.voice, rate=self.rate).save_sync(str(path))


class ElevenLabsTTS(_FileTTS):
    name = "elevenlabs"

    def __init__(self, voice_id: str, model: str, fallback: SayTTS):
        super().__init__(fallback)
        self.voice_id, self.model = voice_id, model or "eleven_multilingual_v2"
        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not (self.key and self.voice_id):
            raise RuntimeError("ElevenLabs 需要 ELEVENLABS_API_KEY 环境变量和 tts_voice（voice_id）")

    def synthesize(self, text: str, path: Path) -> None:
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}",
            data=json.dumps({"text": text, "model_id": self.model}).encode(), method="POST",
            headers={"xi-api-key": self.key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
        with urlopen(req, timeout=60) as r:
            path.write_bytes(r.read())


class OpenAICompatTTS(_FileTTS):
    name = "openai_compat"

    def __init__(self, base_url: str, model: str, voice: str, api_key_env: str, fallback: SayTTS):
        super().__init__(fallback)
        self.url = base_url.rstrip("/") + "/audio/speech"
        self.model, self.voice = model or "tts-1", voice or "alloy"
        self.key = os.environ.get(api_key_env or "OPENAI_API_KEY", "")

    def synthesize(self, text: str, path: Path) -> None:
        req = urllib.request.Request(
            self.url, data=json.dumps({"model": self.model, "input": text, "voice": self.voice}).encode(),
            method="POST", headers={"Content-Type": "application/json",
                                    **({"Authorization": f"Bearer {self.key}"} if self.key else {})})
        with urlopen(req, timeout=60) as r:
            path.write_bytes(r.read())


def create_tts(cfg: dict) -> TTS:
    say = SayTTS(cfg.get("say_voice", ""), int(cfg.get("say_rate", 0)))
    kind = cfg.get("tts", "say")
    try:
        if kind == "edge":
            return EdgeTTS(cfg.get("tts_voice", ""), cfg.get("tts_rate", ""), say)
        if kind == "elevenlabs":
            return ElevenLabsTTS(cfg.get("tts_voice", ""), cfg.get("tts_model", ""), say)
        if kind == "openai_compat":
            return OpenAICompatTTS(cfg.get("tts_base_url", "https://api.openai.com/v1"), cfg.get("tts_model", ""),
                                   cfg.get("tts_voice", ""), cfg.get("tts_api_key_env", ""), say)
    except Exception as e:  # noqa: BLE001
        log.warning("TTS %s 不可用（%s），改用系统 say", kind, e)
    return say
