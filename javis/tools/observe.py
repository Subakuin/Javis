"""观察类工具：活动时间线、看屏幕。"""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from ..memory.store import Store
from ..perception import macos, ocr
from .base import Tool, ToolContext, ToolResult


def _day_range(date: str) -> tuple[float, float]:
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if date in ("", "today", "今天"):
        start = today
    elif date in ("yesterday", "昨天"):
        start = today - timedelta(days=1)
    else:
        start = datetime.strptime(date, "%Y-%m-%d")
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def timeline_tool(store: Store) -> Tool:
    def handler(args: dict, ctx: ToolContext) -> ToolResult:
        if args.get("date"):
            start, end = _day_range(args["date"])
        else:
            end = time.time()
            start = end - int(args.get("minutes", 60)) * 60
        acts = [a for a in store.activities_between(start, end, args.get("keyword", "")) if a.duration >= 10]
        usage: dict[str, float] = defaultdict(float)
        for a in acts:
            usage[a.app] += a.duration
        lines = [f"{time.strftime('%H:%M', time.localtime(a.start))} {a.describe()}" for a in acts[-60:]]
        top = [f"{app}: {d / 60:.0f} 分钟" for app, d in sorted(usage.items(), key=lambda kv: -kv[1])[:8]]
        if not lines:
            return ToolResult("这段时间没有记录到活动（Javis 可能没在运行或用户不在电脑前）。")
        return ToolResult("【应用时长】\n" + "\n".join(top) + "\n\n【活动时间线】\n" + "\n".join(lines))

    return Tool(
        name="timeline",
        toolset="observe",
        description=("查询 Javis 观察到的电脑活动（应用、窗口标题、时长）。回答'我刚才/今天/昨天在做什么''花了多少时间'。"
                     "参数：minutes 最近 N 分钟（默认 60），或 date=today/yesterday/YYYY-MM-DD；keyword 过滤。"),
        parameters={"type": "object", "properties": {
            "minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
            "date": {"type": "string"}, "keyword": {"type": "string"}}},
        handler=handler,
    )


def screen_look_tool(data_dir: Path, blacklist: set[str]) -> Tool:
    def handler(args: dict, ctx: ToolContext) -> ToolResult:
        app, title = macos.frontmost_window()
        if app.lower() in blacklist:
            return ToolResult.error(f"当前前台是隐私应用（{app}），不截屏。")
        path = data_dir / "screenshots" / "look" / f"{int(time.time())}.jpg"
        ok, image = macos.screenshot(path)
        if not ok:
            return ToolResult.error("截屏失败：请在 系统设置 → 隐私与安全性 → 屏幕录制 中允许运行 Javis 的程序")
        text = ""
        if ocr.available():
            text = ocr.recognize_image(image, 3000) if image is not None else ocr.recognize_text(path, max_chars=3000)
        head = f"前台：{app} — {title or '(无标题)'}\n"
        return ToolResult(head + (f"屏幕文字（OCR）：\n{text}" if text else "（未启用 OCR，请直接看截图）"),
                          images=[str(path)])

    return Tool(
        name="screen_look",
        toolset="observe",
        description="截取当前屏幕，返回前台应用、OCR 文字和截图（你能直接看图）。用于'看看我的屏幕''这个报错怎么回事'。",
        parameters={"type": "object", "properties": {}},
        handler=handler,
    )
