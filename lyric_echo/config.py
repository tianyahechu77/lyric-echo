"""全局配置与数据目录。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "LyricEcho"
APP_TITLE = "LyricEcho 听音歌词"

DEFAULTS = {
    "device": "",                 # 回环设备名，空=跟随默认扬声器
    "detect_interval": 7,         # 未识别到歌曲时的重试间隔（秒）
    "verify_interval": 10,        # 已识别歌曲后的复核间隔（秒）；越小切歌跟得越快
    "silence_db": -52.0,          # 判定为“有歌”的 RMS 分贝
    "silence_hold": 2.0,          # 连续静音多久算没歌（秒）
    "pause_db": -74.0,            # 低于此电平视为播放器暂停/结束，歌词计时冻结
    "lines": 3,                   # 悬浮窗显示行数 1/2/3（兼容旧的 5）
    "vertical": False,            # 竖排（中文竖写）显示
    "font_family": "Microsoft YaHei UI",
    "font_size": 34,
    "bold": True,
    "show_title": True,           # 悬浮窗顶部显示歌名
    "bg_opacity": 0.30,           # 背景不透明度 0~1
    "bg_radius": 18,
    "base_color": "#FFFFFF",
    "accent_color": "#FFC53D",
    "click_through": True,
    "overlay_geometry": None,     # [x, y, w, h]（横排）
    "overlay_geometry_v": None,   # [x, y, w, h]（竖排，位置记忆独立）
    "overlay_visible": True,
    "convert_zh": True,           # 繁体歌词转简体
    "prefer_netease": False,      # 歌词优先网易云（默认 LRCLIB 优先）
    "auto_ingest": True,          # 识别成功就自动入库（存 ASR 文本/时长版本）
    "auto_calibrate": True,       # 边唱边自动测速，自适应不同人/不同速度
    "first_run_done": False,
    "last_song": None,
}


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".lyricecho")
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def lyrics_dir() -> Path:
    d = data_dir() / "lyrics"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_dir() -> Path:
    d = data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path() -> Path:
    return data_dir() / "lyricecho.log"


class Config:
    def __init__(self) -> None:
        self.path = data_dir() / "config.json"
        self.data = dict(DEFAULTS)
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
        except Exception:
            pass

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value):
        self.data[key] = value
        self.save()

    def get(self, key, default=None):
        return self.data.get(key, DEFAULTS.get(key, default))

    def update(self, **kwargs):
        self.data.update(kwargs)
        self.save()

    def save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel
