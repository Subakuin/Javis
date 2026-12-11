"""组装各层，提供后台主循环。CLI、菜单栏、语音共用同一个 Javis 实例。

数据目录（默认 ~/.javis）：
    SOUL.md             人格（可随意编辑，永不覆盖）
    memories/           MEMORY.md + USER.md（Hermes 式长期记忆）
    skills/             技能库（内置技能首次运行时同步进来）
    cron/               定时任务 jobs.json 与输出存档
    models/             本地语音模型
    auth/               ChatGPT 登录凭证（目录 0700、文件 0600）
    javis.db            观察时间线、会话全文检索、建议与反馈
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from .agent.assistant import Assistant
from .agent.prompt import PromptBuilder
from .auth.chatgpt import get_auth
from .config import ROOT, auth_dir
from .interaction.notifier import Notifier
from .llm import LLMError, create_provider
from .memory import ActivityTracker, Store
from .memory.curated import CuratedMemory
from .memory.digest import activity_digest, start_of_today, usage_text
from .perception import Sensor
from .proactive import ProactiveEngine, build_triggers
from .proactive.judge import Judge
from .proactive.policy import InterruptPolicy
from .scheduler import CronManager
from .skills import SkillLibrary
from .tools.agent_tools import cron_tool, memory_tool, session_search_tool, skill_tools
from .tools.base import ToolRegistry
from .tools.info import build_info_tools
from .tools.macos_tools import build_macos_tools
from .tools.observe import screen_look_tool, timeline_tool

log = logging.getLogger("javis")


class Javis:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.data_dir = Path(cfg["general"]["data_dir"]).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.data_dir / "javis.db")
        self.sensor = Sensor(cfg["perception"], self.data_dir)
        self.notifier = Notifier(cfg["notify"])
        self.on_suggestion: Callable[[int, str, str], None] | None = None
        self.on_message: Callable[[str, str], None] | None = None  # (标题, 内容) 给菜单栏显示

        # Hermes 式记忆、技能、定时任务
        mcfg = cfg["memory"]
        self.memory = CuratedMemory(self.data_dir / "memories", int(mcfg["memory_char_limit"]),
                                    int(mcfg["user_char_limit"]), mcfg.get("user_profile_enabled", True))
        self.skills = SkillLibrary(self.data_dir / "skills", ROOT / "skills",
                                   external_dirs=[Path(p).expanduser() for p in cfg["skills"].get("external_dirs", [])])
        if synced := self.skills.sync_bundled():
            log.info("已同步内置技能：%s", "、".join(synced))
        self.cron = CronManager(self.data_dir / "cron", run_job=self._run_cron_job, deliver=self._deliver_job)

        # 模型（auth = "chatgpt" 时用 ChatGPT 账号登录，凭证在 <data_dir>/auth）
        self.chatgpt = get_auth(auth_dir(cfg))
        llms = [self._make_llm({"auth_dir": str(self.chatgpt.root), **cfg[key]}, label)
                for key, label in (("llm", "主模型"), ("llm_judge", "评审模型"), ("llm_review", "复盘模型"))]
        self.llm, judge_llm, review_llm = llms
        # 是否在用 ChatGPT 套餐额度（界面上要标出 Using ChatGPT plan）
        self.plan_mode = any(getattr(p, "chatgpt", None) is not None for p in llms)

        # 工具 → 提示词 → 对话编排
        self.registry = self._build_registry()
        self.skills.available_tools = set(self.registry.names()) | ({"web_search"} if self.registry.web_search else set())
        self.prompts = PromptBuilder(self.data_dir, self.memory, self.skills, cfg["agent"])
        self.prompts.ensure_soul()
        self.assistant = Assistant(cfg, self.llm, self.store, self.memory, self.skills, self.registry,
                                   self.prompts, review_llm, context_provider=self.current_context)

        # 主动观察
        pcfg = cfg["proactive"]
        self.engine = ProactiveEngine(
            store=self.store, tracker=ActivityTracker(cfg["perception"]["idle_threshold"]),
            triggers=build_triggers(pcfg), policy=InterruptPolicy(pcfg), judge=Judge(judge_llm, pcfg),
            deliver=self._deliver_suggestion)

        self._tts = None
        self.voice = None
        self._stop = threading.Event()

    @staticmethod
    def _make_llm(cfg: dict, label: str):
        try:
            p = create_provider(cfg)
        except (LLMError, ValueError) as e:
            log.warning("%s初始化失败（%s），回退到 mock", label, e)
            p = create_provider({"provider": "mock"})
        log.info("%s: %s %s", label, p.name, p.model)
        return p

    def _build_registry(self) -> ToolRegistry:
        jcfg = self.cfg["jarvis"]
        blacklist = {a.lower() for a in self.cfg["perception"].get("app_blacklist", [])}
        tools = [memory_tool(self.memory), session_search_tool(self.store), *skill_tools(self.skills),
                 cron_tool(self.cron), timeline_tool(self.store), screen_look_tool(self.data_dir, blacklist),
                 *build_macos_tools(jcfg, lambda msg, title="Javis": self.notifier.notify(msg, title=title)),
                 *build_info_tools(jcfg)]
        llm = self.cfg["llm"]
        web = llm.get("provider") in ("anthropic", "openai_responses") and llm.get("web_search", True)
        return ToolRegistry(tools, web_search=web)

    # ---- 上下文与输出 -------------------------------------------------------------------
    def current_context(self) -> str:
        cur = self.engine.tracker.current
        if not cur or cur.blocked:
            return ""
        return f"{cur.app} — {cur.title or '(无标题)'}（已 {cur.duration / 60:.0f} 分钟）"

    @property
    def tts(self):
        if self._tts is None:
            from .voice.tts import create_tts

            self._tts = create_tts(self.cfg["voice"])
        return self._tts

    def speak(self, text: str, block: bool = False) -> None:
        from .voice.tts import clean_for_speech

        try:
            self.tts.speak(clean_for_speech(text, int(self.cfg["voice"].get("max_spoken_chars", 400))), block=block)
        except Exception as e:  # noqa: BLE001
            log.warning("播报失败：%s", e)

    def _voice_on(self) -> bool:
        return bool(self.voice and self.voice.running) or self.cfg["voice"].get("speak_when_idle", False)

    def _emit(self, title: str, message: str) -> None:
        if self.on_message:
            self.on_message(title, message)

    def _deliver_suggestion(self, sid: int, trigger: str, message: str) -> None:
        self.notifier.notify(message, subtitle="主动建议")
        if self.cfg["voice"].get("speak_suggestions", True) and self._voice_on():
            self.speak(message)
        self._emit("主动建议", message)
        if self.on_suggestion:
            self.on_suggestion(sid, trigger, message)

    def _run_cron_job(self, job: dict) -> str:
        return self.assistant.run_task(job["prompt"], channel="cron", skills=job.get("skills"))

    def _deliver_job(self, job: dict, output: str) -> None:
        mode = job.get("deliver", "notify")
        if mode in ("notify", "both"):
            self.notifier.notify(output, title=f"Javis · {job['name']}")
        if mode in ("voice", "both"):
            self.speak(output)
        self._emit(job["name"], output)

    # ---- 晨间简报 -----------------------------------------------------------------------
    def briefing(self, deliver: bool = True) -> str:
        text = self.assistant.briefing()
        if deliver:
            self.notifier.notify(text, title="Javis · 晨间简报")
            self.speak(text)
            self._emit("晨间简报", text)
        return text

    def _maybe_briefing(self, snap) -> None:
        b = self.cfg["jarvis"]
        today = time.strftime("%Y-%m-%d")
        if not b.get("briefing", True) or snap.idle > 60 or time.localtime().tm_hour < int(b.get("briefing_hour", 6)):
            return
        if self.store.kv_get("briefing_date") == today:
            return
        self.store.kv_set("briefing_date", today)
        threading.Thread(target=self.briefing, daemon=True, name="javis-briefing").start()

    def daily_summary(self) -> str:
        secs = time.time() - start_of_today()
        return self.assistant.daily_summary(activity_digest(self.store, secs, 80), usage_text(self.store, secs))

    # ---- 语音 ---------------------------------------------------------------------------
    def ensure_voice(self):
        if self.voice is None:
            from .interaction.approver import dialog_approver
            from .voice.loop import VoiceLoop

            def ask(text: str) -> str:
                return self.assistant.chat(text, channel="voice", approver=dialog_approver)

            def long_reply(reply: str) -> None:
                self.notifier.notify(reply, title="Javis")
                self._emit("Javis", reply)

            self.voice = VoiceLoop(self.cfg["voice"], self.data_dir, ask, self.tts, long_reply)
        return self.voice

    # ---- 控制 ---------------------------------------------------------------------------
    def toggle_pause(self) -> bool:
        self.engine.paused = not self.engine.paused
        log.info("观察已%s", "暂停" if self.engine.paused else "恢复")
        return self.engine.paused

    def feedback_last(self, value: int) -> bool:
        last = self.store.last_delivered()
        if not last:
            return False
        self.store.set_feedback(last["id"], value)
        self.engine.refresh_feedback()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self.voice:
            self.voice.stop()

    # ---- 主循环 -------------------------------------------------------------------------
    def run_forever(self) -> None:
        tick = self.cfg["general"]["tick_seconds"]
        log.info("Javis 开始观察（每 %ss 采样一次，数据目录 %s）", tick, self.data_dir)
        if self.cfg["voice"].get("enabled"):
            try:
                self.ensure_voice().start()
            except Exception as e:  # noqa: BLE001
                log.warning("语音未启动：%s", e)
        last_cleanup = last_cron = 0.0
        while not self._stop.is_set():
            t0 = time.time()
            try:
                if not self.engine.paused:
                    snap = self.sensor.sample()
                    self.engine.tick(snap)
                    self._maybe_briefing(snap)
                if t0 - last_cron >= 30:
                    self.cron.tick(t0)
                    last_cron = t0
            except Exception:  # noqa: BLE001 - 主循环永不因单次异常退出
                log.exception("tick 出错")
            if t0 - last_cleanup > 3600:
                self._cleanup_screenshots()
                last_cleanup = t0
            self._stop.wait(max(0.0, tick - (time.time() - t0)))
        self.flush()
        log.info("Javis 已停止")

    def flush(self) -> None:
        """退出前把正在进行的活动段落库，避免丢失最后一段。"""
        cur = self.engine.tracker.current
        if cur and cur.duration >= 1:
            self.store.add_activity(cur)
        self.engine.tracker.current = None

    def _cleanup_screenshots(self) -> None:
        days = self.cfg["perception"].get("retention_days", 3)
        root = self.data_dir / "screenshots"
        if not root.exists():
            return
        cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
        for d in root.iterdir():
            if d.is_dir() and d.name.isdigit() and d.name < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        look = root / "look"
        if look.exists():
            for f in look.iterdir():
                if f.stat().st_mtime < time.time() - days * 86400:
                    f.unlink(missing_ok=True)
