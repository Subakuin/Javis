"""LLM 评审：规则说"可能该开口"后，让模型结合上下文判断值不值得说、该怎么说。"""
from __future__ import annotations

import json
import logging
import re
import time

from ..llm import LLMError, LLMProvider, Message
from .triggers import Candidate, Context

log = logging.getLogger(__name__)

JUDGE_SYSTEM = """你是桌面助手 Javis 的"开口决策器"。用户没有主动找你，你要判断此刻主动打扰用户是否真的有价值。
原则：
- 只有当建议具体、可执行、且对用户当下有帮助时才开口；泛泛而谈不如不说。
- 用户在专注时，打扰成本很高。
- 语气像一个靠谱的同事：简短（不超过 60 字）、具体、不说教。
只输出 JSON，不要任何其他文字，格式：
{"should_speak": true/false, "score": 0~1 之间的数字, "message": "要对用户说的话"}"""


def _fmt_time(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def build_prompt(cand: Candidate, ctx: Context, focus: bool) -> str:
    lines = [f"- {_fmt_time(a.start)} {a.describe()}" for a in ctx.within(30 * 60)[-15:]]
    cur = ctx.current
    screen = (cur.screen_text[:800] if cur and cur.screen_text else "（无）")
    return (
        f"触发原因：{cand.reason}\n"
        f"当前时间：{_fmt_time(ctx.now)}；用户{'正处于专注状态' if focus else '未处于深度专注'}\n"
        f"最近 30 分钟活动：\n" + ("\n".join(lines) or "（无）") +
        f"\n当前屏幕文字（OCR，可能不完整）：\n{screen}\n"
        "请判断是否应该主动开口，并给出要说的话。"
    )


def _parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


class Judge:
    def __init__(self, llm: LLMProvider | None, cfg: dict):
        self.llm = llm
        self.enabled = cfg.get("use_llm_judge", True) and llm is not None
        self.min_score = cfg.get("llm_min_score", 0.5)
        self.attach_screenshot = cfg.get("attach_screenshot", False)

    def decide(self, cand: Candidate, ctx: Context, focus: bool) -> tuple[bool, float, str]:
        """返回 (是否开口, 分数, 文案)。LLM 失败时退回规则文案。"""
        if not self.enabled:
            return True, cand.priority, cand.fallback_message
        images = cand.images if (self.attach_screenshot and self.llm.supports_vision) else []
        try:
            # 不在这里限制 max_tokens：Claude 5 的思考始终开启且计入 max_tokens，上限交给 [llm_judge] 配置
            out = self.llm.complete(JUDGE_SYSTEM, [Message("user", build_prompt(cand, ctx, focus), images)])
        except LLMError as e:
            log.warning("LLM judge 失败，使用规则文案: %s", e)
            return True, cand.priority, cand.fallback_message
        data = _parse(out)
        if not data:
            log.warning("LLM judge 输出无法解析: %s", out[:200])
            return True, cand.priority, cand.fallback_message
        score = float(data.get("score", 0))
        speak = bool(data.get("should_speak")) and score >= self.min_score
        return speak, score, str(data.get("message") or cand.fallback_message)
