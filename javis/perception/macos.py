"""macOS 原生感知。

装了 PyObjC（见 requirements.txt）时，全部在进程里直接调用系统接口，不启动外部程序：
- 前台应用：NSWorkspace（不需要权限）
- 窗口标题：辅助功能接口（需「辅助功能」权限）；没有这个权限时从窗口列表里读（需「屏幕录制」权限）
- 空闲时长：Quartz 的 CGEventSourceSecondsSinceLastEventType（不需要权限）
- 截屏：ScreenCaptureKit 直接截成目标宽度，图片留在内存里做 OCR，再存成 JPEG（需「屏幕录制」权限；不截 Javis 自己的窗口）

没装 PyObjC 时退回系统自带的命令：osascript + System Events、ioreg、screencapture + sips。
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from contextlib import nullcontext
from pathlib import Path

log = logging.getLogger(__name__)

try:  # pragma: no cover - 依赖本机环境
    import objc  # type: ignore
    import Quartz  # type: ignore
    from AppKit import NSWorkspace  # type: ignore
    from Foundation import NSURL, NSDate, NSDefaultRunLoopMode, NSRunLoop, NSThread  # type: ignore

    _NATIVE = True
except Exception:  # noqa: BLE001
    _NATIVE = False

try:  # pragma: no cover
    import ApplicationServices as _AX  # type: ignore
except Exception:  # noqa: BLE001
    _AX = None

try:  # pragma: no cover
    import ScreenCaptureKit as _SCK  # type: ignore
except Exception:  # noqa: BLE001
    _SCK = None

JPEG_QUALITY = 0.75
AX_RECHECK_SECONDS = 30  # 多久重新看一次「辅助功能」权限（用户可能刚在系统设置里打开）
_warned: set[str] = set()
_ax_state = {"trusted": False, "checked": float("-inf")}
_screen_asked = False


def _warn_once(key: str, message: str, **kwargs) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(message, **kwargs)


def _pool():
    """后台线程长时间运行：每次调用系统接口都放进自己的自动释放池，用完就释放，内存不会越积越多。"""
    return objc.autorelease_pool() if _NATIVE else nullcontext()


def _run(cmd: list[str], timeout: float = 3.0) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


# ---- 前台应用和窗口标题 ------------------------------------------------------------------------
def frontmost_window() -> tuple[str, str]:
    """返回 (应用名, 窗口标题)；拿不到时返回 ("", "")。

    应用名是可执行文件名（比如「企业微信」「wpsoffice」），和以前 System Events 给的一样，
    历史记录、统计和隐私黑名单都按它匹配。
    """
    if _NATIVE:
        try:
            with _pool():
                return _front_native()
        except Exception:  # noqa: BLE001
            _warn_once("front", "读取前台窗口失败，改用 osascript", exc_info=True)
    return _front_osascript()


def _front_native() -> tuple[str, str]:
    if NSThread.isMainThread() and NSRunLoop.currentRunLoop().currentMode() is None:
        # 主线程没在跑事件循环（终端模式）：先处理积压的系统通知，NSWorkspace 给的前台应用才是最新的
        for _ in range(10):
            if not NSRunLoop.currentRunLoop().runMode_beforeDate_(NSDefaultRunLoopMode, NSDate.date()):
                break
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return "", ""
    exe = app.executableURL()
    name = str(exe.lastPathComponent()) if exe is not None else str(app.localizedName() or "")
    pid = int(app.processIdentifier())
    title = _ax_title(pid) if _ax_trusted() else ""
    return name, title or _window_list_title(pid)


def _ax_trusted() -> bool:
    if _AX is None:
        return False
    now = time.monotonic()
    if now - _ax_state["checked"] >= AX_RECHECK_SECONDS:
        _ax_state.update(trusted=bool(_AX.AXIsProcessTrusted()), checked=now)
    return bool(_ax_state["trusted"])


def _ax_title(pid: int) -> str:
    """前台应用当前焦点窗口的标题（辅助功能接口）。"""
    app = _AX.AXUIElementCreateApplication(pid)
    _AX.AXUIElementSetMessagingTimeout(app, 0.5)  # 前台应用卡住时最多等半秒
    err, window = _AX.AXUIElementCopyAttributeValue(app, _AX.kAXFocusedWindowAttribute, None)
    if err or window is None:
        return ""
    err, title = _AX.AXUIElementCopyAttributeValue(window, _AX.kAXTitleAttribute, None)
    return str(title).strip() if not err and title else ""


def _window_list_title(pid: int) -> str:
    """前台应用最前面那个普通窗口的标题。没有「屏幕录制」权限时系统不给窗口标题，返回空。"""
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for window in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or ():
        if window.get("kCGWindowOwnerPID") == pid and window.get("kCGWindowLayer") == 0:
            return str(window.get("kCGWindowName") or "").strip()
    return ""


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


def _front_osascript() -> tuple[str, str]:
    out = _run(["osascript", "-e", _FRONT_SCRIPT])
    if not out:
        return "", ""
    app, _, title = out.rstrip("\n").partition("\n")
    return app.strip(), title.strip()


# ---- 空闲时长 ---------------------------------------------------------------------------------
def idle_seconds() -> float:
    """距离上次键盘、鼠标、触控板操作的秒数。"""
    if _NATIVE:
        try:
            return float(Quartz.CGEventSourceSecondsSinceLastEventType(
                Quartz.kCGEventSourceStateHIDSystemState, Quartz.kCGAnyInputEventType))
        except Exception:  # noqa: BLE001
            _warn_once("idle", "读取空闲时长失败，改用 ioreg", exc_info=True)
    return _idle_ioreg()


_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def _idle_ioreg() -> float:
    out = _run(["ioreg", "-c", "IOHIDSystem", "-d", "4"])
    if not out:
        return 0.0
    m = _IDLE_RE.search(out)
    return int(m.group(1)) / 1e9 if m else 0.0


# ---- 截屏 -------------------------------------------------------------------------------------
def screenshot(path: Path, scale_width: int = 1280):
    """静默截取主屏，缩到 scale_width 宽，存成 JPEG 到 path。返回 (是否成功, 内存里的图片)。

    走 ScreenCaptureKit 时图片是 CGImage，OCR 直接用它，不用再读一遍文件；走命令行截屏时图片为 None。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if _NATIVE:
        if not _screen_allowed():
            return False, None
        if _SCK is not None and hasattr(_SCK, "SCScreenshotManager"):  # macOS 14 起才有
            try:
                with _pool():
                    image = _sck_capture(scale_width)
                    if image is not None and _write_jpeg(image, path):
                        return True, image
            except Exception:  # noqa: BLE001
                _warn_once("sck", "ScreenCaptureKit 截屏出错，改用 screencapture", exc_info=True)
    return _capture_cli(path, scale_width), None


