# 第三方声明

Javis 自己的代码按 [LICENSE](LICENSE) 发布。本文列出 Javis 借鉴设计、依赖、在运行时下载或调用的第三方项目、模型和服务，以及它们各自的许可证或使用条件。
这里只是摘要，一切以各项目的原始许可证和条款为准。发现遗漏或写错的地方，欢迎提 Issue。

## 1. 设计参考

下面这些项目提供了设计思路。Javis 的实现是独立编写的，仓库里不包含它们的源代码。

| 项目 | Javis 借鉴了什么 | 许可证 |
|---|---|---|
| [Hermes Agent](https://github.com/NousResearch/hermes-agent)，Copyright (c) 2025 Nous Research | 记忆与技能的整体设计：由 Agent 自己维护、有字符上限的 `MEMORY.md`（2200）和 `USER.md`（1375）；会话原文存进 SQLite、用 FTS5 检索；`SKILL.md` 技能、渐进式加载和后台复盘沉淀；定时任务格式；系统提示词的组装顺序和会话内冻结；写入记忆前的安全扫描 | MIT |
| [Agent Skills](https://agentskills.io)（[agentskills/agentskills](https://github.com/agentskills/agentskills)） | 技能目录结构和 `SKILL.md` 的 frontmatter 格式 | Apache-2.0 |
| [OpenAI Codex](https://github.com/openai/codex) | ChatGPT 账号模型目录里各字段的含义（`visibility`、`supported_reasoning_levels`、`upgrade` 等），用来在设置里列出账号能用的模型 | Apache-2.0 |
| [CC Switch](https://github.com/farion1231/cc-switch) | 在应用里用 ChatGPT 账号登录的交互思路。Javis 不读取、也不复用 CC Switch 或 Codex 保存的登录凭证 | MIT |
| OpenAI 的 [Sign in with ChatGPT 开发者文档](https://developers.openai.com/siwc/token-sharing-open-source) | ChatGPT 账号登录（OAuth + PKCE、动态注册客户端、ID Token 校验）按这份官方文档实现 | — |
| 《钢铁侠》系列电影里的 J.A.R.V.I.S. | 「贾维斯」式 AI 管家的形象灵感。Javis 与 Marvel、Disney 没有任何关系，没有使用任何相关的图像、声音或其他素材 | — |

## 2. 运行时下载的模型

这两个模型由 `python -m javis voice-setup` 下载到你的电脑上，**不在本仓库里，也不随 Javis 分发**。使用前请先阅读它们的许可证。

### openWakeWord 预训练模型（`hey_jarvis`）

- 来源：[dscripka/openWakeWord](https://github.com/dscripka/openWakeWord)，由 openwakeword 库下载
- 用途：唤醒词 "Hey Jarvis"
- 许可证：openWakeWord 的代码是 Apache-2.0；它的**预训练模型采用 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)，不允许商业使用**（原因是训练数据里有许可证未知或受限的数据集）
- 用于商业场景时，请自己训练唤醒词模型，或者把唤醒方式改成 `keyword`（本地识别「贾维斯」）或 `none`

### SenseVoiceSmall 语音识别模型

- 来源：阿里巴巴通义实验室的 [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)。Javis 下载的是 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 发布的 int8 ONNX 转换版
  `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09`（约 166 MB），保存在数据目录的 `models/sensevoice/` 下（默认 `~/.javis/models/sensevoice/`）
- 用途：本地识别中文、英文、日语、韩语和粤语
- 许可证：SenseVoice 的代码是 MIT；模型权重适用 [FunASR 模型开源协议 v1.1](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE)。
  按协议第 2.2 条，使用、复制、修改和分享时要注明出处和作者，并保留模型名称。本模型为阿里巴巴集团 FunASR / FunAudioLLM 团队发布的 **SenseVoiceSmall**
- SenseVoice 维护者的[官方说明](https://github.com/QwenAudio/SenseVoice/issues/334#issuecomment-5083546605)确认：遵守协议时可以商业使用官方权重。第三方转换版本（包括上面的 ONNX 版）请另行确认其条款

## 3. 依赖的开源库

这些库由你用 `pip install -r requirements.txt`（语音功能另加 `requirements-voice.txt`）安装，不随本仓库分发。
Javis 只通过 `import` 使用它们，没有修改或打包它们的代码。下表的许可证依据撰写时的版本，以你安装的版本为准。

| 库 | 用途 | 许可证 |
|---|---|---|
| [anthropic](https://github.com/anthropics/anthropic-sdk-python) | Claude API 官方 SDK | Apache-2.0 |
| [rumps](https://github.com/jaredks/rumps) | 菜单栏 App | BSD-3-Clause |
| [PyObjC](https://github.com/ronaldoussoren/pyobjc)（pyobjc-framework-Vision、Quartz、ApplicationServices、ScreenCaptureKit、WebKit、UserNotifications 等） | 调用 Apple Vision（本地 OCR）、Quartz（空闲时长、窗口列表）、ApplicationServices（辅助功能接口，读取当前窗口标题）、ScreenCaptureKit（截屏）、WebKit（设置窗口）、UserNotifications（以 Javis 的名义发通知）和 AppKit | MIT |
| [tomlkit](https://github.com/python-poetry/tomlkit) | 写回 `config.toml` 时保留注释和顺序 | MIT |
| [PyYAML](https://github.com/yaml/pyyaml) | 解析技能的 frontmatter（可选，没有时用内置的简易解析） | MIT |
| [certifi](https://github.com/certifi/python-certifi) | HTTPS 根证书（Mozilla CA 证书包） | MPL-2.0 |

语音功能（可选，`requirements-voice.txt`）：

| 库 | 用途 | 许可证 |
|---|---|---|
| [NumPy](https://github.com/numpy/numpy) | 音频数据处理 | BSD-3-Clause（另含少量其他宽松许可的组件） |
| [python-sounddevice](https://github.com/spatialaudio/python-sounddevice) | 麦克风录音，自带 [PortAudio](https://www.portaudio.com/) | MIT（PortAudio 也是 MIT） |
| [webrtcvad-wheels](https://github.com/daanzu/py-webrtcvad-wheels) | 语音端点检测（WebRTC VAD） | MIT（WebRTC 部分为 BSD-3-Clause） |
| [openWakeWord](https://github.com/dscripka/openWakeWord) | 唤醒词检测 | Apache-2.0（预训练模型见第 2 节） |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | 运行唤醒词模型（随 openWakeWord 安装） | MIT |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | 运行 SenseVoice 识别模型 | Apache-2.0 |
| [edge-tts](https://github.com/rany2/edge-tts) | 可选：调用 Microsoft Edge 的在线神经语音 | LGPL-3.0（其中 `srt.py` 为 MIT） |

另外两个可选的识别引擎默认不安装：[mlx-whisper](https://github.com/ml-explore/mlx-examples)（MIT）和 [faster-whisper](https://github.com/SYSTRAN/faster-whisper)（MIT）。它们使用的 Whisper 模型由 OpenAI 以 MIT 许可证发布。

## 4. 在线服务和数据

只有在你启用相应功能时，Javis 才会访问这些服务。哪些数据会发出去，见 README 的「隐私：哪些数据会离开你的电脑」一节。

| 服务 | 用途 | 条款 |
|---|---|---|
| [Open-Meteo](https://open-meteo.com/) | 天气预报和城市地理编码 | 天气数据采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，需要署名：**天气数据来自 Open-Meteo.com**。免费接口只限非商业使用，商用需要另行订阅 |
| [Anthropic Claude API](https://www.anthropic.com/) | 默认的模型服务 | 按 Anthropic 的服务条款，API 用量单独计费 |
| [OpenAI API / ChatGPT](https://openai.com/) | 可选的模型服务：用 API Key 按量计费，或用 ChatGPT 账号登录使用套餐额度 | 按 OpenAI 的服务条款 |
| Microsoft Edge 在线语音（通过 edge-tts） | 可选的语音合成 | 非官方接口，按微软的服务条款，可能随时变化 |
| [ElevenLabs](https://elevenlabs.io/) | 可选的语音合成 | 按 ElevenLabs 的服务条款 |

Javis 还使用了 macOS 自带的能力：Apple Vision 文字识别、ScreenCaptureKit 截屏、辅助功能接口（读取窗口标题）、`say` 语音合成，以及通过 AppleScript 读取日历、控制应用。没装 PyObjC 时，观察功能退回系统自带的 `osascript`、`ioreg` 和 `screencapture` 命令。

## 5. 商标

Claude 是 Anthropic 的商标；ChatGPT、Codex、GPT 是 OpenAI 的商标；钢铁侠（Iron Man）和 J.A.R.V.I.S. 是 Marvel 的商标；macOS 是 Apple 的商标。
本项目提到这些名称只是为了说明兼容性和来源。Javis 是独立的开源项目，与上述公司没有隶属、合作或背书关系。
