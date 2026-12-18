# LyricEcho · 听音歌词

**不用麦克风，听系统声音，自动把正在唱的那句歌词浮在桌面上。**

一边在电脑上放歌（网易云、QQ 音乐、B 站、抖音、直播、KTV 伴奏都行），LyricEcho 一边听系统正在播放的声音：离线语音识别 → 三路融合识曲 → 拉取同步歌词 → 悬浮窗逐字高亮。适合自己练歌、直播、听外文歌、给家人放歌时顺手看词。

![悬浮歌词窗](docs/overlay-screenshot.png)

> 上图是悬浮窗在 V2 竖排两列模式下的实际渲染效果（192×967 透明浮层贴在深色背景上展示）。
> 正在唱的那列用强调色高亮，另一列用底色；进度随时间逐字向下染色。

> **⚠️ 项目现状：能用，但远不完善。**
> 这是个人业余时间写出来的工具，粗糙的地方不少（详见 [已知限制](#已知限制它现在哪里不行)）。它能跑、也确实帮到了我自己，所以开源出来；但只靠一个人迭代太慢，**欢迎任何人提 Issue、改代码、补文档，一起把它做完善**（见 [参与完善与联系作者](#参与完善与联系作者)）。

---

## 作者的话：它现在很小，但我希望它能走到更多地方

说实话，我最初只是想做一个「能把歌词显示出来」的小工具，没想到真做起来会这么复杂：要采集系统声音、要跑离线语音识别、要把歌词、旋律和指纹三路结果融合，还要跟得上翻唱的时间轴。越做越觉得，想把它做「小」，反而比做「大」更难。

如果改用收费的识别 API，这条路大概会简单很多——不用背着 740MB 的模型，也不用自己维护一套融合逻辑。但收费、要联网、要账号，也就意味着它很难成为一个人人随手就能用的小东西。所以我还是选了现在这条笨一点的路。

我真正想看到的，是它**足够小、足够轻**：能跑在手机上、车机上，能跑在 HUD（抬头显示，就是把画面投到前挡风玻璃上的那种设备——我一直记不住它那串英文）上；如果再有一块专门用来显示歌词的小硬件跟它配套，那就更好了。**能随时随地看到正在唱的那句词**，对我来说真的是一件很美妙的事。

但我也清楚自己能力有限，一个人走不到那么远。所以把它开源出来——**如果你刚好懂移动端、车机适配、嵌入式或硬件，非常欢迎来一起做**；哪怕只是提个想法、改一行代码、补一段文档，都是在帮它往前走一步。

**愿望清单（想到哪写到哪，没有排期）**

- [ ] 手机端：让 Android 平板 / 闲置旧手机当歌词副屏
- [ ] 车机：Android 车机等开放设备（CarPlay 这类封闭平台暂时不敢想）
- [ ] HUD / AR 眼镜等玻璃映射设备
- [ ] 配套的歌词小硬件（比如 ESP32 + 小屏）
- [ ] 更轻量的云端识别模式，给低配设备用
- [ ] 英文文档，让更多人能参与进来

---

## 特性

- **不占麦克风**：用 WASAPI 回环（loopback）直接抓系统输出，耳机/外放/蓝牙都行，不录音、不上传音频文件。
- **三路融合识曲**：不靠单一手段，加权投票，抗改词、抗翻唱、抗跑调。
  - 歌词路 `0.45`：离线 ASR 出歌词文本 → 拼音模糊匹配本地索引 + 网易云歌词搜索
  - 旋律路 `0.20`：F0 轮廓 + 音符级音程 + 子序列 DTW，改词/跑调也能认
  - 指纹路 `0.35`：Shazam 听歌识曲（对原版伴奏最准）
- **悬浮歌词窗**：无边框 / 置顶 / 半透明 / 圆角 / 鼠标穿透；横排或中文竖排多列；1～3 行；当前行逐字染色；多屏位置独立记忆。
- **歌词来源**：LRCLIB → 网易云 → 酷狗 → Megalobiz 自动回退；带语种校验，防止中文歌配到韩文/英文歌词；可选繁体转简体。
- **时间轴校准**：全局偏移微调（快捷键 0.2s / 1.0s）、一键把某行锚定到当前时刻、“逐行校准”页与“LRC 原文”编辑、翻唱/变速版**自动测速**（估出倍率后把整条时间轴伸缩）。
- **控制台**：当前歌词、歌词库、在线搜索、设置，共 4 页；托盘常驻；11 个全局快捷键。
- **命令行**：`python -m lyric_id` 支持 `wav / live / text / daemon / index / melody-index`，可离线批量建库。
- **自检看门狗**：随程序启动，盯着主进程、录崩溃与日志，异常退出自动拉起，并把现场整理成自检报告。

## 工作原理

```
系统正在播放的声音
        │  WASAPI 回环采集（audio.py，环形缓冲，连续在录）
        ▼
   截最近 ~12s ──▶ 离线 ASR：sherpa-onnx + FireRedASR2-CTC int8（recognize.py）
        │
        ├──▶ 歌词路 0.45：歌词文本 → 本地索引(拼音) / 网易云歌词搜索
        ├──▶ 旋律路 0.20：F0 轮廓 + 音程序列 + 子序列 DTW（melody.py）
        └──▶ 指纹路 0.35：Shazam 指纹（shazamio）
        │
        ▼
   fusion.py 加权融合 + 分数阈值判定 ──▶ 歌名 / 歌手 / 时长
        │
        ▼
   拉同步歌词 LRC（本地歌词库 → 在线多源回退）
        │
        ▼
   core.py：偏移 / 倍率 / 当前行定位 / 行内进度内推 / 自动测速 / 自动入库
        │
        ├──▶ overlay.py  悬浮歌词窗（QML 逐字染色，竖排/横排，穿透）
        └──▶ panel.py    控制台（校准 / 歌词库 / 在线搜索 / 设置）
```

## 系统要求

- **Windows 10 / 11（64 位）** —— 桌面端依赖 WASAPI 回环与 Win32 全局热键，目前仅支持 Windows（在 Windows 10 19045 上实测）。
- **Python 3.10+**（在 3.13 上实测）。
- 首次运行需下载约 520 MB 的语音模型（解压后约 740 MB）。
- 需要能访问外网：Shazam 指纹识别、歌词接口；不想联网可用 `--offline` 关闭在线部分。

## 安装

```powershell
git clone https://github.com/tianyahechu77/lyric-echo.git
cd lyric-echo

python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 下载离线语音模型到 models\（约 520MB，国内走 ModelScope，失败自动换 GitHub）
.venv\Scripts\python tools\download_model.py

# 启动（后台无黑框）
.venv\Scripts\pythonw app.py
```

之后的每次启动直接双击 `start.bat` 即可（会优先用项目里的 `.venv`）。

> **模型下载不动？** 手动下载 `sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25.tar.bz2`
> 并解压到 `lyric-echo\models\`（保证 `models\sherpa-onnx-fire-red-asr2-...\model.int8.onnx` 存在）。
> 下载地址可用 `python tools\download_model.py --check` 打印。

## 使用

启动后没有主窗口，只有**悬浮歌词窗** + **任务栏托盘图标**。第一次运行会自动弹出控制台。放歌，等 5～15 秒，歌名出现，歌词跟上。

### 快捷键（全局生效）

| 快捷键 | 作用 |
| --- | --- |
| `Ctrl+Alt+←` / `Ctrl+Alt+→` | 歌词偏移 −0.2s / +0.2s（歌词显示延后一点 / 提前一点） |
| `Ctrl+Alt+Shift+←` / `→` | 歌词偏移 −1.0s / +1.0s |
| `Ctrl+Alt+S` | 锚定：把当前高亮的这句歌词对齐到当前播放时刻 |
| `Ctrl+Alt+↑` / `↓` | 字号 +2 / −2 |
| `Ctrl+Alt+Shift+↑` / `↓` | 时间轴倍率 +0.01 / −0.01 |
| `Ctrl+Alt+L` | 开/关鼠标穿透（关掉后可用鼠标拖悬浮窗、调大小） |
| `Ctrl+Alt+H` | 显示/隐藏悬浮窗 |

### 托盘菜单

`打开控制台` · `显示悬浮歌词` · `鼠标穿透` · `重新识别` · `退出`

- 双击托盘图标 = 打开控制台。
- 单实例：重复启动只会弹提示“已经在运行了”，不会再开出第二个。

### 控制台

- **当前歌词**：现在在唱哪首、进度、状态；可对歌词做逐行校准（把某行锚到当前时刻）、直接编辑 LRC 原文、改偏移/倍率、重新识别。
- **歌词库**：本地已入库的歌曲与歌词，可搜索、删除、改对齐。
- **在线搜索**：按歌名歌手搜 LRCLIB / 网易云候选歌词，人工指定覆盖。
- **设置**：行数、横竖排、字体字号、配色、透明度、背景、采集阈值、识别间隔、歌词源偏好、自动入库、自动测速等，改完即时生效并写入 `config.json`。

### 悬浮窗怎么调

- 先按 `Ctrl+Alt+L` 关掉鼠标穿透，然后直接拖动 / 拖边角缩放；位置按屏幕和横竖排分别记忆。
- 竖排模式下每列从右往左排；高亮列是当前句，下一句是预备列。

## 配置

配置文件：`%LOCALAPPDATA%\LyricEcho\config.json`（一般不用手改，设置页会写入）。常用项：

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `vertical` | `false` | 竖排显示（中文竖写，多列） |
| `lines` | `3` | 悬浮窗显示行数 1 / 2 / 3 |
| `font_family` / `font_size` / `bold` | `Microsoft YaHei UI` / `34` / `true` | 字体 |
| `base_color` / `accent_color` | `#FFFFFF` / `#FFC53D` | 底色 / 当前句强调色 |
| `bg_opacity` / `bg_radius` | `0.30` / `18` | 背景透明度 / 圆角 |
| `show_title` | `true` | 悬浮窗顶部显示歌名 |
| `click_through` | `true` | 鼠标穿透 |
| `device` | `""` | 采集设备名关键词，空 = 跟随默认扬声器 |
| `detect_interval` / `verify_interval` | `7` / `10` | 未识别时 / 已识别后的识别间隔（秒） |
| `silence_db` / `silence_hold` / `pause_db` | `-52` / `2` / `-74` | 安静判定阈值（dB）/ 静音保持 / 暂停判定 |
| `prefer_netease` | `false` | 歌词源优先网易云（默认 LRCLIB 优先） |
| `convert_zh` | `true` | 繁体歌词转简体 |
| `auto_ingest` | `true` | 识别成功自动写入本地歌词库 |
| `auto_calibrate` | `true` | 自动测速（自适应不同人/不同速度） |

## 命令行

识别引擎也可以单独用（需要先装好模型）：

```powershell
# 识别一个 wav 文件
.venv\Scripts\python -m lyric_id wav tests\sample_tts.wav

# 现场录 10 秒系统声音再识别
.venv\Scripts\python -m lyric_id live --seconds 10

# 只用歌词文本检索
.venv\Scripts\python -m lyric_id text "十年之前我不认识你"

# 常驻监听（录系统声音 → 识别 → 打印结果，并在 current_lyric.txt 写当前行）
.venv\Scripts\python -m lyric_id daemon

# 离线：不联网（关掉网易云歌词搜索和 Shazam）
.venv\Scripts\python -m lyric_id --offline wav tests\sample_tts.wav

# 建本地歌词索引 / 旋律库（喂 .lrc 或 .txt 歌词目录）
.venv\Scripts\python -m lyric_id index D:\lyrics
.venv\Scripts\python -m lyric_id melody-index D:\lyrics
```

`--db` 可指定索引文件；`--model` 可指定模型目录名或绝对路径；`--no-melody` / `--no-fp` 可单独关闭两路。

## 目录结构

```
lyric-echo/
├─ app.py                    入口：托盘、全局热键、单实例、自检看门狗管理
├─ start.bat                 双击启动（优先 .venv 的 pythonw）
├─ requirements.txt
├─ lyric_echo/               桌面端（PySide6）
│  ├─ config.py              配置与数据目录
│  ├─ audio.py               WASAPI 回环采集
│  ├─ recognize.py           三路识别调度与采纳阈值
│  ├─ core.py                状态机：偏移/倍率/定位/自动测速/自动入库
│  ├─ lyrics.py              在线歌词：搜索 + 多源回退 + 语种校验
│  ├─ library.py             本地歌词库（SQLite）
│  ├─ overlay.py             悬浮歌词窗
│  ├─ panel.py               控制台四页
│  └─ hotkeys.py             全局热键（Win32 RegisterHotKey）
├─ lyric_id/                 识别引擎（可独立命令行使用）
│  ├─ asr.py                 sherpa-onnx 离线 ASR
│  ├─ capture.py             系统内录
│  ├─ identify.py            歌词文本 → 本地索引检索（拼音编辑距离）
│  ├─ melody.py              旋律路：F0 轮廓 / 音程 / DTW
│  ├─ online.py              在线歌词搜索 + Shazam 指纹
│  ├─ fusion.py              三路加权融合
│  ├─ lyric_follow.py        歌词时间轴跟随/纠偏
│  ├─ index.py               索引库（SQLite + FTS）
│  ├─ daemon.py              常驻监听
│  ├─ config.py / norm.py / cli.py
├─ tools/
│  ├─ download_model.py      下载并解压语音模型
│  ├─ selfcheck.py           自检看门狗（随 app 启动）
│  ├─ stop_selfcheck.py      停止自检
│  ├─ diag.py / pack_diag.py 现场诊断 / 打包诊断包
├─ tests/
│  ├─ test_core.py           离线自测（索引/识别/归一化）
│  ├─ test_follow.py         歌词跟随 + 在线拉词（联网项失败会 SKIP）
│  ├─ test_melody.py         旋律路（合成音频）
│  └─ sample_tts.wav         测试音频
├─ docs/
│  ├─ overlay-screenshot.png 悬浮窗效果图
│  ├─ donate-wechat.png      微信打赏码
│  └─ donate-alipay.jpg      支付宝打赏码
├─ README.md · CONTRIBUTING.md · LICENSE · .gitignore
└─ models/                   （不提交）下载后的语音模型
```

## 数据在哪里

全部在 `%LOCALAPPDATA%\LyricEcho\`：

| 文件/目录 | 内容 |
| --- | --- |
| `config.json` | 设置 |
| `library.db` | 桌面端本地歌词库（歌名、偏移、自定义歌词、对齐） |
| `lyrics/` | 缓存下来的 LRC 歌词文本 |
| `cache/` | 临时缓存 |
| `lyric_index.db` | 命令行/引擎索引库（`index` 命令建的，桌面端可共用） |
| `lyricecho.log` | 运行日志 |
| `launch_err.log` / `crash_fault.log` | 启动错误 / 崩溃记录 |

删掉这个目录即可完全重置。项目目录下的 `selfcheck/` 是自检报告与心跳，删掉无妨。

## 隐私与联网

- **音频**：只在本机内存里处理。语音识别完全离线（模型在你的硬盘上）；不保存录音文件。
- **会联网的操作**（命令行可用 `--offline` 全部关掉；桌面端设置里可切换歌词源偏好）：
  - 指纹路：把最近一段约 12 秒的音频发给 **Shazam** 做听歌识曲；
  - 歌词路文本检索：把 ASR 出的歌词文本发给 **网易云音乐**做歌词搜索；
  - 拉歌词：访问 **LRCLIB / 网易云 / 酷狗 / Megalobiz** 的公开歌词接口；
  - 首次安装：下载模型文件。
- **歌词版权**归原作者与各平台所有，本工具只是检索与显示，不提供歌词下载分发；歌词接口为非官方公开接口，可能随时变动或限流。
- 日志与诊断包只在本机；`tools\pack_diag.py` 打出的诊断包请自行检查后再分享。

## 已知限制（它现在哪里不行）

**先说结论：LyricEcho 目前只是一个个人业余项目，能用，但远不是成熟产品。** 下面这些问题都是真实存在的，列出来是方便你判断要不要用、要不要来一起改：

### 稳定性和易用性

- **没有安装包、没有一键安装**：要自己装 Python、建虚拟环境、下模型，不熟命令行的人上手门槛偏高；也没有自动更新，升级得自己 `git pull`。
- **开机不自启**，崩溃后不会自己恢复（自检看门狗只能在本进程存活期间把退出的主程序拉起来）。
- **切歌不是瞬时的**：默认要等下一轮复核（约 10 秒）才切过去；冷启动后第一次识别可能要 5～15 秒。
- **没有拖动歌词定位 / 跳转播放位置之类的功能**：对不上只能改整体偏移、按行锚定或自动测速。
- **设置没有“恢复默认”，也没有导入/导出**；配置在 `%LOCALAPPDATA%\LyricEcho\config.json`，换机器不会跟着走。
- **多显示器、蓝牙耳机与扬声器来回切换、音频设备热插拔**等场景没充分测过，偶尔可能采不到声音或悬浮窗跑到屏幕外。

### 识别能力

- 纯音乐、长间奏、清唱、说唱快嘴、方言、小语种儿歌基本认不出来，或者结果很飘。
- 翻唱、现场版、变速/变调版，偏移和自动测速只能救回一部分，歌词仍可能对不上拍。
- 旋律路要自己先用 `melody-index` 建过旋律库才有候选；不建时自动退化成“歌词 + 指纹”两路。
- 只带了一个 ASR 模型（FireRedASR2-CTC 中英，740MB），内存占用不低，连同 PySide6 轻松 1GB+，低配机器会卡。
- 歌词只在“识别到歌名之后”才去拉，识别错了歌就会配错词，需要手动到“在线搜索”里换。

### 外部依赖

- **网易云、酷狗、Shazam 都是非官方接口**，随时可能失效、限流、改签名——这是目前最大的不确定项，坏了只能改代码。
- LRCLIB 对冷门歌、新歌、日韩歌的同步歌词覆盖有限；有些歌只有纯文本没有时间轴。
- 语种校验是启发式的，不能保证 100% 不配错歌词。

### 代码和工程

- 自动化测试只有 `tests/` 下 3 个脚本，覆盖的是识别/歌词逻辑；**悬浮窗和控制台 UI 没有自动化测试**，全靠手测。
- 没有 CI、没有 lint、没有类型检查；很多函数没有类型标注，注释是中文口语。
- 架构谈不上优雅：`panel.py` 已经 1000 行出头，`lyric_echo`（桌面端）和 `lyric_id`（引擎）两个包职责有历史遗留的交叉，有些逻辑写在 UI 层。
- 识别是“定时录一段再全量识别”，不是流式，所以天生有延迟。
- 只有中文界面和中文文档，没有 i18n，没有英文 README。
- 只支持 Windows 10/11，没有 macOS / Linux 桌面版。

## 常见问题

- **一直显示“正在识别/等待歌曲”**：先确认系统有声音输出且音量不为 0；再在控制台看“状态”，确认采到的是默认扬声器而不是麦克风；可换 `device` 试试。
- **悬浮窗不见了**：按 `Ctrl+Alt+H` 或点托盘菜单“显示悬浮歌词”；多屏拔插后位置可能跑到屏幕外，控制台里重置位置或 `Ctrl+Alt+L` 拖回来。
- **歌词总是早/晚半拍**：点 `Ctrl+Alt+←/→` 微调；或等当前句时按 `Ctrl+Alt+S` 锚定这一行；也可在“当前歌词”页点“自动测速”。
- **繁体歌名歌词**：默认开启 `convert_zh` 自动转简体。
- **自检报告在哪**：项目目录 `selfcheck\自检报告.md`（同目录还有 `issues.jsonl` 流水、`heartbeat.txt` 心跳）。
- **想完全退出**：托盘菜单“退出”（会在 `selfcheck\` 写一个退出标记，看门狗不会拉起）。

## 开发

```powershell
# 离线自测（9 项：索引 / 识别 / 归一化）
.venv\Scripts\python tests\test_core.py
# 歌词跟随 + 在线拉词
.venv\Scripts\python tests\test_follow.py
# 旋律路
.venv\Scripts\python tests\test_melody.py
```

`tools\selfcheck.py` 是随 app 启动的看门狗，排查问题时先看它产出的自检报告；`tools\pack_diag.py` 可把日志、报告、配置打包成诊断 zip。

## 参与完善与联系作者

这个项目很需要人帮忙，不管你会不会写代码：

- **报 Bug / 提需求**：直接在 [Issues](https://github.com/tianyahechu77/lyric-echo/issues) 开一条，说清现象、系统版本和复现步骤最好。
- **改代码**：Fork → 改 → 发 Pull Request。几条最希望有人帮忙的方向：
  - 把界面和文档翻成英文，补英文 README；
  - 给悬浮窗、控制台补自动化测试，或搭 GitHub Actions 自动跑 `tests/` 和语法检查；
  - 把“装 Python → 下模型 → 启动”做成小白也能用的安装包 / 一键脚本；
  - 歌词源适配：网易云、酷狗接口失效时的替代方案，更多语种支持；
  - 流式识别、降低内存占用；
  - macOS / Linux 版（需要替换 WASAPI 回环与 Win32 热键）。
- **补文档、写教程、录演示**同样欢迎。
- 提 PR 前请先跑一遍 `tests/` 里的三个脚本，说明改了什么；细则见 [CONTRIBUTING.md](CONTRIBUTING.md)。

**直接联系作者**：邮箱 **773842781@qq.com**（合作、转载、问题反馈都行；提 Issue 会更快被看到）。

## 打赏支持（完全自愿）

如果这个工具帮到了你，想请作者喝杯咖啡，可以扫下面的码。**不打赏也完全不影响使用**——本项目一直 MIT 开源，提 Issue、发 PR 同样是支持。

| 微信支付 | 支付宝 |
| :---: | :---: |
| <img src="docs/donate-wechat.png" width="250" alt="微信支付打赏码"> | <img src="docs/donate-alipay.jpg" width="250" alt="支付宝打赏码"> |
| 微信扫一扫 | 支付宝扫一扫 |

> 打赏是个人之间的赠与，不是购买商品或服务，不开发票，也不构成任何售后或功能承诺。

## 致谢

- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) —— 离线语音识别推理引擎
- [FireRedASR2](https://github.com/FireRedTeam/FireRedASR) —— 中文/英文 ASR 模型（由 csukuangfj 导出为 sherpa-onnx 的 onnx 版本）
- [shazamio](https://github.com/shazamio/ShazamIO) —— Shazam 听歌识曲
- [syncedlyrics](https://github.com/raitonoberu/syncedlyrics) —— 同步歌词多源拉取
- [PySide6](https://doc.qt.io/qtforpython-6/) · [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch) · [pypinyin](https://github.com/mozillazg/python-pinyin) · [zhconv](https://github.com/zhconv) · requests
- 歌词接口：LRCLIB、网易云音乐、酷狗音乐、Megalobiz

## License

[MIT](LICENSE) © 2026 tianyahechu77