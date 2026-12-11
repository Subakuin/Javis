"""感知层统一出口：每个 tick 产出一个 Snapshot。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import macos, ocr


@dataclass
class Snapshot:
    ts: float
    app: str
    title: str
    idle: float
    screenshot: str | None = None
    screen_text: str = ""
    blocked: bool = False  # 命中隐私黑名单：只记录"在用敏感应用"，不记录内容
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.app, self.title)


class Sensor:
    def __init__(self, cfg: dict, data_dir: Path):
        self.cfg = cfg
        self.shot_dir = data_dir / "screenshots"
        self.blacklist = {a.lower() for a in cfg.get("app_blacklist", [])}
        self._last_key: tuple[str, str] | None = None
        self._last_shot_ts = 0.0

    def sample(self) -> Snapshot:
        now = time.time()
        app, title = macos.frontmost_window()
        snap = Snapshot(ts=now, app=app or "unknown", title=title, idle=macos.idle_seconds())

        if snap.app.lower() in self.blacklist:
            snap.title, snap.blocked = "", True
            self._last_key = snap.key
            return snap

        # 截屏策略：窗口切换时立即截，否则按最小间隔截，避免存储与成本爆炸
        if self.cfg.get("screenshot", True) and snap.idle < 60:
            changed = snap.key != self._last_key
            interval = self.cfg.get("screenshot_interval", 60)
            if changed or now - self._last_shot_ts >= interval:
                path = self.shot_dir / time.strftime("%Y%m%d") / f"{int(now)}.jpg"
                ok, image = macos.screenshot(path)
                if ok:
                    snap.screenshot = str(path)
                    self._last_shot_ts = now
                    if self.cfg.get("ocr", True) and ocr.available():  # 有内存里的图就直接识别，不再读文件
                        snap.screen_text = ocr.recognize_image(image) if image is not None else ocr.recognize_text(path)

        self._last_key = snap.key
        return snap
