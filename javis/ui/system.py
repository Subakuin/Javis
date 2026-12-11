"""macOS 系统相关的小工具：权限状态、打开系统设置、登录项、打开文件。

权限状态用系统 API 直接查（ctypes / PyObjC），不会弹出授权框；只有 request_* 才会触发系统授权提示。
注意：权限属于「启动 Javis 的应用」——从 Javis.app 打开时是 Javis，从终端运行时是「终端」。
"""
from __future__ import annotations

import ctypes
import os
import plistlib
import re
import subprocess
from functools import lru_cache
from pathlib import Path

_AS = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CG = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
PRIVACY_PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}


def host_name() -> str:
    return "Javis" if os.environ.get("JAVIS_APP") == "1" else "终端（或当前运行 Javis 的程序）"


def _c_bool(lib_path: str, func: str) -> bool | None:
    try:
        fn = getattr(ctypes.cdll.LoadLibrary(lib_path), func)
    except (OSError, AttributeError):
        return None
    fn.restype = ctypes.c_bool
    return bool(fn())


def accessibility_trusted() -> bool | None:
    return _c_bool(_AS, "AXIsProcessTrusted")


def screen_recording_allowed() -> bool | None:
    return _c_bool(_CG, "CGPreflightScreenCaptureAccess")


def request_screen_recording() -> bool | None:
    return _c_bool(_CG, "CGRequestScreenCaptureAccess")  # 未决定时弹出系统授权框


def _osascript(script: str, timeout: float = 8) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=timeout)


def automation_allowed() -> bool | None:
    """能否控制 System Events（只有没装 PyObjC、退回 osascript 读取前台窗口时才用到）。还没决定时会弹出授权框。"""
    try:
        r = _osascript('tell application "System Events" to get name of first process whose frontmost is true')
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 0:
        return True
    return False if "-1743" in r.stderr else None  # -1743：用户不允许自动化


def microphone_status() -> str:
    """authorized | denied | restricted | not_determined | unknown（不弹授权框）。"""
    try:
        import objc

        ns: dict = {}
        objc.loadBundle("AVFoundation", ns, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
        status = int(ns["AVCaptureDevice"].authorizationStatusForMediaType_("soun"))  # AVMediaTypeAudio
    except Exception:  # noqa: BLE001
        return "unknown"
    return {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized"}.get(status, "unknown")


def has_microphone() -> bool | None:
    try:
        import sounddevice as sd

        sd.query_devices(kind="input")
        return True
    except ImportError:
        return None
    except Exception:  # noqa: BLE001
        return False


def request_microphone() -> str:
    """短暂打开一次麦克风：还没决定时触发系统授权框。"""
    try:
        import sounddevice as sd

        with sd.InputStream(channels=1, samplerate=16000):
            pass
    except ImportError:
        return "没有安装语音依赖：pip install -r requirements-voice.txt"
    except Exception as e:  # noqa: BLE001
        return f"无法打开麦克风：{e}"
    return ""


def open_privacy_pane(kind: str) -> None:
    subprocess.run(["/usr/bin/open", PRIVACY_PANES[kind]], check=False)


def open_path(path: Path, *, text: bool = False, reveal: bool = False) -> None:
    args = ["/usr/bin/open"] + (["-t"] if text else []) + (["-R"] if reveal else []) + [str(path)]
    subprocess.run(args, check=False)


def open_url(url: str) -> None:
    subprocess.run(["/usr/bin/open", url], check=False)


# ---- 开机启动：~/Library/LaunchAgents 里的一个 plist（登录时由 launchd 启动 Javis.app）------------
AGENT_LABEL = "local.javis.desktop"


def launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"


def login_item_enabled() -> bool:
    return launch_agent_path().exists()


def set_login_item(app_path: Path, enabled: bool) -> str:
    """返回错误信息；成功返回空字符串。下次登录 macOS 时生效（系统会提示「已添加后台项目」）。"""
    path = launch_agent_path()
    try:
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as f:
                plistlib.dump({"Label": AGENT_LABEL, "ProgramArguments": [str(app_path / "Contents" / "MacOS" / "Javis")],
                               "RunAtLoad": True, "ProcessType": "Interactive",
                               "LimitLoadToSessionType": "Aqua"}, f)
        else:
            path.unlink(missing_ok=True)
    except OSError as e:
        return str(e)
    return ""


@lru_cache(maxsize=1)
def say_voices() -> tuple[str, ...]:
    """系统朗读语音里的中文和英文音色名。"""
    try:
        out = subprocess.run(["/usr/bin/say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ()
    voices = []
    for line in out.splitlines():
        m = re.match(r"^(.+?)\s{2,}(zh_|en_)\w+", line)
        if m:
            voices.append(m.group(1).strip())
    return tuple(dict.fromkeys(voices))
