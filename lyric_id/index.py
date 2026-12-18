"""本地歌词索引：SQLite FTS5(trigram) 全文检索。

为什么用 trigram：SQLite 默认的 unicode61 分词器对中文几乎无效（中文没有空格），
trigram 按三字滑窗建索引，可以直接对中文做子串匹配，不需要额外分词器。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Iterable, List

from .config import DB_PATH
from .norm import normalize

_LRC = re.compile(r"\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\]\s*(.*)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  artist TEXT DEFAULT '',
  source TEXT DEFAULT 'lrc',
  path TEXT UNIQUE
);
CREATE VIRTUAL TABLE IF NOT EXISTS line_fts USING fts5(
  text, song_id UNINDEXED, tokenize='trigram'
);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or DB_PATH))
    conn.executescript(SCHEMA)
    return conn


def parse_lrc(path: Path) -> List[str]:
    lines: List[str] = []
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return lines
    for row in raw.splitlines():
        m = _LRC.match(row.strip())
        if not m:
            continue
        text = m.group(4).strip()
        if not text:
            continue
        if text in lines:            # 同一句重复（副歌）只留一次，省索引
            continue
        lines.append(text)
    return lines


def _split_name(stem: str) -> tuple[str, str]:
    """`存在-Wang Feng-5016` → ("存在", "Wang Feng")。"""
    parts = stem.split("-")
    if len(parts) >= 3 and parts[-1].isdigit():
        return "-".join(parts[:-2]), parts[-2]
    if len(parts) == 2:
        return parts[0], parts[1]
    return stem, ""


def build(paths: Iterable[str | Path], db: str | Path | None = None) -> int:
    """把一批 .lrc 建进索引，返回新增歌曲数（已在库里按 path 去重）。"""
    conn = connect(db)
    added = 0
    try:
        for p in paths:
            p = Path(p)
            if not p.is_file():
                continue
            cur = conn.execute("SELECT 1 FROM songs WHERE path=?", (str(p),))
            if cur.fetchone():
                continue
            lines = parse_lrc(p)
            if not lines:
                continue
            title, artist = _split_name(p.stem)
            cur = conn.execute(
                "INSERT INTO songs(title, artist, source, path) VALUES(?,?,?,?)",
                (title, artist, "lrc", str(p)))
            sid = cur.lastrowid
            for ln in lines:
                conn.execute("INSERT INTO line_fts(text, song_id) VALUES(?,?)", (normalize(ln), sid))
            added += 1
        conn.commit()
    finally:
        conn.close()
    return added


def search(query: str, limit: int = 10, db: str | Path | None = None) -> List[dict]:
    """返回 [{title, artist, score, hit}]，score 越大越可信。"""
    q = normalize(query)
    if not q:
        return []
    conn = connect(db)
    try:
        rows: list[tuple[int, float, str]] = []
        if len(q) >= 3:
            try:
                cur = conn.execute(
                    "SELECT song_id, bm25(line_fts) AS r, text FROM line_fts "
                    "WHERE line_fts MATCH ? ORDER BY r LIMIT 200", (f'"{q}"',))
                rows = [(int(a), float(b), c) for a, b, c in cur.fetchall()]
            except sqlite3.OperationalError:
                rows = []
        if not rows:                       # 短 query / 匹配不到，退回子串扫描
            cur = conn.execute(
                "SELECT song_id, 0, text FROM line_fts WHERE text LIKE ? LIMIT 200", (f"%{q}%",))
            rows = [(int(a), float(b), c) for a, b, c in cur.fetchall()]

        agg: dict[int, dict] = {}
        for sid, rank, text in rows:
            # bm25 越小越相关，取负号变成“越大越好”，再叠加命中长度权重
            s = (-rank) + min(1.0, len(q) / max(1, len(text)))
            item = agg.setdefault(sid, {"score": 0.0, "hits": 0, "best": ""})
            if s > item["score"]:
                item["score"] = s
                item["best"] = text
            item["hits"] += 1

        out = []
        for sid, it in sorted(agg.items(), key=lambda kv: (-kv[1]["hits"], -kv[1]["score"]))[:limit]:
            song = conn.execute("SELECT title, artist FROM songs WHERE id=?", (sid,)).fetchone()
            if not song:
                continue
            out.append({
                "title": song[0],
                "artist": song[1] or "",
                "score": round(it["score"] + min(it["hits"], 8) * 0.1, 3),
                "hit": it["best"],
                "source": "local",
            })
        return out
    finally:
        conn.close()


def stats(db: str | Path | None = None) -> dict:
    conn = connect(db)
    try:
        songs = conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
        lines = conn.execute("SELECT COUNT(*) FROM line_fts").fetchone()[0]
        return {"songs": songs, "lines": lines, "db": str(db or DB_PATH)}
    finally:
        conn.close()
