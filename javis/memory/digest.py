"""把活动时间线整理成给人/模型看的文本。"""
from __future__ import annotations

import time
from collections import defaultdict

from .store import Store


def start_of_today() -> float:
    return time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))


def activity_digest(store: Store, seconds: float, limit: int = 40) -> str:
    acts = [a for a in store.recent_activities(seconds) if a.duration >= 10]
    lines = [f"{time.strftime('%H:%M', time.localtime(a.start))} {a.describe()}" for a in acts[-limit:]]
    return "\n".join(lines) or "（暂无活动记录）"


def app_usage(store: Store, seconds: float) -> list[tuple[str, float]]:
    usage: dict[str, float] = defaultdict(float)
    for a in store.recent_activities(seconds):
        usage[a.app] += a.duration
    return sorted(usage.items(), key=lambda kv: kv[1], reverse=True)


def usage_text(store: Store, seconds: float, top: int = 10) -> str:
    return "\n".join(f"- {app}: {d / 60:.0f} 分钟" for app, d in app_usage(store, seconds)[:top])
