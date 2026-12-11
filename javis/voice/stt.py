"""语音识别（STT），可插拔：

- sensevoice     ：sherpa-onnx + SenseVoice（本地，中英日韩粤，速度快，推荐；`javis voice-setup` 下载 166MB 模型）
- mlx_whisper    ：Apple Silicon 上的 Whisper（本地，pip install mlx-whisper，首次使用自动下载模型）
- faster_whisper ：CTranslate2 版 Whisper（本地，pip install faster-whisper）
- openai_compat  ：任何 /audio/transcriptions 接口（OpenAI、Groq、硅基流动等，云端）
"""
from __future__ import annotations

import io
import json
import os
import tarfile
import urllib.request
import uuid
from abc import ABC, abstractmethod
from pathlib import Path

from ..net import download, urlopen
from .audio import SAMPLE_RATE, pcm_to_float, write_wav

SENSEVOICE_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
                  "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2")
SENSEVOICE_SIZE_MB = 166


class STT(ABC):
    name = "base"

    @abstractmethod
    def transcribe(self, pcm: bytes) -> str: ...


def find_sensevoice(model_dir: Path) -> tuple[Path, Path] | None:
    if not model_dir.exists():
        return None
    models = sorted(model_dir.rglob("model.int8.onnx")) or sorted(model_dir.rglob("model.onnx"))
    tokens = sorted(model_dir.rglob("tokens.txt"))
    return (models[0], tokens[0]) if models and tokens else None


def download_sensevoice(model_dir: Path, progress=print) -> Path:
    model_dir.mkdir(parents=True, exist_ok=True)
    archive = model_dir / "sensevoice.tar.bz2"
    progress(f"下载 SenseVoice 模型（约 {SENSEVOICE_SIZE_MB} MB）：{SENSEVOICE_URL}")
    download(SENSEVOICE_URL, archive, timeout=120)
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(model_dir, filter="data")
    archive.unlink()
    return model_dir


class SenseVoiceSTT(STT):
    name = "sensevoice"

    def __init__(self, model_dir: Path, language: str = "auto", num_threads: int = 2):
        import sherpa_onnx

        found = find_sensevoice(model_dir)
        if not found:
            raise RuntimeError(f"未找到 SenseVoice 模型（{model_dir}），请先运行：python -m javis voice-setup")
        model, tokens = found
        self.rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model), tokens=str(tokens), num_threads=num_threads,
            language="" if language == "auto" else language, use_itn=True)

    def transcribe(self, pcm: bytes) -> str:
        stream = self.rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, pcm_to_float(pcm))
        self.rec.decode_stream(stream)
        return stream.result.text.strip()


class MLXWhisperSTT(STT):
    name = "mlx_whisper"

    def __init__(self, model: str = "mlx-community/whisper-large-v3-turbo", language: str = "zh"):
        import mlx_whisper  # noqa: F401

        self.model, self.language = model or "mlx-community/whisper-large-v3-turbo", language

    def transcribe(self, pcm: bytes) -> str:
        import mlx_whisper

        out = mlx_whisper.transcribe(pcm_to_float(pcm), path_or_hf_repo=self.model,
                                     language=None if self.language == "auto" else self.language,
                                     initial_prompt="以下是普通话的句子。" if self.language == "zh" else None)
        return str(out.get("text", "")).strip()


class FasterWhisperSTT(STT):
    name = "faster_whisper"

    def __init__(self, model: str = "small", language: str = "zh"):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model or "small", device="cpu", compute_type="int8")
        self.language = None if language == "auto" else language

    def transcribe(self, pcm: bytes) -> str:
        segments, _ = self.model.transcribe(pcm_to_float(pcm), language=self.language, vad_filter=True)
        return "".join(s.text for s in segments).strip()


class OpenAICompatSTT(STT):
    name = "openai_compat"

    def __init__(self, base_url: str, model: str, api_key_env: str = "OPENAI_API_KEY", language: str = "zh"):
        self.url = base_url.rstrip("/") + "/audio/transcriptions"
        self.model, self.language = model, language
        self.api_key = os.environ.get(api_key_env, "")

    def transcribe(self, pcm: bytes) -> str:
        buf = io.BytesIO()
        import wave

        with wave.open(buf, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(SAMPLE_RATE), w.writeframes(pcm)
        boundary = uuid.uuid4().hex
        fields = {"model": self.model, **({"language": self.language} if self.language != "auto" else {})}
        body = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, v in fields.items())
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                 "Content-Type: audio/wav\r\n\r\n").encode() + buf.getvalue() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})})
        with urlopen(req, timeout=60) as r:
            return str(json.loads(r.read()).get("text", "")).strip()


def create_stt(cfg: dict, data_dir: Path) -> STT:
    kind = cfg.get("stt", "sensevoice")
    lang = cfg.get("language", "auto" if kind == "sensevoice" else "zh")
    if kind == "sensevoice":
        return SenseVoiceSTT(data_dir / "models" / "sensevoice", lang)
    if kind == "mlx_whisper":
        return MLXWhisperSTT(cfg.get("stt_model", ""), lang)
    if kind == "faster_whisper":
        return FasterWhisperSTT(cfg.get("stt_model", ""), lang)
    if kind == "openai_compat":
        return OpenAICompatSTT(cfg.get("stt_base_url", "https://api.openai.com/v1"),
                               cfg.get("stt_model", "whisper-1"), cfg.get("stt_api_key_env", "OPENAI_API_KEY"), lang)
    raise ValueError(f"未知的 stt：{kind}")


def save_debug_wav(pcm: bytes, data_dir: Path) -> Path:
    d = data_dir / "voice"
    d.mkdir(parents=True, exist_ok=True)
    return write_wav(d / "last_utterance.wav", pcm)
