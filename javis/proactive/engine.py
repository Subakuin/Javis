"""主动引擎：串起 感知 → 活动压缩 → 记忆 → 触发器 → 策略 → LLM 评审 → 交付。"""
from __future__ import annotations

import logging
from typing import Callable

from ..memory import ActivityTracker, Store
from ..perception import Snapshot
from .judge import Judge
from .policy import InterruptPolicy
from .triggers import Context, Trigger

log = logging.getLogger(__name__)

Deliver = Callable[[int, str, str], None]  # (suggestion_id, trigger, message)


class ProactiveEngine:
    def __init__(self, store: Store, tracker: ActivityTracker, triggers: list[Trigger],
                 policy: InterruptPolicy, judge: Judge, deliver: Deliver, window_minutes: int = 90):
        self.store, self.tracker = store, tracker
        self.triggers, self.policy, self.judge = triggers, policy, judge
        self.deliver = deliver
        self.window = window_minutes * 60
        self.paused = False
        self.policy.feedback = store.feedback_stats()

    def refresh_feedback(self) -> None:
        self.policy.feedback = self.store.feedback_stats()

    def tick(self, snap: Snapshot) -> None:
        finished = self.tracker.update(snap)
        if finished and finished.duration >= 1:
            self.store.add_activity(finished)
            log.debug("活动结束: %s", finished.describe())

        if self.paused:
            return
        acts = self.store.recent_activities(self.window, now=snap.ts)
        if self.tracker.current:
            acts.append(self.tracker.current)
        ctx = Context(now=snap.ts, activities=acts, idle=snap.idle)
        self.evaluate(ctx)

    def evaluate(self, ctx: Context) -> None:
        cands = [c for t in self.triggers if (c := self._safe_check(t, ctx))]
        cands.sort(key=self.policy.score, reverse=True)
        for cand in cands:
            ok, why = self.policy.allow(cand, ctx)
            if not ok:
                log.debug("候选 %s 被策略拦截: %s", cand.trigger, why)
                continue
            self.policy.mark_considered(cand, ctx.now)
            speak, score, msg = self.judge.decide(cand, ctx, self.policy.in_focus(ctx))
            sid = self.store.add_suggestion(cand.trigger, msg, score, speak)
            if speak:
                self.policy.mark_delivered(ctx.now)
                log.info("主动开口 [%s] %.2f: %s", cand.trigger, score, msg)
                self.deliver(sid, cand.trigger, msg)
                return  # 一个 tick 最多说一句
            log.info("LLM 判定不开口 [%s] %.2f", cand.trigger, score)

    @staticmethod
    def _safe_check(t: Trigger, ctx: Context):
        try:
            return t.check(ctx)
        except Exception:  # noqa: BLE001 - 单个触发器出错不影响整体
            log.exception("触发器 %s 出错", t.name)
            return None
