"""工具循环（伪造的 Claude 客户端，不发真实请求）、审批、对话编排、复盘、定时任务。"""
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

from javis.agent.assistant import Assistant
from javis.agent.prompt import PromptBuilder
from javis.llm.anthropic import AnthropicProvider, echo_content
from javis.llm.base import LLMProvider, Message
from javis.memory.curated import CuratedMemory
from javis.memory.store import Store
from javis.scheduler import CronManager
from javis.scheduler.schedule import cron_next, parse_schedule
from javis.skills import SkillLibrary
from javis.tools.agent_tools import memory_tool, session_search_tool, skill_tools
from javis.tools.base import Tool, ToolContext, ToolRegistry, ToolResult


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def create(self, **params):
        self.calls.append({**params, "messages": list(params["messages"])})
        r = self.responses.pop(0) if self.responses else self.responses_default
        return r


def resp(stop, *blocks):
    return NS(stop_reason=stop, content=list(blocks))


def text(t):
    return NS(type="text", text=t)


def tool_use(i, name, inp):
    return NS(type="tool_use", id=i, name=name, input=inp)


class AnthropicLoopTest(unittest.TestCase):
    def setUp(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.p = AnthropicProvider({"provider": "anthropic", "fallbacks": False, "web_search": False})
        self.dir = Path(tempfile.mkdtemp())
        self.mem = CuratedMemory(self.dir)
        self.reg = ToolRegistry([memory_tool(self.mem)])
        self.ctx = ToolContext("cli", interactive=True)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_tool_loop_append_only(self):
        fake = FakeMessages([
            resp("tool_use", NS(type="thinking", thinking="", signature="sig"), text("我记一下"),
                 tool_use("t1", "memory", {"target": "user", "action": "add", "content": "喜欢喝美式"})),
            resp("end_turn", text("记住了，先生。")),
        ])
        self.p.client = NS(messages=fake)
        history = []
        out = self.p.chat("sys", history, Message("user", "我喜欢喝美式"), self.reg, self.ctx)
        self.assertEqual(out, "记住了，先生。")
        self.assertEqual(self.mem.entries("user"), ["喜欢喝美式"])
        first, second = fake.calls
        self.assertEqual(len(first["messages"]), 1)
        self.assertEqual(len(second["messages"]), 3)
        self.assertIs(second["messages"][0], first["messages"][0])  # 只追加，不改写
        self.assertEqual(second["messages"][1]["content"][0].type, "thinking")  # 思考块原样回传
        self.assertEqual(second["messages"][2]["content"][0]["type"], "tool_result")
        self.assertEqual(second["cache_control"], {"type": "ephemeral"})
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "user", "assistant"])

    def test_step_cap_keeps_history_valid(self):
        loop = resp("tool_use", tool_use("t", "memory", {"target": "user", "action": "add", "content": "x"}))
        fake = FakeMessages([loop, loop, loop])
        self.p.client = NS(messages=fake)
        history = []
        out = self.p.chat("sys", history, Message("user", "hi"), self.reg, self.ctx, max_steps=2)
        self.assertIn("中止", out)
        cap_msg = fake.calls[2]["messages"][-1]["content"]
        self.assertEqual(cap_msg[-1]["type"], "text")  # 第 2 步附上了"已达上限"提示
        self.assertEqual(history[-1]["role"], "user")  # 最后的 tool_use 被补上取消结果
        self.assertTrue(history[-1]["content"][0]["is_error"])

    def test_image_tool_result_and_approval(self):
        img = self.dir / "s.jpg"
        img.write_bytes(b"\xff\xd8fakejpeg")
        approved = []
        reg = ToolRegistry([
            Tool("look", "看屏幕", {"type": "object", "properties": {}}, lambda a, c: ToolResult("屏幕", images=[str(img)])),
            Tool("danger", "危险", {"type": "object", "properties": {}}, lambda a, c: ToolResult("执行了"), approval=True),
        ])
        ctx = ToolContext("cli", interactive=True, approver=lambda n, s: approved.append(n) or False)
        fake = FakeMessages([resp("tool_use", tool_use("a", "look", {}), tool_use("b", "danger", {})),
                             resp("end_turn", text("ok"))])
        self.p.client = NS(messages=fake)
        self.p.chat("sys", [], Message("user", "x"), reg, ctx)
        results = fake.calls[1]["messages"][-1]["content"]
        self.assertEqual(results[0]["content"][1]["type"], "image")
        self.assertTrue(results[1]["is_error"])
        self.assertIn("拒绝", results[1]["content"])
        self.assertEqual(approved, ["danger"])
        # 无人在场时，需要确认的工具直接不提供
        self.assertNotIn("danger", reg.filtered(interactive=False))

    def test_host_auth_token_ignored(self):
        os.environ.update(ANTHROPIC_API_KEY="test-key", ANTHROPIC_AUTH_TOKEN="host-token")
        try:
            AnthropicProvider({"provider": "anthropic"})
            self.assertNotIn("ANTHROPIC_AUTH_TOKEN", os.environ)
        finally:
            os.environ.pop("ANTHROPIC_API_KEY", None)
            os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

    def test_echo_content_after_fallback(self):
        blocks = [NS(type="thinking"), NS(type="tool_use", id="x"), NS(type="fallback"), text("续写")]
        self.assertEqual([b.type for b in echo_content(blocks)], ["fallback", "text"])
        plain = [NS(type="thinking"), text("a")]
        self.assertEqual(echo_content(plain), plain)

    def test_pause_turn_resends(self):
        fake = FakeMessages([resp("pause_turn", NS(type="server_tool_use", id="s1")), resp("end_turn", text("搜到了"))])
        self.p.client = NS(messages=fake)
        self.assertEqual(self.p.chat("sys", [], Message("user", "查一下"), self.reg, self.ctx), "搜到了")
        self.assertEqual(fake.calls[1]["messages"][-1]["role"], "assistant")  # 原样回传，不加 "继续"


