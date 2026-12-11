"""定时任务（对齐 Hermes cron）：jobs.json 持久化，到点开一个全新会话执行，按 deliver 投递。

- 任务字段：id / name / prompt / schedule / next_run_at / enabled / repeat / skills / deliver /
  last_run_at / last_status / last_error / failure_streak
- 定时任务里的会话默认不能再创建定时任务（防止自我繁殖）
- 输出含 [SILENT] 时不投递；每次输出都存档到 cron/output/<job_id>/
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .schedule import Schedule, parse_schedule

log = logging.getLogger(__name__)

DELIVER_MODES = ("notify", "voice", "both", "local")

RunJob = Callable[[dict], str]  # 执行任务，返回输出文本
Deliver = Callable[[dict, str], None]


def _fmt(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


class CronManager:
    def __init__(self, root: Path, run_job: RunJob | None = None, deliver: Deliver | None = None,
                 failure_alert: int = 3):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = root / "jobs.json"
        self.run_job, self.deliver = run_job, deliver
        self.failure_alert = failure_alert
        self._lock = threading.RLock()
        self._running: set[str] = set()

    # ---- 持久化 ----------------------------------------------------------------
    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.error("jobs.json 损坏，已忽略")
            return []

    def _save(self, jobs: list[dict]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".jobs-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(jobs, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _find(self, jobs: list[dict], ref: str) -> dict:
        for j in jobs:
            if j["id"] == ref or j["name"] == ref:
                return j
        raise KeyError(f"找不到任务：{ref}")

    @staticmethod
    def describe(j: dict) -> str:
        state = "启用" if j["enabled"] else "已暂停"
        return (f"[{j['id']}] {j['name']} — {j['schedule']['text']}（{state}，下次 {_fmt(j.get('next_run_at'))}，"
                f"投递 {j['deliver']}，上次 {j.get('last_status') or '-'}）")

    # ---- 管理 ------------------------------------------------------------------
    def create(self, name: str, schedule: str, prompt: str, deliver: str = "notify",
               skills: list[str] | None = None, repeat: int | None = None) -> dict:
        if deliver not in DELIVER_MODES:
            raise ValueError(f"deliver 只能是 {DELIVER_MODES}")
        if not prompt.strip():
            raise ValueError("prompt 不能为空")
        sched = parse_schedule(schedule)
        now = time.time()
        job = {
            "id": uuid.uuid4().hex[:8], "name": name or prompt[:20], "prompt": prompt,
            "schedule": sched.to_dict(), "next_run_at": sched.next_run(now), "enabled": True,
            "deliver": deliver, "skills": skills or [], "repeat": repeat if sched.kind != "once" else 1,
            "runs": 0, "created_at": now, "last_run_at": None, "last_status": None, "last_error": None,
            "failure_streak": 0,
        }
        if job["next_run_at"] is None:
            raise ValueError("这个时间已经过去了")
        with self._lock:
            jobs = self._load()
            jobs.append(job)
            self._save(jobs)
        return job

    def list(self) -> list[dict]:
        with self._lock:
            return self._load()

    def update(self, ref: str, **fields) -> dict:
        with self._lock:
            jobs = self._load()
            job = self._find(jobs, ref)
            if "schedule" in fields and fields["schedule"]:
                sched = parse_schedule(fields.pop("schedule"))
                job["schedule"] = sched.to_dict()
                job["next_run_at"] = sched.next_run(time.time())
            for k in ("name", "prompt", "deliver", "skills", "enabled"):
                if fields.get(k) is not None:
                    job[k] = fields[k]
            if job["deliver"] not in DELIVER_MODES:
                raise ValueError(f"deliver 只能是 {DELIVER_MODES}")
            if job["enabled"] and not job.get("next_run_at"):
                job["next_run_at"] = Schedule.from_dict(job["schedule"]).next_run(time.time())
            self._save(jobs)
            return job

    def remove(self, ref: str) -> dict:
        with self._lock:
            jobs = self._load()
            job = self._find(jobs, ref)
            jobs.remove(job)
            self._save(jobs)
            return job

    # ---- 执行 ------------------------------------------------------------------
    def tick(self, now: float | None = None) -> list[str]:
        """到点的任务各开一个线程执行，返回启动的任务 id。"""
        now = now or time.time()
        started = []
        with self._lock:
            for job in self._load():
                due = job["enabled"] and job.get("next_run_at") and job["next_run_at"] <= now
                if due and job["id"] not in self._running:
                    self._running.add(job["id"])
                    threading.Thread(target=self._execute, args=(job["id"],), daemon=True,
                                     name=f"cron-{job['id']}").start()
                    started.append(job["id"])
        return started

    def run_now(self, ref: str, wait: bool = False) -> str | None:
        with self._lock:
            job = self._find(self._load(), ref)
            if job["id"] in self._running:
                raise RuntimeError("该任务正在运行")
            self._running.add(job["id"])
        if wait:
            return self._execute(job["id"], manual=True)
        threading.Thread(target=self._execute, args=(job["id"], True), daemon=True).start()
        return None

    def _execute(self, job_id: str, manual: bool = False) -> str:
        output, error = "", None
        try:
            with self._lock:
                job = self._find(self._load(), job_id)
            if self.run_job is None:
                raise RuntimeError("未配置任务执行器")
            output = self.run_job(job) or ""
            out_dir = self.root / "output" / job_id
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / time.strftime("%Y%m%d-%H%M%S.md")).write_text(output, encoding="utf-8")
            if self.deliver and "[SILENT]" not in output and job["deliver"] != "local":
                self.deliver(job, output)
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {e}"
            log.exception("定时任务 %s 执行失败", job_id)
        finally:
            self._finish(job_id, error, manual)
        return output

    def _finish(self, job_id: str, error: str | None, manual: bool) -> None:
        with self._lock:
            self._running.discard(job_id)
            jobs = self._load()
            try:
                job = self._find(jobs, job_id)
            except KeyError:
                return  # 执行期间被删除
            now = time.time()
            job["last_run_at"], job["last_status"], job["last_error"] = now, "error" if error else "ok", error
            job["failure_streak"] = job.get("failure_streak", 0) + 1 if error else 0
            if not manual:
                job["runs"] = job.get("runs", 0) + 1
                sched = Schedule.from_dict(job["schedule"])
                job["next_run_at"] = sched.next_run(now)
                if job["next_run_at"] is None or (job.get("repeat") and job["runs"] >= job["repeat"]):
                    job["enabled"], job["next_run_at"] = False, None
            if error and job["failure_streak"] == self.failure_alert and self.deliver:
                self.deliver({**job, "deliver": "notify"}, f"定时任务「{job['name']}」已连续失败 {self.failure_alert} 次：{error}")
            self._save(jobs)
