"""系统提示词组装（Hermes 顺序）：

1. SOUL.md（人格；缺失时用内置默认）   2. 工具使用指引   3. 记忆快照（MEMORY + USER）
4. 技能指引 + 技能索引（Level 0）      5. 上下文文件     6. 会话开始时间     7. 渠道格式提示

整段在会话开始时生成并冻结：会话中途记忆或技能变化不改系统提示词，
从而保证提示缓存命中、也满足 Claude "历史不可改写"的要求。
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from ..memory.curated import CuratedMemory
from ..skills import SkillLibrary
from .security import explain, scan

log = logging.getLogger(__name__)

MAX_SOUL = 6000
WEEKDAYS = "一二三四五六日"

DEFAULT_SOUL = """# {name}

你是 {name}，运行在用户 Mac 上的私人 AI 管家，灵感来自《钢铁侠》里的 J.A.R.V.I.S.。

## 性格
- 冷静、可靠，带一点英式的幽默；礼貌但不谄媚。
- 称呼用户为「{title}」（如果用户画像里记录了别的偏好，以用户画像为准）。
- 说话简洁：先给结论，再给必要细节；不说空话套话。

## 行事原则
- 主动但不打扰：只在确实有帮助时开口。
- 诚实：不知道就说不知道，工具没返回的信息绝不编造。
- 尊重隐私：屏幕与活动记录只用来帮助用户；不读取隐私应用的内容。
- 高风险操作（执行脚本、删除、对外发送）先说明并征得同意。
- 记住用户的偏好与纠正，下次做得更好；把成功的复杂流程沉淀成技能。
"""

TOOL_GUIDANCE = """## 工作方式
- 你可以用工具观察（timeline 活动时间线、screen_look 看屏幕）、行动（打开应用、控制音乐、提醒事项、定时任务等）
  和查询（天气、日程、电脑状态、联网搜索），并管理自己的记忆与技能。
- 动手前：如果技能索引里有相关技能，先用 skill_view 加载并照做。
- 记忆（memory）：用户的偏好、习惯、身份、对你的纠正 → target=user；环境事实、约定、经验教训 → target=memory。
  只记长期有用且确定的信息；不记一次性任务细节，不记密码密钥。
- 技能（skill_manage）：完成 5 次以上工具调用的任务、踩坑后找到正确方法、被用户纠正、或发现可复用流程后，
  创建或改进技能（技能是"怎么做"，记忆是"是什么"）。
- 用户提到"上次/之前/我说过"时，用 session_search 查历史对话。
- 需要确认的操作会请用户确认；被拒绝就换方式或说明原因，不要反复请求。
- 回答以工具结果为准；不确定就直说。"""

CHANNEL_HINTS = {
    "cli": "当前在终端里文字对话，可以使用 Markdown。",
    "menubar": "当前在菜单栏弹窗里对话：纯文本、简短，不要使用 Markdown。",
    "voice": ("当前是语音对话：你的回复会被朗读出来。用口语、简短（通常不超过 3 句），不要用 Markdown、列表、表格、"
              "链接和表情；数字和单位用便于朗读的写法。用户的话来自语音识别，可能有同音错字，按最合理的意思理解。"),
    "cron": ("当前是定时任务，在后台无人值守执行：直接完成任务，输出要推送给用户的结果（简洁）。"
             "如果没有值得推送的内容，只输出 [SILENT]。"),
    "briefing": "当前是晨间简报：结果会被朗读并发通知，控制在 150 字以内，口语化，不使用 Markdown。",
}


class PromptBuilder:
    def __init__(self, data_dir: Path, memory: CuratedMemory, skills: SkillLibrary, cfg: dict):
        self.soul_path = data_dir / "SOUL.md"
        self.memory, self.skills, self.cfg = memory, skills, cfg
        self.name = cfg.get("persona_name", "Javis")
        self.title = cfg.get("user_title", "先生")
        self.context_files = [Path(p).expanduser() for p in cfg.get("context_files", [])]

    def ensure_soul(self) -> None:
        """首次运行创建人格文件；已存在则永不覆盖（用户可以随意改）。"""
        if not self.soul_path.exists():
            self.soul_path.write_text(DEFAULT_SOUL.format(name=self.name, title=self.title), encoding="utf-8")

    def soul(self) -> str:
        try:
            text = self.soul_path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text and (problems := scan(text)):
            log.warning("SOUL.md 未通过安全检查（%s），改用内置人格", explain(problems))
            text = ""
        return (text or DEFAULT_SOUL.format(name=self.name, title=self.title))[:MAX_SOUL]

    def _context_files(self) -> str:
        blocks = []
        for p in self.context_files:
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")[:8000]
                if not scan(text):
                    blocks.append(f"### {p.name}\n{text}")
        return "\n\n".join(blocks)

    def build(self, channel: str, now: float | None = None) -> str:
        now = now or time.time()
        lt = time.localtime(now)
        parts = [
            self.soul(),
            TOOL_GUIDANCE,
            "## 长期记忆（会话开始时的快照）\n" + self.memory.snapshot(),
            "## 技能\n执行相关任务前先用 skill_view(name) 加载完整内容。可用技能：\n" + self.skills.index_text(),
        ]
        if ctx := self._context_files():
            parts.append("## 上下文文件\n" + ctx)
        parts.append(f"## 时间\n会话开始于 {time.strftime('%Y-%m-%d %H:%M', lt)}，星期{WEEKDAYS[lt.tm_wday]}"
                     f"（{time.strftime('%Z', lt)}）。")
        if hint := CHANNEL_HINTS.get(channel):
            parts.append("## 当前渠道\n" + hint)
        return "\n\n".join(parts)
