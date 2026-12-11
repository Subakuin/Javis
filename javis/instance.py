"""同一个数据目录只运行一个 Javis，以及给正在运行的 Javis 发请求。

Javis 已经在菜单栏里运行时再双击 Javis.app（或运行 python -m javis settings），不会再起一个，
而是在 <data_dir>/run/ 里放一个请求文件；菜单栏每 0.5 秒看一次，看到就打开设置窗口。
锁用 flock：进程退出（包括崩溃）时系统自动释放，不会留下“假装还在运行”的锁。
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path

LOCK_NAME = "javis.lock"


def run_dir(data_dir: str | Path) -> Path:
    d = Path(data_dir).expanduser() / "run"
    d.mkdir(parents=True, exist_ok=True)
    return d


class InstanceLock:
    def __init__(self, data_dir: str | Path):
        self.dir = run_dir(data_dir)
        self.path = self.dir / LOCK_NAME
        self._file = None

    def acquire(self, mode: str) -> bool:
        f = open(self.path, "a+", encoding="utf-8")  # Python 打开的文件不会被 exec 继承：重启时锁随旧进程映像释放
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._file = f
        for stale in self.dir.glob("*.request"):  # 上次没来得及处理的请求作废
            stale.unlink(missing_ok=True)
        self.update(mode)
        return True

    def update(self, mode: str) -> None:
        if self._file is None:
            return
        self._file.seek(0)
        self._file.truncate()
        json.dump({"pid": os.getpid(), "mode": mode}, self._file)
        self._file.flush()

    def owner(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            return {}

    def release(self) -> None:
        if self._file is not None:
            fcntl.flock(self._file, fcntl.LOCK_UN)
            self._file.close()
            self._file = None


def running(data_dir: str | Path) -> dict | None:
    """有 Javis 在用这个数据目录运行时，返回 {"pid", "mode"}；否则 None。"""
    path = run_dir(data_dir) / LOCK_NAME
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            try:
                return json.loads(f.read() or "{}") or {"pid": None, "mode": ""}
            except ValueError:
                return {"pid": None, "mode": ""}
        fcntl.flock(f, fcntl.LOCK_UN)
    return None


def send_request(rdir: Path, action: str, payload: str = "") -> Path:
    path = rdir / f"{action}.request"
    tmp = rdir / f".{action}.request.tmp"
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    return path


def take_request(rdir: Path, action: str) -> str | None:
    """取走一个请求（返回它的内容）；没有请求时返回 None。"""
    path = rdir / f"{action}.request"
    try:
        payload = path.read_text(encoding="utf-8")
        path.unlink()
    except FileNotFoundError:
        return None
    return payload.strip()


def wait_taken(path: Path, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not path.exists():
            return True
        time.sleep(0.1)
    return not path.exists()
