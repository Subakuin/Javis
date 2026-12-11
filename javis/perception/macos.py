"""macOS 原生感知：全部调用系统自带命令，零第三方依赖。

- 前台应用 / 窗口标题：osascript + System Events（需「辅助功能/自动化」权限）
- 空闲时长：ioreg 的 HIDIdleTime（无需权限）
- 截屏：screencapture（需「屏幕录制」权限）
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_FRONT_SCRIPT = '''
tell application "System Events"
    set frontProc to first application process whose frontmost is true
    set appName to name of frontProc
    set winTitle to ""
    try
        set winTitle to name of front window of frontProc
    end try
end tell
return appName & "\\n" & winTitle
'''


def _run(cmd: list[str], timeout: float = 3.0) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def frontmost_window() -> tuple[str, str]:
    """返回 (应用名, 窗口标题)。拿不到权限时返回 ("", "")。"""
    out = _run(["osascript", "-e", _FRONT_SCRIPT])
    if not out:
        return "", ""
    app, _, title = out.rstrip("\n").partition("\n")
    return app.strip(), title.strip()


_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def idle_seconds() -> float:
    """距离上次键鼠操作的秒数。"""
    out = _run(["ioreg", "-c", "IOHIDSystem", "-d", "4"])
    if not out:
        return 0.0
    m = _IDLE_RE.search(out)
    return int(m.group(1)) / 1e9 if m else 0.0


def capture_screen(path: Path, scale_width: int = 1280) -> bool:
    """静默截取主屏到 path（jpg），并缩小以节省存储和 token。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if _run(["screencapture", "-x", "-t", "jpg", str(path)], timeout=5) is None:
        return False
    if not path.exists() or path.stat().st_size == 0:
        return False
    _run(["sips", "--resampleWidth", str(scale_width), str(path)], timeout=5)
    return True
