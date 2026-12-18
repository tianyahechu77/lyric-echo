# 参与完善 LyricEcho

先说一句：**这个项目还很粗糙，非常欢迎你一起来改。** 不管是一行文档修正、一个 Bug 报告，还是重构某个模块，都算数。

## 最欢迎的几类贡献

- **Bug 报告 / 使用反馈**：按下方模板开 Issue，把「系统版本、Python 版本、做什么时出的问题、日志/自检报告里的关键行」写清楚。自检报告在项目目录 `selfcheck\自检报告.md`，日志在 `%LOCALAPPDATA%\LyricEcho\lyricecho.log`。
- **歌词源适配**：网易云、酷狗、Shazam 都是非官方接口，失效是常态。换一个可用接口、加一个新歌词源，都是实打实的帮助。
- **测试与 CI**：给 `lyric_echo/overlay.py`、`panel.py` 补测试；或加 GitHub Actions，至少把 `py_compile` 和 `tests/` 里的三个脚本跑起来。
- **安装体验**：把「装 Python → 建 venv → 下模型 → 启动」做成一键脚本 / 安装包 / 发布绿色版。
- **识别能力**：流式识别、降低内存占用、更多语种/方言、更好的翻唱对齐。
- **跨平台**：目前只支持 Windows；macOS / Linux 需要替换 WASAPI 回环（`lyric_id/capture.py`、`lyric_echo/audio.py`）与 Win32 全局热键（`lyric_echo/hotkeys.py`）。
- **文档与翻译**：英文 README、界面 i18n、使用教程、演示视频。

## 开发环境

```powershell
git clone https://github.com/tianyahechu77/lyric-echo.git
cd lyric-echo
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python tools\download_model.py
```

改动后请至少跑一遍：

```powershell
# 全量语法检查（跳过 .venv）
Get-ChildItem -Recurse -Filter *.py | Where-Object { $_.FullName -notmatch '\\\.venv\\' } | ForEach-Object { .venv\Scripts\python -m py_compile $_.FullName }
# 三组自测
.venv\Scripts\python tests\test_core.py
.venv\Scripts\python tests\test_follow.py
.venv\Scripts\python tests\test_melody.py
```

界面改动（悬浮窗、控制台）目前没有自动化测试，请在本地实际启动 `app.py` 手测一遍，并在 PR 描述里写上测过的系统版本与场景。

## 提 PR 的建议

- 一个 PR 只做一件事，标题写清楚改了什么；描述里写原因、改法、怎么验证的。
- 保持现有代码风格（中文注释、标准库 + 现有依赖为主）；新增第三方依赖请说明必要性并更新 `requirements.txt`。
- 不要提交：`models/`、`selfcheck/`、日志、`%LOCALAPPDATA%\LyricEcho\` 下的本地数据，以及任何个人路径或账号信息。
- **不接受**：绕过歌词接口做盗版歌词内容分发、把用户音频上传到未说明的服务器、破坏隐私说明的改动。

## Issue 模板

```
系统：Windows 10 / 11（具体版本号）
Python：3.x
怎么装的：git clone / 下载 zip；模型是 download_model.py 下的吗
做了什么：打开软件 → 播放某首歌 → …
期望结果：
实际结果：（可贴状态栏文字、lyricecho.log 中最后 20 行、自检报告中的「问题统计」）
```

## 联系与打赏

- 邮箱：773842781@qq.com（合作、转载、不方便公开反馈的问题）
- 仓库：https://github.com/tianyahechu77/lyric-echo
- 如果觉得有用想打赏，README 末尾有微信 / 支付宝的码，完全自愿。