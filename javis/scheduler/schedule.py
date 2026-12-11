"""时间表达式解析（对齐 Hermes cron 的格式，并补充中文说法）。

支持：
- 一次性延迟：in 30m / in 2h / in 1d / 30分钟后 / 2小时后
- 间隔：every 2h / 30m / every hour / 每30分钟 / 每小时
- 自然语言：daily at 7am / weekdays at 9:00 / every monday 9am / 每天 7:30 / 工作日 9点 / 每周一 早上9点
- cron 表达式：0 9 * * 1-5（支持英文星期/月份名）
- ISO 时间：2026-03-15T09:00 / 2026-03-15 09:00
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

_UNITS = {"s": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400,
          "秒": 1, "分钟": 60, "分": 60, "小时": 3600, "天": 86400}
_DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_DOW_FULL = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6}
_DOW_CN = {"日": 0, "天": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
_MON = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


@dataclass
class Schedule:
    kind: str  # once | interval | cron
    at: float = 0.0
    seconds: int = 0
    expr: str = ""
    text: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "at": self.at, "seconds": self.seconds, "expr": self.expr, "text": self.text}

    @classmethod
    def from_dict(cls, d: dict) -> "Schedule":
        return cls(d["kind"], d.get("at", 0.0), d.get("seconds", 0), d.get("expr", ""), d.get("text", ""))

    def next_run(self, after: float) -> float | None:
        if self.kind == "once":
            return self.at if self.at > after else None
        if self.kind == "interval":
            return after + self.seconds
        return cron_next(self.expr, after)


def _duration(num: str, unit: str) -> int:
    return int(float(num) * _UNITS[unit])


_DUR = r"(\d+(?:\.\d+)?)\s*(s|min|m|hr|h|d|秒|分钟|分|小时|天)"


def _clock(text: str) -> tuple[int, int] | None:
    """解析 7am / 7:30pm / 19:30 / 早上7点 / 下午3点半 / 晚上10点15。"""
    m = re.search(r"(早上|上午|中午|下午|晚上|凌晨)?\s*(\d{1,2})(?:\s*[:：点]\s*(\d{1,2}|半)?)?\s*(am|pm)?",
                  text, re.I)
    if not m or (m.group(3) is None and not m.group(4) and not m.group(1) and "点" not in text
                 and ":" not in text and "：" not in text):
        return None
    period, h, mi, ampm = m.group(1), int(m.group(2)), m.group(3), (m.group(4) or "").lower()
    minute = 30 if mi == "半" else int(mi or 0)
    if ampm == "pm" and h < 12 or period in ("下午", "晚上") and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if period == "中午" and h < 11:
        h += 12
    if not (0 <= h <= 23 and 0 <= minute <= 59):
        return None
    return h, minute


def parse_schedule(text: str, now: float | None = None) -> Schedule:
    now = now or time.time()
    raw = text.strip()
    s = raw.lower()

    if m := re.fullmatch(r"in\s+" + _DUR, s) or re.fullmatch(_DUR + r"\s*(?:后|之后|以后)", s):
        return Schedule("once", at=now + _duration(m.group(1), m.group(2)), text=raw)
    if m := re.fullmatch(r"(?:every\s+)?" + _DUR, s) or re.fullmatch(r"每(?:隔)?\s*" + _DUR, s):
        return Schedule("interval", seconds=max(60, _duration(m.group(1), m.group(2))), text=raw)
    if s in ("every hour", "hourly", "每小时", "每个小时"):
        return Schedule("interval", seconds=3600, text=raw)
    if s in ("every day", "daily", "每天"):
        return Schedule("interval", seconds=86400, text=raw)

    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return Schedule("once", at=datetime.strptime(raw, fmt).timestamp(), text=raw)
        except ValueError:
            pass

    if len(raw.split()) == 5 and re.fullmatch(r"[\w*/,\-]+(\s+[\w*/,\-]+){4}", s):
        cron_next(s, now)  # 校验
        return Schedule("cron", expr=s, text=raw)

    clock = _clock(raw)
    if clock:
        h, mi = clock
        if re.search(r"weekday|工作日", s):
            dow = "1-5"
        elif re.search(r"weekend|周末", s):
            dow = "0,6"
        elif m := re.search(r"(?:every\s+)?(" + "|".join(_DOW_FULL) + r")", s):
            dow = str(_DOW_FULL[m.group(1)])
        elif m := re.search(r"(?:每周|每星期|每个星期|周|星期)([一二三四五六日天])", raw):
            dow = str(_DOW_CN[m.group(1)])
        elif re.search(r"daily|every\s*day|每天|每日|天天", s):
            dow = "*"
        else:  # 只给了时间：下一次到点运行一次
            target = datetime.fromtimestamp(now).replace(hour=h, minute=mi, second=0, microsecond=0)
            if target.timestamp() <= now:
                target += timedelta(days=1)
            return Schedule("once", at=target.timestamp(), text=raw)
        return Schedule("cron", expr=f"{mi} {h} * * {dow}", text=raw)

    raise ValueError(f"无法理解的时间表达式：{raw}（示例：in 30m / every 2h / daily at 7am / 每天 7:30 / 0 9 * * 1-5）")


# ---- cron ------------------------------------------------------------------------
def _field(spec: str, lo: int, hi: int, names: dict[str, int] | None = None) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part, _, step = part.partition("/")
        stride = int(step) if step else 1
        if names:
            for k, v in names.items():
                part = re.sub(rf"\b{k}\b", str(v), part)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = int(part)
            b = hi if step else a
        if a < lo or b > hi or a > b or stride < 1:
            raise ValueError(f"cron 字段越界：{spec}")
        out.update(range(a, b + 1, stride))
    return out


def _parse_cron(expr: str):
    parts = expr.lower().split()
    if len(parts) != 5:
        raise ValueError("cron 表达式需要 5 个字段：分 时 日 月 周")
    minute, hour, dom, mon, dow = parts
    dows = {d % 7 for d in _field(dow, 0, 7, _DOW)}
    return (_field(minute, 0, 59), _field(hour, 0, 23), _field(dom, 1, 31), _field(mon, 1, 12, _MON), dows,
            dom != "*", dow != "*")


def cron_next(expr: str, after: float) -> float:
    mins, hours, doms, mons, dows, dom_r, dow_r = _parse_cron(expr)
    t = datetime.fromtimestamp(after).replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = t + timedelta(days=366 * 2)
    while t < limit:
        cron_dow = (t.weekday() + 1) % 7  # Python 周一=0 → cron 周日=0
        day_ok = (t.day in doms or cron_dow in dows) if (dom_r and dow_r) else (t.day in doms and cron_dow in dows)
        if t.month not in mons or not day_ok:
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if t.hour not in hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
            continue
        if t.minute not in mins:
            t += timedelta(minutes=1)
            continue
        return t.timestamp()
    raise ValueError(f"cron 表达式在两年内不会触发：{expr}")