class ScriptedLLM(LLMProvider):
    """按脚本调用工具的假模型，用来测试编排层。"""
    name = "scripted"

    def __init__(self, script=None):
        super().__init__({})
        self.script = list(script or [])
        self.systems, self.tool_sets = [], []

    def complete(self, system, messages, *, max_tokens=None, effort=None):
        return "ok"

    def chat(self, system, history, user, tools=None, ctx=None, *, max_steps=12, effort=None, on_tool=None):
        self.systems.append(system)
        self.tool_sets.append(tools.names() if tools else [])
        history.append(user)
        for name, args in (self.script.pop(0) if self.script else []):
            if on_tool:
                on_tool(name, args)
            tools.execute(name, args, ctx)
        history.append(Message("assistant", f"回复{len(self.systems)}"))
        return f"回复{len(self.systems)}"


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = Store(self.dir / "db.sqlite")
        self.mem = CuratedMemory(self.dir / "memories")
        self.skills = SkillLibrary(self.dir / "skills")
        reg = ToolRegistry([memory_tool(self.mem), session_search_tool(self.store), *skill_tools(self.skills)])
        self.prompts = PromptBuilder(self.dir, self.mem, self.skills, {"persona_name": "Javis", "user_title": "先生"})
        self.prompts.ensure_soul()
        self.reg = reg

    def tearDown(self):
        shutil.rmtree(self.dir)

    def make(self, llm, review=None, nudge=0):
        cfg = {"memory": {"nudge_interval": nudge, "review_enabled": bool(nudge)}, "skills": {"creation_nudge_interval": 0}}
        return Assistant(cfg, llm, self.store, self.mem, self.skills, self.reg, self.prompts, review)

    def test_frozen_system_prompt_and_skill_note(self):
        skill = "---\nname: brew-coffee\ndescription: 冲咖啡\n---\n# 冲咖啡\n"
        llm = ScriptedLLM([[("memory", {"target": "user", "action": "add", "content": "爱喝咖啡"}),
                            ("skill_manage", {"action": "create", "name": "brew-coffee", "content": skill})], []])
        a = self.make(llm)
        a.chat("记住我爱喝咖啡，并学会冲咖啡")
        a.chat("然后呢")
        self.assertEqual(llm.systems[0], llm.systems[1])  # 会话内系统提示词冻结
        self.assertIn("你是 Javis", llm.systems[0])
        self.assertNotIn("爱喝咖啡", llm.systems[0])  # 记忆写入下个会话才生效
        second_user = a.session("cli").history[2].content
        self.assertIn("[技能库已更新] 新增技能：brew-coffee", second_user)
        a.reset("cli")
        a.chat("新会话")
        self.assertIn("爱喝咖啡", llm.systems[2])
        self.assertIn("brew-coffee: 冲咖啡", llm.systems[2])
        self.assertTrue(self.store.search_messages("冲咖啡"))

    def test_background_review_uses_only_memory_and_skill_tools(self):
        review = ScriptedLLM([[("memory", {"target": "user", "action": "add", "content": "住在杭州"})]])
        a = self.make(ScriptedLLM(), review=review, nudge=1)
        a.chat("我住在杭州")
        for _ in range(50):
            if self.mem.entries("user"):
                break
            time.sleep(0.05)
        self.assertEqual(self.mem.entries("user"), ["住在杭州"])
        self.assertNotIn("session_search", review.tool_sets[0])
        self.assertIn("memory", review.tool_sets[0])

    def test_slash_skill_loads_content(self):
        self.skills.manage("create", name="focus", content="---\nname: focus\ndescription: 专注\n---\n# 专注流程\n")
        llm = ScriptedLLM()
        a = self.make(llm)
        a.chat("/focus 45分钟")
        user = a.session("cli").history[0].content
        self.assertIn("[已加载技能 focus]", user)
        self.assertIn("专注流程", user)
        self.assertTrue(user.rstrip().endswith("45分钟"))


