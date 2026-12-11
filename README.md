# Javis — 你 Mac 上的贾维斯

Javis 是一个**主动式**桌面 Agent：它在后台观察你在做什么（前台应用、窗口标题、截屏 + OCR、空闲时长），
在合适的时机**主动开口**；你也可以随时用文字或语音（"Hey Jarvis"）和它对话，让它查天气日程、控制电脑、
看你的屏幕、联网搜索、定时执行任务。它会像 [Hermes Agent](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)
那样**记住你**，并把做成功的复杂任务**沉淀成技能**，越用越顺手。

模型默认接 Claude（`claude-opus-5-5`），也可换成 GPT-6.2 Sol（Codex 的默认模型，可用 API Key，也可用 ChatGPT 账号登录走套餐额度）或任何 OpenAI 兼容接口。观察数据、记忆、技能只存在本机 `~/.javis/`。

## 快速开始

需要 macOS 和 Python 3.11 以上（CI 在 3.11 和 3.14 上测试；开发用的是 python.org 的 3.14）。

```bash
git clone https://github.com/Subakuin/Javis.git
cd Javis
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt          # Claude SDK、菜单栏、OCR
.venv/bin/pip install -r requirements-voice.txt    # 可选：语音
```

**配置文件**：仓库里只有带注释的示例 `config.example.toml`。第一次运行时（比如下面的 `doctor`，或打开设置窗口），
Javis 会把它复制成 `config.toml`（权限 0600），之后的设置都保存在 `config.toml` 里。
这份文件里是你的个人设置（称呼、城市、代理、模型），已经写进 `.gitignore`，不会被提交。
也可以先手动复制一份再改：`cp config.example.toml config.toml`。

**Claude 凭证**（二选一）：

```bash
brew install anthropics/tap/ant && ant auth login   # 推荐：浏览器登录 Claude Console 账号，不用手动建 Key
```

或者 `export ANTHROPIC_API_KEY=...`（在 <https://platform.claude.com/settings/keys> 创建），也可以在设置窗口的「模型」页粘贴 Key（存进 macOS 钥匙串）。
Console 账号与 claude.ai 订阅是两套账号，API 用量单独计费。环境里其他程序注入的 `ANTHROPIC_AUTH_TOKEN` 默认会被忽略。

```bash
.venv/bin/python -m javis doctor        # 检查权限、凭证、依赖、麦克风
.venv/bin/python -m javis chat          # 先在终端里聊聊
.venv/bin/python -m javis run           # 启动：菜单栏出现 🤖
```

没有凭证时可以把 `config.toml` 里的 `provider` 改成 `"mock"` 先跑通流程。

### 设置界面与 Javis.app（推荐的日常用法）

```bash
.venv/bin/python -m javis install-app     # 生成 ~/Applications/Javis.app（只安装，不启动）
open ~/Applications/Javis.app             # 或 Spotlight（⌘ 空格）搜索 Javis
```

- **Javis.app**：只在菜单栏显示 🤖，不占 Dock。它在自己的进程里运行本项目的代码和 `.venv`：改代码后重启就生效；移动了项目目录要重新 `install-app`。
  再次打开 App（或运行 `python -m javis settings`）不会起第二个 Javis，而是让正在运行的那个打开设置窗口。
  重新 `install-app` 后，先在菜单栏 🤖 →「退出 Javis」，再打开 App，才会用上新版本。
- **通知**：从 Javis.app 打开时，通知显示 Javis 的名字和图标；第一次会问是否允许，以后在「系统设置 → 通知 → Javis」里改。
  文字太长被截短时，点通知可以看全文。从终端运行时通知只能借 `osascript` 发出，会显示为「脚本编辑器」。
