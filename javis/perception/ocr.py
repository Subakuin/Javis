"""可选：用 Apple Vision 框架做本地 OCR（需 `pip install pyobjc-framework-Vision`）。

没装 pyobjc 时 available() 返回 False，系统照常运行，只是没有屏幕文字。
"""
from __future__ import annotations

from pathlib import Path

try:  # pragma: no cover - 依赖本机环境
    import objc  # type: ignore
    import Quartz  # type: ignore
    import Vision  # type: ignore
    from Foundation import NSURL  # type: ignore

    _AVAILABLE = True
except Exception:  # noqa: BLE001
    _AVAILABLE = False


def available() -> bool:
    return _AVAILABLE


def recognize_text(image_path: Path, max_chars: int = 2000) -> str:
    if not _AVAILABLE or not image_path.exists():
        return ""
    with objc.autorelease_pool():
        src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(image_path)), None)
        if src is None:
            return ""
        return recognize_image(Quartz.CGImageSourceCreateImageAtIndex(src, 0, None), max_chars)


def recognize_image(image, max_chars: int = 2000) -> str:
    """识别内存里的图片（CGImage）中的文字：截屏后直接识别，不用先存文件再读回来。"""
    if not _AVAILABLE or image is None:
        return ""
    with objc.autorelease_pool():  # 后台线程长时间运行：识别结果用完就释放
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLanguages_(["zh-Hans", "en-US"])
        request.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
        ok, _err = handler.performRequests_error_([request], None)
        if not ok:
            return ""
        lines = []
        for obs in request.results() or []:
            cand = obs.topCandidates_(1)
            if cand:
                lines.append(str(cand[0].string()))
        return "\n".join(lines)[:max_chars]
