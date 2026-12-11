"""理解层（规则版）：把高频 Snapshot 压缩成"活动段"。

同一 (应用, 窗口标题) 的连续采样合并成一个 Activity；切换窗口或长时间空闲时结束当前段。
这是控制成本的关键：下游 LLM 只看活动段，不看海量原始采样。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..perception import Snapshot


@dataclass
class Activity:
    app: str
    title: str
    start: float
    end: float
    blocked: bool = False
    screenshots: list[str] = field(default_factory=list)
    screen_text: str = ""
    id: int | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    def describe(self) -> str:
        mins = self.duration / 60
        if self.blocked:
            return f"[{self.app}] (隐私应用，内容未记录) {mins:.1f} 分钟"
        return f"[{self.app}] {self.title or '(无标题)'} {mins:.1f} 分钟"


class ActivityTracker:
    def __init__(self, idle_threshold: float = 300):
        self.idle_threshold = idle_threshold
        self.current: Activity | None = None

    def update(self, snap: Snapshot) -> Activity | None:
        """喂入一个采样；若有活动段结束则返回它。"""
        if snap.idle >= self.idle_threshold:
            return self._close(snap.ts - snap.idle)

        finished = None
        if self.current and (self.current.app, self.current.title) != snap.key:
            finished = self._close(snap.ts)

        if self.current is None:
            self.current = Activity(snap.app, snap.title, snap.ts, snap.ts, blocked=snap.blocked)
        self.current.end = snap.ts
        if snap.screenshot:
            self.current.screenshots.append(snap.screenshot)
        if snap.screen_text:
            self.current.screen_text = snap.screen_text  # 保留最新一帧的文字
        return finished

    def _close(self, end: float) -> Activity | None:
        act, self.current = self.current, None
        if act:
            act.end = max(act.start, min(act.end, end))
        return act
