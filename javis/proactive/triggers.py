"""触发器：便宜的规则，负责发现"可能值得开口"的时刻。

触发器只产出候选（Candidate），是否真的打扰用户由 policy + judge 决定。
新增能力 = 新写一个 Trigger 子类并加入 build_triggers()。
"""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..memory import Activity


@dataclass
class Context:
    now: float
    activities: list[Activity]  # 最近窗口内的活动段（含当前正在进行的一段，位于末尾）
    idle: float

    @property
    def current(self) -> Activity | None:
        return self.activities[-1] if self.activities else None

    def within(self, seconds: float) -> list[Activity]:
        return [a for a in self.activities if a.end >= self.now - seconds]


@dataclass
class Candidate:
    trigger: str
    reason: str  # 给 LLM 和日志看的触发原因
    priority: float  # 0~1，规则自评的重要程度
    fallback_message: str  # LLM 不可用时直接展示的文案
    images: list[str] = field(default_factory=list)


class Trigger(ABC):
    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    @abstractmethod
    def check(self, ctx: Context) -> Candidate | None: ...


def _mins(sec: float) -> int:
    return int(sec // 60)


class StuckOnErrorTrigger(Trigger):
    """在同一个窗口里长时间面对报错 → 可能卡住了。"""
    name = "stuck_on_error"
    _ERR = re.compile(r"error|exception|traceback|failed|failure|panic|fatal|报错|错误|失败|异常", re.I)

    def check(self, ctx):
        cur = ctx.current
        if not cur or cur.blocked or ctx.idle > 120:
            return None
        if cur.duration < self.cfg.get("stuck_minutes", 10) * 60:
            return None
        hay = f"{cur.title}\n{cur.screen_text}"
        m = self._ERR.search(hay)
        if not m:
            return None
        return Candidate(
            self.name,
            f"用户在「{cur.app} - {cur.title}」停留了 {_mins(cur.duration)} 分钟，屏幕上出现了 “{m.group(0)}”，可能卡在一个错误上",
            0.8,
            f"你在 {cur.app} 里对着报错已经 {_mins(cur.duration)} 分钟了，要不要我帮你看看？",
            images=cur.screenshots[-1:],
        )


class ContextSwitchTrigger(Trigger):
    """短时间内频繁切换窗口 → 注意力分散或在找东西。"""
    name = "context_switch"

    def check(self, ctx):
        win = self.cfg.get("switch_window_minutes", 10) * 60
        recent = ctx.within(win)
        apps = {a.app for a in recent}
        if len(recent) >= self.cfg.get("switch_threshold", 30) and len(apps) >= 4:
            return Candidate(
                self.name,
                f"过去 {_mins(win)} 分钟切换了 {len(recent)} 次窗口，涉及 {len(apps)} 个应用：{', '.join(sorted(apps)[:6])}",
                0.5,
                f"过去 {_mins(win)} 分钟你切了 {len(recent)} 次窗口，是在找什么东西吗？需要的话我可以帮你整理一下。",
            )
        return None


class PingPongTrigger(Trigger):
    """在两个窗口间反复来回 → 可能在手动搬运数据，可建议自动化/分屏。"""
    name = "ping_pong"

    def check(self, ctx):
        recent = [a for a in ctx.within(10 * 60) if not a.blocked]
        if len(recent) < 8:
            return None
        keys = [(a.app, a.title) for a in recent[-8:]]
        a, b = keys[-1], keys[-2]
        if a != b and all(k == (a if i % 2 == 0 else b) for i, k in enumerate(reversed(keys))):
            return Candidate(
                self.name,
                f"用户在「{a[0]}」和「{b[0]}」之间反复来回切换了 8 次，可能在手动复制粘贴或对照信息",
                0.55,
                f"你在 {a[0]} 和 {b[0]} 之间来回切了很多次，这件事也许可以自动化，或者试试分屏？",
            )
        return None


class LongSessionTrigger(Trigger):
    """连续工作过久 → 提醒休息。"""
    name = "long_session"

    def check(self, ctx):
        limit = self.cfg.get("break_minutes", 50) * 60
        gap = self.cfg.get("idle_gap_minutes", 5) * 60
        acts = sorted(ctx.activities, key=lambda a: a.start)
        if not acts or ctx.idle > 60:
            return None
        start = acts[-1].start
        for prev in reversed(acts[:-1]):
            if start - prev.end > gap:
                break
            start = prev.start
        span = ctx.now - start
        if span >= limit:
            return Candidate(
                self.name,
                f"用户已经连续工作约 {_mins(span)} 分钟没有休息",
                0.45,
                f"你已经连续工作 {_mins(span)} 分钟了，起来活动一下、喝口水吧。",
            )
        return None


class DistractionTrigger(Trigger):
    """在娱乐/社交内容上花了较长时间。"""
    name = "distraction"

    def check(self, ctx):
        kws = [k.lower() for k in self.cfg.get("distraction_keywords", [])]
        if not kws:
            return None
        win = self.cfg.get("distraction_window_minutes", 30) * 60
        spent = sum(
            a.duration for a in ctx.within(win)
            if any(k in f"{a.app} {a.title}".lower() for k in kws)
        )
        if spent >= self.cfg.get("distraction_minutes", 20) * 60:
            return Candidate(
                self.name,
                f"过去 {_mins(win)} 分钟里约有 {_mins(spent)} 分钟在娱乐/社交内容上",
                0.4,
                f"最近半小时有 {_mins(spent)} 分钟在刷内容，要不要回到手头的任务上？",
            )
        return None


class LateNightTrigger(Trigger):
    name = "late_night"

    def check(self, ctx):
        hour = time.localtime(ctx.now).tm_hour
        start, end = self.cfg.get("late_night_hours", [23, 5])
        late = hour >= start or hour < end
        if late and ctx.idle < 60 and ctx.current:
            return Candidate(self.name, f"现在是 {hour} 点，用户仍在使用电脑", 0.45,
                             "已经很晚了，早点休息吧，明天效率会更高。")
        return None


class BatteryTrigger(Trigger):
    """电量低且未接电源（贾维斯式的"先生，电量只剩 10%"）。"""
    name = "battery_low"

    def __init__(self, cfg):
        super().__init__(cfg)
        self._checked, self._value = 0.0, (None, "")

    def check(self, ctx):
        from ..tools.macos_tools import battery

        if ctx.now - self._checked > 60:
            self._checked, self._value = ctx.now, battery()
        pct, state = self._value
        if pct is None or "discharging" not in state or pct > self.cfg.get("battery_warning", 15):
            return None
        return Candidate(self.name, f"电池电量只剩 {pct}%，且没有接电源", 0.75,
                         f"电量只剩 {pct}% 了，记得接上电源。")


ALL_TRIGGERS: dict[str, type[Trigger]] = {
    t.name: t for t in [StuckOnErrorTrigger, ContextSwitchTrigger, PingPongTrigger,
                        LongSessionTrigger, DistractionTrigger, LateNightTrigger, BatteryTrigger]
}


def build_triggers(cfg: dict) -> list[Trigger]:
    enabled = cfg.get("enabled", list(ALL_TRIGGERS))
    return [ALL_TRIGGERS[n](cfg) for n in enabled if n in ALL_TRIGGERS]