- **设置窗口**：菜单栏 →「⚙️ 设置…」，或 `python -m javis settings`。模型来源（ChatGPT 账号 / OpenAI Key / Claude / 兼容接口，可直接测试连接）、
  主动建议、观察与隐私、语音、记忆、权限状态、开机启动都在这里。保存时写回 `config.toml`（保留注释，旧文件备份为 `config.toml.bak`），
  点「立即重启 Javis」生效。第一次启动时如果模型还没配好，会自动打开「模型」页。
  有没保存的改动时关闭窗口，会先问「要保存改动吗？」；⌘+ / ⌘- / ⌘0 缩放页面（最大 200%，窗口窄了会自动改成上下排版），
  支持键盘操作、VoiceOver、深色模式和「增强对比度」。
- **API Key** 存在 macOS 钥匙串（服务名 `Javis`），不写进配置文件；启动时自动读取，已经设置的同名环境变量优先。
  从 App 启动时读不到终端里的 `export` 和代理，所以 Key 和「通用 → 网络代理」都在设置里配。
- **权限**：从 Javis.app 打开时，屏幕录制、辅助功能、麦克风等权限记在 **Javis** 名下（之前给终端的授权不会带过来），用到时系统会询问；
  「设置 → 权限」里能看到状态并跳到系统设置。重新安装（尤其是移动项目目录后）可能要重新勾选一次。
- **开机启动**：「设置 → 通用 → 开机时启动 Javis」（在 `~/Library/LaunchAgents` 放一个 plist，下次登录生效）。
  移除 App：「设置 → 关于 → 移除」或 `python -m javis install-app --remove`（移到废纸篓，并取消开机启动）。

### 命令

| 命令 | 作用 |
|---|---|
| `python -m javis run [--headless]` | 启动观察 + 定时任务 + 晨报（默认菜单栏；没装 rumps 则终端模式） |
| `python -m javis chat` | 终端对话：`/new` 新会话、`/memory`、`/skills`、`/cron`、`/技能名 内容` 直接调用技能 |
| `python -m javis voice [--once]` | 语音对话（`--once`：不等唤醒词，直接说一句） |
| `python -m javis voice-setup` | 下载语音模型（唤醒词约 9 MB + SenseVoice 下载约 166 MB） |
| `python -m javis login [--status \| --switch \| --no-browser]` | 用 ChatGPT 账号登录（GPT-6.2 Sol 走套餐额度）；`--status` 查看状态与可用模型 |
| `python -m javis logout` | 退出 ChatGPT 登录并撤销授权 |
| `python -m javis settings [--page model]` | 打开设置窗口（Javis 在菜单栏运行时，在它那边打开，保存后可直接重启生效） |
| `python -m javis install-app [--remove]` | 安装 / 移除 `~/Applications/Javis.app` |
| `python -m javis briefing` | 立即生成晨间简报 |
| `python -m javis summary` | 今日总结（顺便更新用户画像） |
| `python -m javis status` | 最近活动、应用时长、今日主动建议、定时任务 |
| `python -m javis skills [list \| show NAME \| sync]` | 技能库 |
| `python -m javis memory` | 查看长期记忆 |
| `python -m javis cron [list \| run ID \| remove ID]` | 定时任务（创建直接对 Javis 说："每天早上 9 点提醒我看邮件"） |

### macOS 权限（系统设置 → 隐私与安全性）

权限授予的对象是**启动 Javis 的那个程序**：从 Javis.app 打开时是 Javis，从终端运行时是 Terminal / iTerm / VS Code 等。
「设置 → 权限」里可以查看状态、请求授权或跳到对应的系统设置页。

| 权限 | 用途 |
|---|---|
| 屏幕录制 | 截屏、OCR、`screen_look` |
| 辅助功能 | 读取当前窗口的标题（没有时改用屏幕录制权限读取；前台应用名不需要权限） |
| 自动化 | 用 AppleScript 控制音乐、提醒事项等应用（第一次用到某个应用时系统单独询问） |
| 麦克风 | 语音（首次使用时系统弹窗）。Mac mini 等台式机没有内置麦克风，需外接 USB 麦克风、带麦耳机或 AirPods |
| 日历 / 提醒事项 | `calendar_today` / `reminders_add`（首次访问时系统弹窗） |

