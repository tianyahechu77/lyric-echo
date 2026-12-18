"""把自检结果、日志、配置打成一个 zip，方便排查问题时发给别人看。

用法：python tools\\pack_diag.py
产出：程序目录下 诊断包_YYYYmmdd_HHMM.zip
"""
from __future__ import annotations

import json
import os
import zipfile
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "LyricEcho"
OUT = APP / f"诊断包_{datetime.now():%Y%m%d_%H%M}.zip"

items = [
    (APP / "selfcheck" / "自检报告.md", "自检报告.md"),
    (APP / "selfcheck" / "issues.jsonl", "issues.jsonl"),
    (DATA / "lyricecho.log", "lyricecho.log"),
    (DATA / "launch_err.log", "launch_err.log"),
    (DATA / "config.json", "config.json"),
]

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for src, name in items:
        if src.exists():
            try:
                z.write(src, name)
            except Exception:
                pass
    # 库只带统计，不带歌词正文，避免体积和隐私
    try:
        import sqlite3
        db = DATA / "library.db"
        if db.exists():
            conn = sqlite3.connect(str(db))
            rows = conn.execute(
                "SELECT key,title,artist,duration,lang,hits,plays,offset_ms,rate,"
                "LENGTH(lrc) FROM songs ORDER BY updated DESC LIMIT 300").fetchall()
            cols = ["key", "title", "artist", "duration", "lang", "hits", "plays",
                    "offset_ms", "rate", "lrc_chars"]
            text = json.dumps([dict(zip(cols, r)) for r in rows], ensure_ascii=False, indent=1)
            z.writestr("library_index.json", text)
            conn.close()
    except Exception:
        pass
    env = {
        "packed_at": datetime.now().isoformat(timespec="seconds"),
        "app_dir": str(APP),
        "python": os.sys.executable,
    }
    z.writestr("env.json", json.dumps(env, ensure_ascii=False, indent=1))

print(OUT)
