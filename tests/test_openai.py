"""OpenAI Responses / Chat Completions：用伪造的 HTTP 层检查请求形状与工具循环（不发真实请求）。"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import javis.llm.openai_compat as compat_mod
import javis.llm.openai_responses as resp_mod
from javis.llm import LLMError, create_provider
from javis.llm.base import Message
from javis.memory.curated import CuratedMemory
from javis.tools.agent_tools import memory_tool
from javis.tools.base import Tool, ToolContext, ToolRegistry, ToolResult


class FakeHTTP:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, url, payload, headers, timeout):
        # 深拷贝：记录"发送那一刻"的请求，避免被之后追加的历史影响
        self.calls.append({"url": url, "payload": json.loads(json.dumps(payload)), "headers": headers})
        return self.responses.pop(0)


def resp(*output, status="completed", **extra):
    return {"id": "resp_1", "object": "response", "status": status, "output": list(output), **extra}


def msg(text, phase=None):
    m = {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": text, "annotations": []}]}
    if phase:
        m["phase"] = phase
    return m


def call(cid, name, args):
    return {"id": f"fc_{cid}", "type": "function_call", "call_id": cid, "name": name,
            "arguments": json.dumps(args, ensure_ascii=False), "status": "completed"}


REASONING = {"id": "rs_1", "type": "reasoning", "summary": [], "encrypted_content": "gAAAA-encrypted"}


class ResponsesProviderTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.mem = CuratedMemory(self.dir)
        self.reg = ToolRegistry([memory_tool(self.mem)], web_search=True)
        self.p = create_provider({"provider": "openai_responses", "model": "gpt-6.2-sol",
                                  "api_key": "test-key", "effort": "medium"})
        self.ctx = ToolContext("cli", interactive=True, session_id="s1")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_tool_loop_is_stateless_and_append_only(self):
        history = []
        fake = FakeHTTP([
            resp(REASONING, msg("我记一下。", "commentary"),
                 call("c1", "memory", {"target": "user", "action": "add", "content": "喜欢喝美式"})),
            resp(msg("记住了，先生。", "final_answer")),
        ])
        with mock.patch.object(resp_mod, "post_json", fake):
            out = self.p.chat("你是 Javis", history, Message("user", "记住我喜欢美式"), self.reg, self.ctx)
        self.assertEqual(out, "记住了，先生。")  # 旁白（commentary）不算最终回复
        self.assertEqual(self.mem.entries("user"), ["喜欢喝美式"])
        first, second = (c["payload"] for c in fake.calls)
        self.assertTrue(fake.calls[0]["url"].endswith("/v1/responses"))
        self.assertEqual(fake.calls[0]["headers"]["authorization"], "Bearer test-key")
        self.assertEqual(first["input"][0], {"role": "developer", "content": "你是 Javis"})
        self.assertIs(first["store"], False)
        self.assertEqual(first["reasoning"], {"effort": "medium"})
        self.assertEqual(first["prompt_cache_key"], "javis-s1")
        self.assertNotIn("temperature", first)
        fn = next(t for t in first["tools"] if t["type"] == "function")
        self.assertEqual((fn["name"], fn["strict"]), ("memory", False))
        self.assertIn({"type": "web_search"}, first["tools"])
        # 第二次请求：前缀不变；上一轮的推理/旁白/调用原样回传，再接工具结果
        self.assertEqual(second["input"][:2], first["input"])
        self.assertEqual([i.get("type") for i in second["input"][2:5]], ["reasoning", "message", "function_call"])
        self.assertEqual(second["input"][2]["encrypted_content"], "gAAAA-encrypted")
        self.assertEqual(second["input"][3]["phase"], "commentary")
        self.assertEqual({k: second["input"][5][k] for k in ("type", "call_id")},
                         {"type": "function_call_output", "call_id": "c1"})
        self.assertNotIn("tool_choice", second)
        self.assertEqual(history[-1]["phase"], "final_answer")

    def test_image_result_and_denied_approval(self):
        img = self.dir / "s.jpg"
        img.write_bytes(b"\xff\xd8fakejpeg")
        reg = ToolRegistry([
            Tool("look", "看屏幕", {"type": "object", "properties": {}},
                 lambda a, c: ToolResult("屏幕", images=[str(img)])),
            Tool("danger", "危险", {"type": "object", "properties": {}},
                 lambda a, c: ToolResult("执行了"), approval=True),
        ])
        ctx = ToolContext("cli", interactive=True, approver=lambda n, s: False)
        fake = FakeHTTP([resp(call("a", "look", {}), call("b", "danger", {})), resp(msg("好"))])
        with mock.patch.object(resp_mod, "post_json", fake):
            self.assertEqual(self.p.chat("sys", [], Message("user", "x"), reg, ctx), "好")
        outputs = [i for i in fake.calls[1]["payload"]["input"] if i.get("type") == "function_call_output"]
        self.assertEqual(outputs[0]["output"][0], {"type": "input_text", "text": "屏幕"})
        self.assertTrue(outputs[0]["output"][1]["image_url"].startswith("data:image/"))
        self.assertTrue(outputs[1]["output"].startswith("[错误]"))
        self.assertIn("拒绝", outputs[1]["output"])
        self.assertNotIn({"type": "web_search"}, fake.calls[0]["payload"]["tools"])  # 该注册表未开联网搜索

    def test_step_cap_keeps_tools_and_cancels_extra_calls(self):
        add = {"target": "user", "action": "add", "content": "x"}
        history = []
        fake = FakeHTTP([resp(call("x1", "memory", add)), resp(call("x2", "memory", add)),
                         resp(call("x3", "memory", add))])
        with mock.patch.object(resp_mod, "post_json", fake):
            out = self.p.chat("sys", history, Message("user", "hi"), self.reg, self.ctx, max_steps=2)
        self.assertIn("中止", out)
        last = fake.calls[2]["payload"]
        self.assertEqual(last["tool_choice"], "none")
        self.assertEqual(last["tools"], fake.calls[0]["payload"]["tools"])  # 工具定义不变，不破坏缓存前缀
        self.assertEqual(last["input"][-1], {"role": "developer", "content": resp_mod._CAP_NOTE})
        self.assertEqual((history[-1]["type"], history[-1]["call_id"]), ("function_call_output", "x3"))

    def test_incomplete_reply_and_complete(self):
        fake = FakeHTTP([resp(msg("写到一半"), status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
                         resp(REASONING, msg('{"should_speak": true}'))])
        with mock.patch.object(resp_mod, "post_json", fake):
            out = self.p.chat("sys", [], Message("user", "写长文"), None, None)
            judged = self.p.complete("judge", [Message("user", "评估")], effort="low")
        self.assertIn("写到一半", out)
        self.assertIn("max_output_tokens", out)
        self.assertEqual(judged, '{"should_speak": true}')
        payload = fake.calls[1]["payload"]
        self.assertEqual(payload["reasoning"], {"effort": "low"})
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["input"][1], {"role": "user", "content": "评估"})

    def test_errors(self):
        with mock.patch.object(resp_mod, "post_json", FakeHTTP([{"status": "failed", "error": {"message": "boom"}}])):
            with self.assertRaisesRegex(LLMError, "boom"):
                self.p.complete("s", [Message("user", "x")])
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENAI_API_KEY", None)
            p = create_provider({"provider": "openai_responses", "model": "gpt-6.2-sol"})
            with self.assertRaisesRegex(LLMError, "OPENAI_API_KEY"):
                p.complete("s", [Message("user", "x")])


class ChatCompletionsParamsTest(unittest.TestCase):
    def test_token_param_and_reasoning_effort(self):
        seen = []

        def fake(url, payload, headers, timeout):
            seen.append(payload)
            return {"choices": [{"message": {"content": "ok"}}]}

        with mock.patch.object(compat_mod, "post_json", fake):
            create_provider({"provider": "openai_compat", "model": "gpt-6.2-sol", "api_key": "k",
                             "reasoning": True, "effort": "low"}).complete("s", [Message("user", "hi")])
            create_provider({"provider": "openai_compat", "model": "deepseek-chat",
                             "base_url": "https://api.deepseek.com/v1"}).complete("s", [Message("user", "hi")])
        self.assertIn("max_completion_tokens", seen[0])
        self.assertNotIn("max_tokens", seen[0])
        self.assertEqual(seen[0]["reasoning_effort"], "low")
        self.assertIn("max_tokens", seen[1])
        self.assertNotIn("reasoning_effort", seen[1])


if __name__ == "__main__":
    unittest.main()