## 它能做什么

| 电影里的贾维斯 | Javis 的实现 | 依赖 |
|---|---|---|
| "Hey JARVIS" 唤醒 | openWakeWord 自带的 `hey_jarvis` 模型（本地、CPU 占用极低）；或中文关键词"贾维斯"，可以一句话说完："贾维斯，今天天气怎么样" | openwakeword |
| 听懂你说话 | SenseVoice 本地识别（中英日韩粤），可换 mlx-whisper / faster-whisper / 云端接口 | sherpa-onnx |
| 开口回答 | macOS `say`（本地，默认）/ 微软 Edge 神经语音 / ElevenLabs；长回复只读要点，全文发通知 | edge-tts（可选） |
| 管家人格 | `~/.javis/SOUL.md`：冷静、简洁、带点英式幽默，称呼你"先生"（随意改） | — |
| 看见你在做什么 | 前台窗口 + 截屏 + Apple Vision OCR；`screen_look` 让 Claude 直接看截图 | pyobjc |
| 主动提醒 | 7 个触发器 → 打扰策略 → Claude 评审"值不值得说、怎么说" → 通知（语音开启时同时播报） | — |
| 晨间简报 | 每天首次活跃时：天气、今日日程、昨日回顾、电脑状态、今天的第一件事 | Open-Meteo、日历 |
| 控制电脑 | 打开应用/网址、音量、音乐播放、快捷指令、提醒事项、AppleScript | osascript |
| 联网查资料 | Claude 服务端 web search | — |
| 记住你 | Hermes 式长期记忆 + 历史会话全文检索 | SQLite FTS5 |
| 越用越会 | Hermes 式技能：复杂任务做成功后自动沉淀成 SKILL.md | — |
| 定时任务 | "每个工作日 9 点总结昨天的活动""30 分钟后提醒我喝水" | — |

### 主动开口的链路

采样（5 秒）→ 合并为活动段 → 触发器检查 → 打扰策略（冷却、每小时上限、专注保护、👍/👎 反馈权重）
→ Claude 评审（JSON：是否开口、分数、文案）→ 通知 → 等你在菜单栏反馈。

| 触发器 | 场景 |
|---|---|
| `stuck_on_error` | 同一窗口停留 ≥10 分钟，且标题或屏幕上出现报错 |
| `context_switch` | 10 分钟内切换窗口 ≥30 次 |
| `ping_pong` | 在两个窗口间反复来回（可能在手动搬运数据） |
| `long_session` | 连续工作 ≥50 分钟 |
| `distraction` | 30 分钟内刷娱乐/社交内容 ≥20 分钟 |
| `late_night` | 深夜仍在使用电脑 |
| `battery_low` | 电量 ≤15% 且没接电源 |

### 工具

| 工具 | 说明 | 安全 |
|---|---|---|
| `memory` / `session_search` | 长期记忆读写 / 检索历史会话原文 | 写入前做安全扫描 |
| `skills_list` / `skill_view` / `skill_manage` | 技能库的查看与创建、修改 | 同上 |
| `cronjob` | 创建 / 修改 / 暂停 / 删除定时任务 | 定时任务里默认不能再建定时任务 |
| `timeline` / `screen_look` | 查询观察到的活动 / 截屏 + OCR + 图片 | 隐私黑名单应用一律拒绝 |
| `open_app` / `open_url` / `set_volume` / `media_control` | 基础控制（网址只允许 http/https） | — |
| `system_status` / `weather` / `calendar_today` / `notify` / `reminders_add` / `list_shortcuts` | 信息查询与提醒 | — |
| `run_shortcut` | 运行快捷指令 | 不在 `safe_shortcuts` 白名单里的需要确认 |
| `clipboard_read` | 读剪贴板 | 只在你在场时可用 |
| `run_applescript` | 执行 AppleScript | 每次都要确认 |
| `run_shell` | 执行 shell 命令 | 默认不提供（`allow_shell = true` 才有），每次都要确认 |
| web search | Claude 服务端联网搜索（按次计费） | `web_search = false` 关闭 |

