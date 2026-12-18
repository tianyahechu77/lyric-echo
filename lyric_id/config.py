"""路径与全局常量。"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "LyricEcho"
PROJECT_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = PROJECT_DIR / "models"

# 运行数据（索引/日志）放 AppData，和桌面端共用同一个目录，避免跟源码混在一起
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "LyricEcho"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "lyric_index.db"
LOG_PATH = DATA_DIR / "lyric_id.log"
STATE_PATH = DATA_DIR / "current_lyric.txt"   # 命令行守护模式的歌词状态文件

SAMPLE_RATE = 16000           # ASR 统一 16k 单声道
DEFAULT_SECONDS = 10.0        # 现场录一段的默认长度
