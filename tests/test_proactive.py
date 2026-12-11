"""用模拟数据测试 活动压缩 → 触发器 → 策略 → 引擎，不依赖系统权限。"""
import tempfile
import unittest
from pathlib import Path

from javis.config import EXAMPLE_NAME, ROOT, load_config
from javis.llm import create_provider
from javis.memory import Activity, ActivityTracker, Store
from javis.perception import Snapshot
from javis.proactive import ProactiveEngine, build_triggers
from javis.proactive.judge import Judge
from javis.proactive.policy import InterruptPolicy
from javis.proactive.triggers import Context

T0 = 1_800_000_000.0
EXAMPLE = ROOT / EXAMPLE_NAME  # 用仓库里的示例配置：结果不受个人 config.toml 影响，CI 里也一样


def act(app, title, start_min, end_min, text=""):
    return Activity(app, title, T0 + start_min * 60, T0 + end_min * 60, screen_text=text)


class TrackerTest(unittest.TestCase):
    def test_merges_and_splits(self):
        tr = ActivityTracker(idle_threshold=300)
        self.assertIsNone(tr.update(Snapshot(T0, "Code", "a.py", 0)))
        self.assertIsNone(tr.update(Snapshot(T0 + 5, "Code", "a.py", 0)))
        done = tr.update(Snapshot(T0 + 10, "Safari", "docs", 0))
        self.assertEqual((done.app, done.duration), ("Code", 5))
        done = tr.update(Snapshot(T0 + 400, "Safari", "docs", 350))  # 离开
        self.assertEqual(done.app, "Safari")
        self.assertIsNone(tr.current)


class TriggerTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(EXAMPLE)["proactive"]
        self.trig = {t.name: t for t in build_triggers(self.cfg)}

    def test_stuck_on_error(self):
        ctx = Context(T0 + 12 * 60, [act("Code", "main.py", 0, 12, "Traceback: KeyError")], idle=5)
        self.assertIsNotNone(self.trig["stuck_on_error"].check(ctx))
        ctx = Context(T0 + 12 * 60, [act("Code", "main.py", 0, 12, "all good")], idle=5)
        self.assertIsNone(self.trig["stuck_on_error"].check(ctx))

    def test_ping_pong(self):
        acts = [act("Excel" if i % 2 else "Chrome", f"w{i % 2}", i, i + 0.5) for i in range(8)]
        self.assertIsNotNone(self.trig["ping_pong"].check(Context(T0 + 8 * 60, acts, idle=1)))

    def test_long_session(self):
        acts = [act("Code", f"f{i}", i * 10, i * 10 + 10) for i in range(6)]  # 连续 60 分钟
        self.assertIsNotNone(self.trig["long_session"].check(Context(T0 + 60 * 60, acts, idle=1)))
        acts[3] = act("Code", "f3", 30, 31)  # 中间断开 9 分钟
        self.assertIsNone(self.trig["long_session"].check(Context(T0 + 60 * 60, acts, idle=1)))

    def test_distraction(self):
        acts = [act("Safari", "bilibili 视频", 0, 22)]
        self.assertIsNotNone(self.trig["distraction"].check(Context(T0 + 22 * 60, acts, idle=1)))


class PolicyTest(unittest.TestCase):
    def test_interval_and_feedback(self):
        p = InterruptPolicy({"min_interval_minutes": 10, "threshold": 0.4})
        from javis.proactive.triggers import Candidate
        c = Candidate("x", "r", 0.5, "m")
        ctx = Context(T0, [], 0)
        self.assertTrue(p.allow(c, ctx)[0])
        p.mark_delivered(T0)
        self.assertEqual(p.allow(Candidate("y", "r", 0.5, "m"), Context(T0 + 60, [], 0))[1], "global_interval")
        p.feedback = {"z": (0, 5)}  # 被点了 5 次没用
        self.assertEqual(p.allow(Candidate("z", "r", 0.5, "m"), Context(T0 + 3600, [], 0))[1], "below_threshold")


class EngineTest(unittest.TestCase):
    def test_end_to_end_with_mock_llm(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "t.db")
            got = []
            cfg = {**load_config(EXAMPLE)["proactive"], "enabled": ["stuck_on_error"]}
            eng = ProactiveEngine(store, ActivityTracker(), build_triggers(cfg), InterruptPolicy(cfg),
                                  Judge(create_provider({"provider": "mock"}), cfg),
                                  deliver=lambda sid, t, m: got.append((t, m)))
            # 模拟 12 分钟盯着同一个报错
            for i in range(0, 12 * 60 + 1, 5):
                s = Snapshot(T0 + i, "Code", "server.py — Error: connection refused", 2)
                eng.tick(s)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0][0], "stuck_on_error")
            self.assertEqual(len(store.delivered_since(0)), 1)


if __name__ == "__main__":
    unittest.main()
