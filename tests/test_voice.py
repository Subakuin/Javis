"""语音链路中不依赖麦克风的部分：端点检测、关键词唤醒、朗读文本清洗。"""
import unittest

try:
    import numpy as np

    from javis.voice.audio import FRAME_SAMPLES, VAD, record_utterance
    from javis.voice.tts import clean_for_speech
    from javis.voice.wakeword import KeywordWake
    HAS_NUMPY = True
except ImportError:  # 没装语音依赖时跳过
    HAS_NUMPY = False


def frames(kind: str, n: int) -> list[bytes]:
    t = np.arange(FRAME_SAMPLES) / 16000
    if kind == "tone":
        wave = (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16)
    else:
        wave = np.zeros(FRAME_SAMPLES, np.int16)
    return [wave.tobytes()] * n


@unittest.skipUnless(HAS_NUMPY, "需要 requirements-voice.txt")
class VoiceTest(unittest.TestCase):
    def energy_vad(self):
        v = VAD()
        v._vad = None  # 用能量阈值，结果可预期
        return v

    def test_record_utterance(self):
        stream = frames("silence", 10) + frames("tone", 30) + frames("silence", 40)
        pcm = record_utterance(iter(stream), self.energy_vad(), silence_ms=600)
        self.assertIsNotNone(pcm)
        seconds = len(pcm) / 2 / 16000
        self.assertTrue(0.9 < seconds < 1.8, seconds)

    def test_start_timeout(self):
        self.assertIsNone(record_utterance(iter(frames("silence", 300)), self.energy_vad(), start_timeout=1))

    def test_keyword_wake_returns_followup(self):
        class FakeSTT:
            def transcribe(self, pcm):
                return "贾维斯，今天天气怎么样？"

        wake = KeywordWake(FakeSTT(), ["贾维斯", "jarvis"])
        wake.vad = self.energy_vad()
        event = None
        for f in frames("tone", 20) + frames("silence", 25):
            event = wake.process(f) or event
        self.assertIsNotNone(event)
        self.assertEqual(event.text_after, "今天天气怎么样")

    def test_clean_for_speech(self):
        out = clean_for_speech("## 结论\n- **第一点**：见 [文档](https://x.com)\n```py\nprint(1)\n```")
        self.assertNotIn("#", out)
        self.assertNotIn("*", out)
        self.assertNotIn("https", out)
        self.assertIn("文档", out)
        self.assertTrue(clean_for_speech("很长。" * 300, 100).endswith("详细内容我发到通知里了。"))


if __name__ == "__main__":
    unittest.main()