def capture_screen(path: Path, scale_width: int = 1280) -> bool:
    """静默截取主屏到 path（jpg），并缩小以节省存储和 token。"""
    return screenshot(path, scale_width)[0]


def _screen_allowed() -> bool:
    """没有「屏幕录制」权限时截出来只有桌面背景：请系统问一次（拒绝过的不会再弹），这次就不截了。"""
    global _screen_asked
    if Quartz.CGPreflightScreenCaptureAccess():
        return True
    if not _screen_asked:
        _screen_asked = True
        Quartz.CGRequestScreenCaptureAccess()
    return False


def _sck_capture(scale_width: int, timeout: float = 5.0):
    """用 ScreenCaptureKit 截主屏（不含 Javis 自己的窗口），直接输出 scale_width 宽的图。失败返回 None。"""
    done, box = threading.Event(), {}

    def got_image(image, error):
        box.update(image=image, error=error)
        done.set()

    def got_content(content, error):
        try:
            if error is not None or content is None:
                raise RuntimeError(error or "拿不到屏幕内容")
            main = Quartz.CGMainDisplayID()
            display = next((d for d in content.displays() if d.displayID() == main), None)
            if display is None:
                raise RuntimeError("找不到主屏")
            me = [a for a in content.applications() if a.processID() == os.getpid()]
            content_filter = _SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
                display, me, [])
            config = _SCK.SCStreamConfiguration.alloc().init()
            pixels = Quartz.CGDisplayModeGetPixelWidth(Quartz.CGDisplayCopyDisplayMode(main)) or display.width()
            width = max(1, min(scale_width, pixels))  # 屏幕比目标还小时不放大
            config.setWidth_(width)
            config.setHeight_(max(1, round(display.height() * width / display.width())))
            config.setShowsCursor_(False)
            _SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                content_filter, config, got_image)
        except Exception as e:  # noqa: BLE001
            box["error"] = e
            done.set()

    _SCK.SCShareableContent.getShareableContentWithCompletionHandler_(got_content)
    if not done.wait(timeout):
        _warn_once("sck-timeout", "ScreenCaptureKit 截屏超时，改用 screencapture")
        return None
    if box.get("image") is None:
        _warn_once("sck-error", f"ScreenCaptureKit 截屏失败（{box.get('error')}），改用 screencapture")
        return None
    return box["image"]


def _write_jpeg(image, path: Path) -> bool:
    url = NSURL.fileURLWithPath_(str(path))
    dest = Quartz.CGImageDestinationCreateWithURL(url, "public.jpeg", 1, None)
    if dest is None:
        return False
    Quartz.CGImageDestinationAddImage(dest, image, {Quartz.kCGImageDestinationLossyCompressionQuality: JPEG_QUALITY})
    return bool(Quartz.CGImageDestinationFinalize(dest)) and path.exists() and path.stat().st_size > 0


def _capture_cli(path: Path, scale_width: int) -> bool:
    if _run(["screencapture", "-x", "-t", "jpg", str(path)], timeout=5) is None:
        return False
    if not path.exists() or path.stat().st_size == 0:
        return False
    _run(["sips", "--resampleWidth", str(scale_width), str(path)], timeout=5)
    return True
