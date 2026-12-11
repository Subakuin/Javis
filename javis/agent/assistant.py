"""对话编排：会话管理、斜杠技能、实时上下文、后台复盘（Hermes 式）、定时任务、晨报、日报。"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from ..llm import LLMError, LLMProvider, Message
from ..memory.curated import CuratedMemory
from ..memory.store import Store
from ..skills import SkillLibrary
from ..tools.base import Approver, ToolContext, ToolRegistry
from .prompt import WEEKDAYS, PromptBuilder

log = logging.getLogger(__name__)

INTERACTIVE = {"cli", "menubar", "voice"}

REVIEW_SYSTEM = """你是 Javis 的后台复盘进程，用户看不到你的输出。任务：从材料中提炼值得长期保存的信息，并用工具保存。
1. 用户的偏好、习惯、身份信息、对 Javis 的纠正 → memory(target="user")
2. 环境事实、约定、经验教训 → memory(target="memory")
3. 可复用的多步流程、踩坑后的正确做法 → 先看技能索引避免重复，再用 skill_manage 创建或 patch 改进
规则：只保存长期有用且确定的信息；不保存一次性任务细节、闲聊、密码密钥等敏感信息；已有的不要重复；
容量紧张时先合并精简。没有需要保存的就直接回复「无需更新」。"""

SUMMARY_SYSTEM = """你是 Javis。根据用户今天的电脑活动记录写一份简短日报：
1. 今天主要做了什么（按项目/主题归类，估算时长）
2. 专注与分心情况
3. 明天可以改进的 1~2 点建议
使用中文，条理清晰，不超过 300 字。"""


@dataclass
class Session:
    id: str
    channel: str
    system: str
    history: list = field(default_factory=list)
    started: float = field(default_factory=time.time)
    turns: int = 0
    tool_calls: int = 0  # 自上次复盘以来的工具调用次数
    skill_names: set[str] = field(default_factory=set)
    skills_version: int = 0


class Assistant:
    def __init__(self, cfg: dict, llm: LLMProvider, store: Store, memory: CuratedMemory, skills: SkillLibrary,
                 registry: ToolRegistry, prompts: PromptBuilder, review_llm: LLMProvider | None = None,
                 context_provider: Callable[[], str] | None = None):
        self.cfg = cfg
        self.llm, self.review_llm = llm, review_llm or llm
        self.store, self.memory, self.skills = store, memory, skills
        self.registry, self.prompts = registry, prompts
        self.context_provider = context_provider
        self.sessions: dict[str, Session] = {}
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        agent = cfg.get("agent", {})
        self.max_steps = int(agent.get("max_tool_steps", 12))
        self.voice_effort = agent.get("voice_effort")
        mem = cfg.get("memory", {})
        self.review_enabled = mem.get("review_enabled", True)
        self.nudge_interval = int(mem.get("nudge_interval", 8))
        self.skill_nudge = int(cfg.get("skills", {}).get("creation_nudge_interval", 12))
        self.allow_agent_scheduling = cfg.get("cron", {}).get("allow_agent_scheduling", False)

    # ---- 会话 ---------------------------------------------------------------------
    def new_session(self, channel: str, register: bool = True) -> Session:
        s = Session(uuid.uuid4().hex[:12], channel, self.prompts.build(channel),
                    skill_names={sk.name for sk in self.skills.visible()}, skills_version=self.skills.version)
        self.store.create_session(s.id, channel)
        if register:
            self.sessions[channel] = s
        return s

    def session(self, channel: str) -> Session:
        return self.sessions.get(channel) or self.new_session(channel)

    def reset(self, channel: str) -> None:
        self.sessions.pop(channel, None)

    def tools_for(self, channel: str) -> ToolRegistry:
        if channel == "review":
            return self.registry.filtered(toolsets={"core"}, interactive=False,
                                          exclude={"session_search"}, web_search=False)
        exclude = set()
        if channel not in INTERACTIVE and not self.allow_agent_scheduling:
            exclude.add("cronjob")  # 定时任务里默认不能再创建定时任务
        return self.registry.filtered(interactive=channel in INTERACTIVE, exclude=exclude)

    # ---- 组装用户消息 ---------------------------------------------------------------
    def _skills_note(self, s: Session) -> str:
        if self.skills.version == s.skills_version:
            return ""
        now = {sk.name for sk in self.skills.visible()}
        added, removed = sorted(now - s.skill_names), sorted(s.skill_names - now)
        s.skill_names, s.skills_version = now, self.skills.version
        bits = ([f"新增技能：{'、'.join(added)}"] if added else []) + ([f"移除技能：{'、'.join(removed)}"] if removed else [])
        return f"[技能库已更新] {'；'.join(bits)}（用 skill_view 查看）" if bits else ""

    def _volatile_context(self, channel: str) -> str:
        lt = time.localtime()
        lines = [f"[现在] {time.strftime('%Y-%m-%d %H:%M', lt)} 星期{WEEKDAYS[lt.tm_wday]}"]
        if channel in INTERACTIVE and self.context_provider:
            try:
                if cur := self.context_provider():
                    lines.append(f"[用户正在使用] {cur}")
            except Exception:  # noqa: BLE001
                pass
        if channel == "voice":
            lines.append("[语音输入]")
        return "\n".join(lines)

    def _compose(self, s: Session, text: str) -> str:
        loaded, rest = self.skills.parse_slash(text)
        blocks = [self._volatile_context(s.channel)]
        if note := self._skills_note(s):
            blocks.append(note)
        for sk in loaded:
            blocks.append(f"[已加载技能 {sk.name}]\n{self.skills.view(sk.name)}")
        if loaded and not rest:
            rest = f"（用户调用了技能 {', '.join(sk.name for sk in loaded)}，请按技能开始，需要信息就询问用户）"
        blocks.append(rest)
        return "\n\n".join(blocks)

    # ---- 对话 ---------------------------------------------------------------------
    def chat(self, text: str, channel: str = "cli", images: list[str] | None = None,
             approver: Approver | None = None, on_tool: Callable[[str, dict], None] | None = None) -> str:
        with self._locks[channel]:
            s = self.session(channel)
            reply = self._run(s, self._compose(s, text), images, approver, on_tool)
            self.store.add_message(s.id, "user", text)
            self.store.add_message(s.id, "assistant", reply)
            s.turns += 1
            self._maybe_review(s)
            return reply

    def _run(self, s: Session, user_text: str, images, approver, on_tool) -> str:
        def counting(name: str, args: dict) -> None:
            s.tool_calls += 1
            if on_tool:
                on_tool(name, args)

        ctx = ToolContext(s.channel, interactive=s.channel in INTERACTIVE, approver=approver, session_id=s.id)
        effort = self.voice_effort if s.channel == "voice" else None
        try:
            return self.llm.chat(s.system, s.history, Message("user", user_text, images or []),
                                 self.tools_for(s.channel), ctx, max_steps=self.max_steps,
                                 effort=effort, on_tool=counting)
        except LLMError as e:
            return f"（模型调用失败：{e}）"
        except Exception as e:  # noqa: BLE001
            log.exception("对话出错")
            return f"（出错了：{type(e).__name__}: {e}）"

    def run_task(self, prompt: str, channel: str = "cron", skills: list[str] | None = None) -> str:
        """无人值守任务（定时任务、晨报）：全新会话，不能审批高风险工具。"""
        s = self.new_session(channel, register=False)
        text = " ".join(f"/{n}" for n in (skills or []) if self.skills.get(n)) + " " + prompt
        reply = self._run(s, self._compose(s, text.strip()), None, None, None)
        self.store.add_message(s.id, "user", prompt)
        self.store.add_message(s.id, "assistant", reply)
        return reply

    # ---- 后台复盘（Hermes：记忆与技能的自我沉淀）-----------------------------------------
    def _maybe_review(self, s: Session) -> None:
        if not self.review_enabled:
            return
        due_memory = self.nudge_interval and s.turns % self.nudge_interval == 0
        due_skill = self.skill_nudge and s.tool_calls >= self.skill_nudge
        if due_memory or due_skill:
            s.tool_calls = 0
            transcript = self.store.session_transcript(s.id, limit=self.nudge_interval * 2 + 4)
            material = "\n".join(f"{m['role']}: {m['content'][:1500]}" for m in transcript)
            threading.Thread(target=self.review, args=(f"最近的对话记录：\n{material}",), daemon=True,
                             name="javis-review").start()

    def review(self, material: str) -> str:
        system = (REVIEW_SYSTEM + "\n\n## 当前记忆\n" + self.memory.snapshot() +
                  "\n\n## 现有技能\n" + self.skills.index_text())
        try:
            out = self.review_llm.chat(system, [], Message("user", material + "\n\n请复盘并保存值得长期保留的信息。"),
                                       self.tools_for("review"), ToolContext("review", interactive=False),
                                       max_steps=6)
            log.info("后台复盘完成：%s", out[:120].replace("\n", " "))
            return out
        except Exception as e:  # noqa: BLE001
            log.warning("后台复盘失败：%s", e)
            return ""

    # ---- 晨报与日报 -----------------------------------------------------------------
    def briefing(self) -> str:
        return self.run_task("现在为用户做今天的晨间简报。", channel="briefing", skills=["morning-briefing"])

    def daily_summary(self, digest: str, usage: str) -> str:
        prompt = f"【应用使用时长】\n{usage or '（无）'}\n\n【活动时间线】\n{digest}"
        try:
            content = self.llm.complete(SUMMARY_SYSTEM, [Message("user", prompt)])
        except LLMError as e:
            return f"模型调用失败：{e}\n\n{prompt}"
        self.store.save_summary(time.strftime("%Y-%m-%d"), content)
        if self.review_enabled:  # 用今天的观察更新用户画像（习惯、在推进的项目）
            threading.Thread(target=self.review, daemon=True, args=(
                f"Javis 今天观察到的用户活动与日报：\n{content}\n\n{usage}\n\n"
                "只关注能反映用户长期习惯、工作节奏、正在推进的项目的信息。",)).start()
        return content