**需要确认的工具**：终端里问 `[y/N]`，菜单栏/语音弹系统对话框（默认按钮是"拒绝"，60 秒无响应即拒绝）。
**无人在场时**（定时任务、晨报、后台复盘）这些工具根本不会提供给模型。

## 模型接入

### Claude（默认）

`javis/llm/anthropic.py` 用官方 SDK 自己跑工具循环（而不是托管 Agent），因为工具要在你的 Mac 上执行、截图和审批都在本地：

- **模型与思考深度**：`claude-opus-5-5`，思考始终开启，用 `effort` 控制深度和花费：对话 `medium`、语音 `low`（低延迟）、评审与复盘 `low`。
  评审模型可以换成 `claude-haiku-5-5` 进一步省钱（`[llm_judge] model`）。
- **服务端 fallback**（`fallbacks = true`）：请求被安全分类器拒答时，由服务端自动换模型重试；回传历史时按规则处理 fallback 块。不需要可以设为 `false`。
- **联网搜索**：`web_search_20260209` 服务端工具，`pause_turn` 时原样回传续跑。
- **提示缓存**：系统提示词在会话内冻结（Hermes 的设计），对话历史只追加不改写，多轮/多步调用复用前缀。
- **工具结果可带图片**：`screen_look` 的截图直接给 Claude 看。
- **步数上限**：单轮最多 12 步工具调用，到上限时补齐未完成的工具结果，保证历史合法。

### 换成 GPT-6.2 Sol（Codex 的默认模型）

GPT-6.2 Sol 在 Chat Completions 里不能调用工具，Javis 用 Responses API（`javis/llm/openai_responses.py`）接入：

```toml
[llm]
provider = "openai_responses"
model = "gpt-6.2-sol"
effort = "medium"                 # low | medium | high | xhigh（不支持 none）
api_key_env = "OPENAI_API_KEY"
# base_url = "https://中转地址/v1"  # 用中转时填写，需支持 /v1/responses
```

- 这种写法的凭证是 **OpenAI Platform 的 API Key**（按量计费；官方价格每百万 token 输入 $2、缓存输入 $0.1、输出 $10），
  与 ChatGPT/Codex 订阅额度是两回事。想用订阅额度，见下面「用 ChatGPT 账号登录」。
- 无状态调用（`store=false`）：每轮返回的加密推理条目、带 `phase` 的消息原样回传，历史只追加不改写；
  系统提示词放在第一条 `developer` 消息里以便提示缓存；联网搜索用 `{"type": "web_search"}`。
- `[llm_judge]`、`[llm_review]` 没写的字段沿用 `[llm]`，所以评审与复盘会一起切到 GPT-6.2 Sol（`effort = "low"`）。

#### 用 ChatGPT 账号登录（不用 API Key）

按 OpenAI 给开源 / 本地应用的官方方案 [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source) 实现（`javis/auth/chatgpt.py`），
用你的 ChatGPT 套餐额度调用模型：

```bash
.venv/bin/python -m javis login            # 浏览器里点「Continue with ChatGPT」授权
.venv/bin/python -m javis login --status   # 登录状态 + 这个账号能用的模型
.venv/bin/python -m javis logout           # 退出并撤销授权
```

```toml
[llm]
provider = "openai_responses"
auth = "chatgpt"
model = "gpt-6.2-sol"
effort = "medium"
```

