"""打扰策略：决定"现在适不适合开口"。这是主动式 Agent 不招人烦的关键。

- 全局最小间隔 + 每小时上限
- 同一触发器冷却
- 专注状态下提高门槛
- 用户反馈自适应：被点"没用"多的触发器权重下降
"""
from __future__ import annotations

from collections import deque

from .triggers import Candidate, Context


class InterruptPolicy:
    def __init__(self, cfg: dict):
        self.min_interval = cfg.get("min_interval_minutes", 10) * 60
        self.max_per_hour = cfg.get("max_per_hour", 3)
        self.trigger_cooldown = cfg.get("trigger_cooldown_minutes", 45) * 60
        self.threshold = cfg.get("threshold", 0.4)
        self.focus_apps = {a.lower() for a in cfg.get("focus_apps", [])}
        self.focus_bonus = cfg.get("focus_threshold_bonus", 0.2)
        self._history: deque[float] = deque()
        self._last_by_trigger: dict[str, float] = {}
        self.feedback: dict[str, tuple[int, int]] = {}

    def weight(self, trigger: str) -> float:
        up, down = self.feedback.get(trigger, (0, 0))
        return 2 * (up + 1) / (up + down + 2)  # 无反馈时为 1.0，范围 (0, 2)

    def in_focus(self, ctx: Context) -> bool:
        cur = ctx.current
        return bool(cur and cur.app.lower() in self.focus_apps
                    and cur.duration > 15 * 60 and ctx.idle < 30)

    def effective_threshold(self, ctx: Context) -> float:
        return self.threshold + (self.focus_bonus if self.in_focus(ctx) else 0)

    def score(self, cand: Candidate) -> float:
        return cand.priority * self.weight(cand.trigger)

    def allow(self, cand: Candidate, ctx: Context) -> tuple[bool, str]:
        now = ctx.now
        while self._history and now - self._history[0] > 3600:
            self._history.popleft()
        if now - self._last_by_trigger.get(cand.trigger, -1e18) < self.trigger_cooldown:
            return False, "trigger_cooldown"
        if self._history and now - self._history[-1] < self.min_interval:
            return False, "global_interval"
        if len(self._history) >= self.max_per_hour:
            return False, "hourly_cap"
        if self.score(cand) < self.effective_threshold(ctx):
            return False, "below_threshold"
        return True, "ok"

    def mark_considered(self, cand: Candidate, now: float) -> None:
        """无论最终是否发出，同一触发器进入冷却，避免每个 tick 重复评审。"""
        self._last_by_trigger[cand.trigger] = now

    def mark_delivered(self, now: float) -> None:
        self._history.append(now)
