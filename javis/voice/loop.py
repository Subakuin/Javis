"""语音交互主循环：唤醒 → 提示音 → 收音 → 识别 → Agent → 播报 → 追问窗口（免唤醒继续说）。"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .audio import VAD, Microphone, record_utterance
from .stt import STT, create_stt, find_sensevoice, save_debug_wav
from .tts import TTS, clean_for_speech
from .wakeword import create_wakeword

log = logging.getLogger(__name__)

CHIME_START = "/System/Library/Sounds/Tink.aiff"
CHIME_END = "/System/Library/Sounds/Bottle.aiff"


def chime(path: str) -> None:
    if Path(path).exists():
        subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class VoiceLoop:
    def __init__(self, cfg: dict, data_dir: Path, ask: Callable[[str], str], tts: TTS,
                 on_long_reply: Callable[[str], None] | None = None):
        self.cfg, self.data_dir = cfg, data_dir
        self.ask = ask  # text -> reply（由 App 绑定到 Assistant.chat(channel="voice")）
        self.tts = tts
        self.on_long_reply = on_long_reply
        self.follow_up = float(cfg.get("follow_up_seconds", 6))
        self.vad = VAD(int(cfg.get("vad_aggressiveness", 2)))
        self._stt: STT | None = None
        self._stop = threading.Event()
        self._ptt = threading.Event()
        self._thread: threading.Thread | None = None
        self.mic: Microphone | None = None
        self.status = "stopped"
        self.error = ""

    @property
    def stt(self) -> STT:
        if self._stt is None:
            self._stt = create_stt(self.cfg, self.data_dir)
        return self._stt

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---- 生命周期 ------------------------------------------------------------------
    def preflight(self) -> None:
        """启动前检查依赖与模型，缺什么直接抛出 RuntimeError（菜单栏/CLI 据此提示用户）。"""
        import importlib.util

        need = ["numpy", "sounddevice"]
        if self.cfg.get("wake_word", "openwakeword") == "openwakeword":
            need.append("openwakeword")
        kind = self.cfg.get("stt", "sensevoice")
        need += {"sensevoice": ["sherpa_onnx"], "mlx_whisper": ["mlx_whisper"],
                 "faster_whisper": ["faster_whisper"]}.get(kind, [])
        missing = [m for m in need if importlib.util.find_spec(m) is None]
        if missing:
            raise RuntimeError(f"缺少语音依赖：{'、'.join(missing)}（pip install -r requirements-voice.txt）")
        if kind == "sensevoice" and not find_sensevoice(self.data_dir / "models" / "sensevoice"):
            raise RuntimeError("SenseVoice 识别模型还没下载：python -m javis voice-setup")
        import sounddevice as sd

        try:
            sd.query_devices(self.cfg.get("input_device"), kind="input")
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("没有找到可用的麦克风（Mac mini 等台式机没有内置麦克风）：请连接 USB 麦克风、"
                               "带麦耳机或 AirPods，或在 [voice] input_device 里指定设备") from e

    def start(self) -> None:
        if self.running:
            return
        self.preflight()
        self.error = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._guarded_run, daemon=True, name="javis-voice")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.tts.stop()
        if self._thread:
            self._thread.join(timeout=3)

    def _guarded_run(self) -> None:
        try:
            self.run_forever()
        except Exception as e:  # noqa: BLE001
            log.exception("语音循环异常退出")
            self.status, self.error = "error", str(e)

    def run_forever(self) -> None:
        wake = create_wakeword(self.cfg, lambda: self.stt)
        _ = self.stt  # 预加载识别模型，避免第一次唤醒时卡顿
        self.mic = Microphone(self.cfg.get("input_device")).start()
        self.status = "listening"
        log.info("语音已就绪：%s", "说「Hey Jarvis」唤醒" if self.cfg.get("wake_word", "openwakeword") == "openwakeword"
                 else "说出唤醒词" if wake else "使用「按下说话」")
        try:
            for frame in self.mic.frames(self._stop):
                if self._ptt.is_set():
                    self._ptt.clear()
                    self._interaction()
                    if wake:
                        wake.reset()
                    continue
                if wake and (event := wake.process(frame)):
                    log.info("已唤醒")
                    self._interaction(first_text=event.text_after)
                    wake.reset()
        finally:
            self.mic.close()
            self.mic = None
            self.status = "stopped"

    def push_to_talk(self) -> None:
        """不用唤醒词，直接说一句。语音循环在跑就交给它，否则临时开一次麦克风。"""
        if self.running:
            self._ptt.set()
            return
        self.preflight()
        threading.Thread(target=self._one_shot, daemon=True).start()

    def _one_shot(self) -> None:
        self.mic = Microphone(self.cfg.get("input_device")).start()
        try:
            self._interaction()
        finally:
            self.mic.close()
            self.mic = None

    # ---- 一次交互 ------------------------------------------------------------------
    def _interaction(self, first_text: str = "") -> None:
        self.tts.stop()
        self.status = "talking"
        chime(CHIME_START)
        text = first_text or self.listen()
        while text and not self._stop.is_set():
            reply = self.ask(text)
            self._speak(reply)
            text = self.listen(start_timeout=self.follow_up) if self.follow_up > 0 else ""
        chime(CHIME_END)
        self.status = "listening" if self.running else "stopped"

    def listen(self, start_timeout: float = 6.0) -> str:
        assert self.mic is not None
        self.mic.drain()
        pcm = record_utterance(self.mic.frames(self._stop), self.vad, start_timeout=start_timeout,
                               silence_ms=int(self.cfg.get("silence_ms", 900)))
        if not pcm:
            return ""
        if self.cfg.get("debug_audio"):
            save_debug_wav(pcm, self.data_dir)
        t0 = time.time()
        text = self.stt.transcribe(pcm)
        log.info("听到（%.1fs）：%s", time.time() - t0, text)
        return text

    def _speak(self, reply: str) -> None:
        spoken = clean_for_speech(reply, int(self.cfg.get("max_spoken_chars", 400)))
        # 只有内容被截断、或含代码/链接这类读不出来的东西时，才把全文发到通知
        lossy = spoken != clean_for_speech(reply, 10**9) or "```" in reply or "http" in reply
        if lossy and self.on_long_reply:
            self.on_long_reply(reply)
        if self.mic:
            self.mic.muted = True
        try:
            self.tts.speak(spoken, block=True)
        finally:
            time.sleep(0.25)
            if self.mic:
                self.mic.drain()
                self.mic.muted = False