- 菜单栏里有 **Continue with ChatGPT…**、**Manage usage**、退出登录，模型旁标出 *Using ChatGPT plan*；首次使用会提示一次 *You're using your ChatGPT plan*。
- 设置窗口「模型」页的菜单列出这个账号能用的全部模型（读取自 `/v1/models`）：可选的在前，官方隐藏的（比如即将下线的旧版本）单独放一组，
  最后是「自定义…」可以手填；思考深度只列出所选模型支持的档位。读取失败时会显示原因和「重试」按钮。
- 用量算在 ChatGPT 套餐里，与 ChatGPT、Codex 等共用：Plus 有 5 小时用量上限，Pro 没有。主动评审调用频繁，同样消耗额度。
  额度用完会直接报错并给出[用量页面](https://chatgpt.com/settings/usage)，**不会**悄悄改用 API Key 计费。
- 登录流程：授权码 + PKCE，回调 `http://127.0.0.1:<随机端口>/auth/callback`；首次登录动态注册 Javis，之后复用签发的 client_id；
  校验 ID Token 的签名、签发方、受众和 nonce；access token 1 小时有效，refresh token 30 天有效、每次刷新都会轮换（跨进程加锁）。
  令牌存在 `~/.javis/auth/`（目录 0700、文件 0600），不写日志。
- 套餐模式只请求官方 `https://api.openai.com/v1/responses`，必须流式（SSE）；`max_output_tokens` 等不支持的字段会自动去掉；
  账号不支持联网搜索工具时自动关掉 `web_search` 重试；令牌被拒时刷新一次重试，服务暂时不可用时退避重试。
- **不复用 Codex / CC Switch 的登录态**：那些令牌属于 Codex 自己的客户端，只能用于 ChatGPT 内部接口，官方要求第三方应用走上面这套授权。
- 能否使用取决于账号：OpenAI 文档对个人开源应用是否需要先申请资格说法不完全一致。如果登录后提示「不能在第三方应用里使用套餐额度」，原因就在这里。

### 其他 OpenAI 兼容模型

DeepSeek / 通义 / Kimi / 本地 Ollama 等走 Chat Completions：

```toml
[llm]
provider = "openai_compat"
base_url = "https://api.deepseek.com/v1"
model = "deepseek-chat"
api_key_env = "DEEPSEEK_API_KEY"
```

## 记忆与技能：沿用 Hermes 的设计

| Hermes 的设计 | Javis 中的实现 |
|---|---|
| `SOUL.md` 人格文件：首次生成、永不覆盖，排在系统提示词第一段 | `~/.javis/SOUL.md`，`agent/prompt.py` |
| 系统提示词顺序：人格 → 工具指引 → 记忆 → 技能索引 → 上下文文件 → 时间 → 渠道提示 | `agent/prompt.py` |
| `MEMORY.md`（2,200 字符）+ `USER.md`（1,375 字符），条目用 `§` 分隔，标题带用量 `[67% — 1,474/2,200]` | `memory/curated.py` |
| 冻结快照：会话开始时注入，本会话内写入不改提示词，下个会话生效 | `agent/assistant.py` |
| `memory` 工具：add / patch / remove，支持批量 `operations`，按批量结果检查容量，没匹配到时返回最接近的条目 | `tools/agent_tools.py` |
| 写入前安全扫描：提示注入、外传数据、SSH 后门、密钥、隐藏 Unicode | `agent/security.py` |
| `session_search`：FTS5 全文检索历史会话，返回原文，可在会话内前后翻 | `memory/store.py`（trigram 分词，中文可用） |
| 后台复盘：每 8 轮对话或累计 12 次工具调用后，另起一个只带记忆/技能工具的模型决定要不要写记忆、建技能 | `Assistant._maybe_review` |
| 技能目录 `<分类>/<名称>/SKILL.md` + `references/ templates/ scripts/ assets/` | `skills/library.py` |
| 渐进披露：L0 索引在提示词里，L1 `skill_view(name)`，L2 `skill_view(name, path)` | 同上 |
| `skill_manage`：create / patch / delete / write_file / remove_file，每个动作参数严格校验 | 同上 |
| 条件激活：`platforms`、`requires_tools`、`fallback_for_tools` | 同上 |
| 内置技能同步：`.bundled_manifest` 记录哈希，你改过的技能不会被覆盖 | 同上 |
| `/技能名` 调用技能（最多叠加 5 个）；会话中技能有变化，下一条消息附一次性说明 | `Assistant._compose` |
| 技能 lint：正文过长、引用文件过多、写成了流水账 | `skills/library.py` |
| cron：自然语言时间、每次在全新会话执行、输出 `[SILENT]` 不投递、连续 3 次失败告警 | `scheduler/` |

内置技能：`morning-briefing`、`focus-session`、`macos-automation`、`debug-assist`、`skill-authoring`。
自己写技能：放到 `~/.javis/skills/<分类>/<名称>/SKILL.md`，或者直接让 Javis 帮你写。

## 语音

```bash
.venv/bin/pip install -r requirements-voice.txt
.venv/bin/python -m javis voice-setup      # 唤醒词模型（约 9 MB）+ SenseVoice 模型（下载约 166 MB）
.venv/bin/python -m javis voice            # 说 "Hey Jarvis"
```

或在菜单栏打开「语音唤醒」/ 点「🎙 按下说话」。流程：唤醒 → 提示音 → 说话（停顿 0.9 秒算说完）→ 识别
→ Claude → 播报（播报时屏蔽麦克风）→ 6 秒内可以直接追问，不用再唤醒。

实测（Mac mini，合成语音）：SenseVoice 识别一句中文约 0.05 秒；唤醒词每 80 ms 音频推理约 1.2 ms，"Hey Jarvis" 得分 0.99 以上，中英文干扰句得分接近 0。

| 环节 | 选项（`[voice]`） | 本地 / 云端 |
|---|---|---|
| 唤醒词 | `openwakeword`（"Hey Jarvis"）/ `keyword`（"贾维斯"，每句话都会本地识别一次）/ `none` | 本地 |
| 端点检测 | webrtcvad，没装则用能量阈值 | 本地 |
| 识别 | `sensevoice` / `mlx_whisper` / `faster_whisper` / `openai_compat` | 前三个本地 |
| 合成 | `say` / `edge`（`zh-CN-YunxiNeural`，英式管家感用 `en-GB-RyanNeural`）/ `elevenlabs` / `openai_compat` | `say` 本地，其余云端；云端失败自动退回 `say` |

## 隐私：哪些数据会离开你的电脑

| 去向 | 内容 |
|---|---|
| 模型服务商（Anthropic，或你配置的 OpenAI / 中转） | 对话、系统提示词（人格、记忆、技能索引）、当前窗口标题、工具结果（包括 `timeline` 活动记录、`screen_look` 的截图与 OCR 文字）、主动评审的活动描述（截图默认不发，`attach_screenshot = true` 才发） |
| OpenAI 账号服务（auth.openai.com） | 只有用 ChatGPT 账号登录时：OAuth 授权、令牌刷新与撤销；令牌只存在本机 `~/.javis/auth/` |
| Open-Meteo | 查天气的城市名 |
| 微软 / ElevenLabs 等 | 只有选了云端 TTS/STT 时：要朗读的文字 / 你的录音 |

其余（时间线、截图、记忆、技能、会话、语音模型）都只在本地。隐私黑名单（默认 1Password、钥匙串等）里的应用不截屏、不记标题。
在设置里保存的 API Key 只存在本机钥匙串（服务名 `Javis`），设置界面只显示末 4 位。

## 数据目录 `~/.javis`

```
SOUL.md          人格（随意编辑，永不覆盖）
memories/        MEMORY.md、USER.md
skills/          技能库（内置技能首次运行时同步进来）
cron/            jobs.json、每次执行的输出存档
models/          本地语音模型
auth/            ChatGPT 登录凭证（目录 0700、文件 0600；退出登录即删除令牌）
screenshots/     截图（默认保留 3 天）
javis.db         活动时间线、会话全文索引、主动建议与反馈
javis.log        日志
app.log          从 Javis.app 启动时的标准输出（未捕获的异常会在这里）
run/             单实例锁、给正在运行的 Javis 的请求（如“打开设置”）
```

## 代码结构

```
javis/
├── perception/    感知：前台窗口、空闲时长、截屏（ScreenCaptureKit）都直接调系统接口；Apple Vision OCR
├── memory/        活动段、SQLite（时间线 / 会话 FTS5 / 建议反馈）、Hermes 式记忆、摘要
├── skills/        Hermes 式技能库与 frontmatter 解析
├── agent/         系统提示词组装、会话编排（冻结提示词、复盘、晨报、日报）、安全扫描
├── tools/         工具注册表与审批、记忆/技能/定时任务工具、观察工具、macOS 控制、天气日历
├── llm/           模型接口：anthropic、openai_responses（GPT-6.x，API Key 或 ChatGPT 套餐）、openai_compat、mock、factory
├── auth/          ChatGPT 账号登录：OAuth + PKCE、ID Token 验签、令牌刷新与撤销
├── proactive/     触发器 → 打扰策略 → LLM 评审 → 投递
├── scheduler/     自然语言时间解析、定时任务管理与执行
├── voice/         麦克风与 VAD、唤醒词、识别、合成、语音主循环
├── interaction/   系统通知、审批对话框、菜单栏
├── ui/            设置界面：settings_api（校验、写回配置、各种操作）、settings_window（原生窗口 + WKWebView）、
│                  web/settings.html（界面）、appbundle（打包 Javis.app）、system（权限、开机启动）
├── secrets.py     API Key 存取（macOS 钥匙串）
├── instance.py    单实例锁与请求文件
├── app.py         组装与主循环
└── __main__.py    命令行
skills/            内置技能
tests/             单元测试（不发真实请求、不录音）
config.example.toml  示例配置（第一次运行时复制成 config.toml）
```

## 扩展

- **模型**：继承 `javis.llm.base.LLMProvider`，实现 `complete()`（要工具就实现 `chat()`），
  用 `javis.llm.factory.register("name", "pkg.module:Class")` 注册。
- **触发器**：在 `proactive/triggers.py` 继承 `Trigger`，实现 `check(ctx) -> Candidate | None`，加入 `ALL_TRIGGERS`。
- **工具**：创建 `javis.tools.base.Tool(name, description, parameters, handler, approval=...)`，在 `app.py` 的 `_build_registry` 里注册。
- **技能**：见上文；内置技能放在项目根目录 `skills/`。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests
```

覆盖：记忆语义（容量、去重、安全扫描）、技能（参数校验、内置同步、条件激活、斜杠命令）、中文会话检索、
Claude 与 OpenAI Responses 的工具循环（用假客户端：只追加历史、推理条目回传、步数上限、图片结果、审批拒绝、fallback 回传、pause_turn）、
会话编排（提示词冻结、技能变更提示、后台复盘）、自然语言定时、语音端点检测与关键词唤醒、主动触发链路、
ChatGPT 登录（PKCE、ID Token 验签、真实本地回调、令牌轮换与撤销、套餐模式的流式调用与错误处理）、
设置界面（字段校验、保留注释写回、模型来源切换的一致性检查、假钥匙串存取、单实例与请求、Javis.app 结构、App 内运行项目 Python 与启动器信号转发、页面与后端接口对应）、
通知（用假的通知中心：等待授权、用户关闭后不打扰、系统拒绝时退回 osascript、长文截短与点开看全文）、
示例配置（第一次运行时生成 config.toml，不覆盖已有文件）。

每次推送和 Pull Request 都会在 GitHub Actions 的 macOS 环境里自动跑这些测试。

## 后续路线

- [ ] 训练中文唤醒词"贾维斯"的 openWakeWord 模型（替代较耗电的 `keyword` 方案）
- [ ] 流式回复 + 流式 TTS，降低语音延迟；播报中可以插话打断
- [ ] 接入 MCP，连接邮件、GitHub 等外部服务
- [ ] 打包成 .app（py2app），开机自启
- [ ] 活动段语义摘要 + 向量检索

## 参与贡献

欢迎提 Issue 和 Pull Request。开发环境、测试命令和提交约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。
发现安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提 Issue。

## 致谢与引用

Javis 借鉴和使用了下面这些公开项目与服务，在此致谢。各自的许可证和使用条件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**设计参考**：借鉴的是设计思路，代码由 Javis 独立实现，仓库里没有它们的源代码。

- [Hermes Agent](https://github.com/NousResearch/hermes-agent)（Nous Research，MIT）：记忆与技能的整体设计，包括有字符上限的 `MEMORY.md` / `USER.md`、
  会话全文检索、`SKILL.md` 技能与后台复盘、定时任务格式、会话内冻结系统提示词、写入记忆前的安全扫描。
- [Agent Skills](https://agentskills.io)（Apache-2.0）：技能目录结构和 `SKILL.md` 的 frontmatter 格式。
- [OpenAI Codex](https://github.com/openai/codex)（Apache-2.0）：ChatGPT 账号模型目录里各字段的含义（`visibility`、`supported_reasoning_levels` 等）。
- [CC Switch](https://github.com/farion1231/cc-switch)（MIT）：在应用里用 ChatGPT 账号登录的交互思路。Javis 不读取、也不复用它保存的登录凭证。
- OpenAI 的 [Sign in with ChatGPT 开发者文档](https://developers.openai.com/siwc/token-sharing-open-source)：ChatGPT 账号登录按这份官方文档实现。
- 「贾维斯」的形象灵感来自《钢铁侠》电影里的 AI 管家 J.A.R.V.I.S.。Javis 与 Marvel、Disney 没有任何关系，也没有使用任何相关素材。

**运行时下载的模型**：运行 `python -m javis voice-setup` 时下载到本机，不在仓库里。

- [openWakeWord](https://github.com/dscripka/openWakeWord) 的 `hey_jarvis` 唤醒词模型：采用 CC BY-NC-SA 4.0，**不允许商用**。
  用于商业场景时，请自己训练唤醒词模型，或者改用 `keyword` 唤醒方式。
- 阿里巴巴通义实验室的 [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)（SenseVoiceSmall）语音识别模型，用的是
  [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 转换的 int8 ONNX 版本，按 FunASR 模型开源协议使用。

**在线服务**

- 天气数据来自 [Open-Meteo.com](https://open-meteo.com/)，采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可；免费接口只限非商业使用。
- 模型服务：Anthropic Claude API、OpenAI API / ChatGPT；可选的 Microsoft Edge 在线语音（通过 edge-tts）和 ElevenLabs 语音合成。

**开源库**：[anthropic](https://github.com/anthropics/anthropic-sdk-python)、[rumps](https://github.com/jaredks/rumps)、[PyObjC](https://github.com/ronaldoussoren/pyobjc)、
[tomlkit](https://github.com/python-poetry/tomlkit)、[PyYAML](https://github.com/yaml/pyyaml)、[certifi](https://github.com/certifi/python-certifi)；
语音功能另外用到 NumPy、python-sounddevice（含 PortAudio）、webrtcvad-wheels、openWakeWord、ONNX Runtime、sherpa-onnx 和 edge-tts。

Claude 是 Anthropic 的商标；ChatGPT、Codex 是 OpenAI 的商标；钢铁侠和 J.A.R.V.I.S. 是 Marvel 的商标；macOS 是 Apple 的商标。
Javis 是独立的开源项目，与这些公司没有隶属或背书关系。

## 许可证

[MIT](LICENSE) © 2026 Subakuin。第三方组件按各自的许可证使用，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