class ScheduleTest(unittest.TestCase):
    NOW = datetime(2026, 12, 8, 23, 20).timestamp()  # 周二

    def test_parse_and_next(self):
        cases = {"in 30m": "12-08 23:50", "每天 7:30": "12-09 07:30", "工作日 9点": "12-09 09:00",
                 "every monday 9am": "12-14 09:00", "每周五 下午3点半": "12-11 15:30", "2026-12-25 08:00": "12-25 08:00"}
        for text_, expect in cases.items():
            nxt = parse_schedule(text_, self.NOW).next_run(self.NOW)
            self.assertEqual(datetime.fromtimestamp(nxt).strftime("%m-%d %H:%M"), expect, text_)
        with self.assertRaises(ValueError):
            parse_schedule("找个时间", self.NOW)

    def test_cron_dom_dow_or(self):
        nxt = cron_next("0 9 1 * 1", self.NOW)  # 每月 1 号或每周一
        self.assertEqual(datetime.fromtimestamp(nxt).strftime("%m-%d"), "12-14")

    def test_cron_manager_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            delivered, done = [], threading.Event()

            def run(job):
                return "[SILENT]" if job["name"] == "quiet" else f"结果:{job['prompt']}"

            def deliver(job, out):
                delivered.append(out)
                done.set()

            cm = CronManager(Path(d), run, deliver)
            once = cm.create("提醒", "in 1m", "喝水", deliver="notify")
            quiet = cm.create("quiet", "every 2h", "检查", deliver="notify")
            later = time.time() + 7300
            cm.tick(later)
            done.wait(3)
            time.sleep(0.2)
            jobs = {j["name"]: j for j in cm.list()}
            self.assertEqual(delivered, ["结果:喝水"])  # [SILENT] 不投递
            self.assertFalse(jobs["提醒"]["enabled"])  # 一次性任务执行后停用
            self.assertTrue(jobs["quiet"]["enabled"])
            self.assertEqual(jobs["quiet"]["last_status"], "ok")
            self.assertTrue((Path(d) / "output" / once["id"]).exists())
            cm.remove(quiet["id"])
            self.assertEqual(len(cm.list()), 1)


if __name__ == "__main__":
    unittest.main()
