"""HTTPS 请求的公共入口。

python.org 安装的 Python 默认不读取 macOS 钥匙串里的根证书（需要手动运行 Install Certificates.command），
直接用 urllib 访问 HTTPS 会报 CERTIFICATE_VERIFY_FAILED。这里优先使用 certifi 的根证书。
"""
from __future__ import annotations

import shutil
import ssl
import urllib.request
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def urlopen(req: str | urllib.request.Request, timeout: float = 30):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def download(url: str, path: Path, timeout: float = 60) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": "javis-desktop-agent"})
    with urlopen(req, timeout) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    return path
