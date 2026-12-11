---
name: morning-briefing
description: 生成晨间简报：天气、今日日程、昨日回顾、电脑状态与今天的第一件事。用户说"早上好/今天有什么安排/做个简报"或每日首次活跃时使用。
version: 1.0.0
platforms: [macos]
metadata:
  javis:
    tags: [briefing, daily, voice]
---
# 晨间简报

## When to Use
- 每天第一次检测到用户活跃（由 Javis 自动触发）
- 用户说"早上好""今天有什么安排""给我做个简报"

## Procedure
1. 并行收集信息（工具不可用就跳过，不要编造）：
   - `weather`：今天的天气与温度区间，降水概率高时提醒带伞
   - `calendar_today`：今天的日程，标出最早的一个
   - `timeline(date="yesterday")`：昨天主要做了什么（只取前 2~3 项）
   - `system_status`：只有电量低、磁盘紧张时才提
2. 结合 USER PROFILE 里的习惯与正在推进的项目，给出"今天的第一件事"建议。
3. 组织成 4~6 句话，按：问候 → 天气 → 日程 → 昨日回顾 → 一个建议。

## Pitfalls
- 语音播报场景：不要用 Markdown、表格和长列表，数字说整数。
- 没有日程时就说"今天没有安排会议"，不要硬凑。
- 不要每天重复同一句建议；参考 MEMORY 里记录的用户反馈。

## Verification
- 简报控制在 30 秒内能读完（约 150 字以内）。
- 每个事实都来自工具结果。
