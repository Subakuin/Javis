"""信息类工具：天气（Open-Meteo，免费免 Key）、日程（icalBuddy 优先，否则 AppleScript 读「日历」）。"""
from __future__ import annotations

import json
import shutil
import urllib.parse
import urllib.request

from ..net import urlopen
from .base import Tool, ToolContext, ToolResult
from .macos_tools import _run, osa

WMO = {0: "晴", 1: "大致晴朗", 2: "局部多云", 3: "阴", 45: "雾", 48: "雾凇", 51: "小毛毛雨", 53: "毛毛雨",
       55: "大毛毛雨", 61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨", 71: "小雪", 73: "中雪",
       75: "大雪", 77: "米雪", 80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪", 95: "雷阵雨",
       96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹"}


def _get(url: str, timeout: float = 10) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "javis-desktop-agent"})
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def weather(city: str, days: int = 1) -> str:
    geo = _get("https://geocoding-api.open-meteo.com/v1/search?" +
               urllib.parse.urlencode({"name": city, "count": 1, "language": "zh", "format": "json"}))
    if not geo.get("results"):
        raise ValueError(f"找不到城市：{city}")
    place = geo["results"][0]
    q = urllib.parse.urlencode({
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto",
        "forecast_days": max(1, min(days, 7)),
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,uv_index_max",
    })
    data = _get(f"https://api.open-meteo.com/v1/forecast?{q}")
    cur, daily = data["current"], data["daily"]
    lines = [f"{place.get('name', city)} 现在 {WMO.get(cur['weather_code'], '未知')}，{cur['temperature_2m']:.0f}°C"
             f"（体感 {cur['apparent_temperature']:.0f}°C），湿度 {cur['relative_humidity_2m']}%，"
             f"风速 {cur['wind_speed_10m']:.0f} km/h"]
    for i, day in enumerate(daily["time"]):
        lines.append(f"{day}：{WMO.get(daily['weather_code'][i], '未知')}，{daily['temperature_2m_min'][i]:.0f}~"
                     f"{daily['temperature_2m_max'][i]:.0f}°C，降水概率 {daily['precipitation_probability_max'][i]}%，"
                     f"紫外线 {daily['uv_index_max'][i]}")
    return "\n".join(lines)


_CAL_SCRIPT = '''
set startD to current date
set time of startD to 0
set endD to startD + ({days} * days)
set out to ""
tell application "Calendar"
    repeat with c in calendars
        try
            set evs to (every event of c whose start date ≥ startD and start date < endD)
            repeat with e in evs
                set out to out & (start date of e as string) & " | " & (summary of e) & " | " & (name of c) & linefeed
            end repeat
        end try
    end repeat
end tell
return out
'''


def calendar_events(days: int = 1) -> str:
    days = max(1, min(days, 14))
    if shutil.which("icalBuddy"):
        code, out = _run(["icalBuddy", "-nc", "-nrd", "-df", "%Y-%m-%d", "-tf", "%H:%M",
                          "-eep", "notes,url,attendees", f"eventsToday+{days - 1}"], 15)
        if code == 0:
            return out.strip() or "没有日程"
    code, out = osa(_CAL_SCRIPT.format(days=days), timeout=45)
    if code != 0:
        raise RuntimeError("读取日历失败：请允许控制「日历」（系统设置 → 隐私与安全性 → 自动化）。"
                           "安装 icalBuddy（brew install ical-buddy）可更快、并正确展开重复日程。" + out[-200:])
    return out.strip() or "没有日程"


def build_info_tools(cfg: dict) -> list[Tool]:
    default_city = cfg.get("city", "")

    def h_weather(a: dict, ctx: ToolContext) -> ToolResult:
        city = a.get("city") or default_city
        if not city:
            return ToolResult.error("不知道用户所在城市：请询问用户，或在 config.toml 的 [jarvis] city 中设置")
        return ToolResult(weather(city, int(a.get("days", 1))))

    def h_calendar(a: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(calendar_events(int(a.get("days", 1))))

    tools = [Tool("weather", "查询天气（当前 + 未来几天预报）。city 不填则用配置的默认城市。",
                  {"type": "object", "properties": {"city": {"type": "string"},
                                                    "days": {"type": "integer", "minimum": 1, "maximum": 7}}},
                  h_weather, toolset="info")]
    if cfg.get("calendar", True):
        tools.append(Tool("calendar_today", "读取「日历」中的日程：days=1 今天，days=2 今天和明天……",
                          {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 14}}},
                          h_calendar, toolset="info"))
    return tools
