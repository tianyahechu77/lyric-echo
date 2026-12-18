"""本地歌词库：SQLite 索引 + 每首歌一份 .lrc 文件。"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import List, Optional

from .config import data_dir, lyrics_dir
from . import lyrics as lyr


def _base_key(title: str, artist: str) -> str:
    t = (title or "").strip().lower()
    a = (artist or "").strip().lower()
    a = re.split(r"[,&/、，]|feat\.|ft\.", a)[0].strip()
    return f"{t}|{a}"


def version_key(base: str, duration: float) -> str:
    """同一首歌的不同版本（原版/Live/DJ/翻唱）按总时长分桶，互不覆盖。"""
    if duration and duration >= 60:
        return f"{base}#{int(round(float(duration) / 10.0)) * 10}"
    return base


def detect_lang(text: str) -> str:
    """粗略判语种：中文/韩文/日文/英文。用来防止“中文歌唱到一半跳成韩文歌词”。"""
    t = text or ""
    hangul = sum(1 for ch in t if "\uac00" <= ch <= "\ud7a3")
    kana = sum(1 for ch in t if "\u3040" <= ch <= "\u30ff")
    cjk = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
    latin = sum(1 for ch in t.lower() if "a" <= ch <= "z")
    if kana > max(2, cjk * 0.2):
        return "ja"
    if hangul > max(2, cjk * 0.2):
        return "ko"
    if cjk >= max(2, latin * 0.3):
        return "zh"
    if latin >= 3:
        return "en"
    return ""


def song_key(title: str, artist: str, duration: Optional[float] = None) -> str:
    return version_key(_base_key(title, artist), duration or 0)


def _safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s or "").strip(" ._")
    return s[:70] or "untitled"


class Library:
    def __init__(self) -> None:
        self.dir = data_dir()
        self.lyrics_dir = lyrics_dir()
        self.path = self.dir / "library.db"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS songs (
                    key        TEXT PRIMARY KEY,
                    title      TEXT NOT NULL,
                    artist     TEXT,
                    album      TEXT,
                    duration   REAL DEFAULT 0,
                    lrc        TEXT,
                    lrc_file   TEXT,
                    offset_ms  INTEGER DEFAULT 0,
                    source     TEXT,
                    updated    REAL,
                    plays      INTEGER DEFAULT 0
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_title ON songs(title)")
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(songs)").fetchall()}
            if "rate" not in cols:   # 翻唱/主播版速度与原创不同，按歌记住一个速度倍率
                self._conn.execute("ALTER TABLE songs ADD COLUMN rate REAL DEFAULT 1.0")
            if "base_key" not in cols:      # 同名的不同版本归到同一个 base_key 下
                self._conn.execute("ALTER TABLE songs ADD COLUMN base_key TEXT")
            if "auto_rate" not in cols:     # 自动测速写回的倍率（与手动分开记，便于回退）
                self._conn.execute("ALTER TABLE songs ADD COLUMN auto_rate REAL DEFAULT 1.0")
            if "hits" not in cols:          # 被识别中的次数
                self._conn.execute("ALTER TABLE songs ADD COLUMN hits INTEGER DEFAULT 0")
            if "asr_text" not in cols:      # 最近几次 ASR 听到的歌词，用于二次定位/建库
                self._conn.execute("ALTER TABLE songs ADD COLUMN asr_text TEXT")
            if "lang" not in cols:          # 歌词语种（zh/ko/ja/en），防中文歌被换韩文版
                self._conn.execute("ALTER TABLE songs ADD COLUMN lang TEXT")
            self._conn.execute("UPDATE songs SET base_key=key WHERE base_key IS NULL OR base_key=''")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_base ON songs(base_key)")
            # 老库补语种，否则“中文歌唱一半跳韩文”的旧记录仍会被挑中
            rows = self._conn.execute(
                "SELECT key,lrc,lrc_file FROM songs WHERE lang IS NULL OR lang=''").fetchall()
            for _k, _lrc, _f in rows:
                _text = _lrc or ""
                if not _text and _f:
                    try:
                        _text = (self.lyrics_dir / _f).read_text("utf-8")
                    except Exception:
                        _text = ""
                _lang = detect_lang(_text)
                if _lang:
                    self._conn.execute("UPDATE songs SET lang=? WHERE key=?", (_lang, _k))
            self._conn.commit()

    # ---------------------------------------------------------- 读
    def get(self, key: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM songs WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def find(self, title: str, artist: str = "") -> Optional[dict]:
        return self.resolve(title, artist)

    def versions(self, title: str, artist: str = "") -> List[dict]:
        """同一首歌的所有版本（原版/Live/DJ/翻唱），按最近使用排序。"""
        base = _base_key(title, artist)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM songs WHERE base_key=? ORDER BY updated DESC", (base,)
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve(self, title: str, artist: str = "", duration: Optional[float] = None,
                lang: Optional[str] = None) -> Optional[dict]:
        """按“歌名+歌手+时长+语种”挑最匹配的那一版，避免 Live/韩文版顶掉正在唱的中文版。"""
        base = _base_key(title, artist)
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(
                "SELECT * FROM songs WHERE base_key=? ORDER BY updated DESC", (base,)
            ).fetchall()]
        if not rows:
            return self.get(base)
        pool = rows
        if lang:
            same_lang = [r for r in rows if (r.get("lang") or "") == lang]
            if same_lang:
                pool = same_lang
            else:
                other_lang = [r for r in rows if (r.get("lang") or "") and r.get("lang") != lang]
                if other_lang and len(other_lang) == len(rows):
                    pool = []          # 全是别的语种：宁可不命中，也不拿错语种的歌词去跟唱
        if not pool:
            return None
        if duration and duration >= 60:
            known = [r for r in pool if (r.get("duration") or 0) > 0]
            if known:
                best = min(known, key=lambda r: abs(float(r["duration"]) - float(duration)))
                if abs(float(best["duration"]) - float(duration)) <= 20:
                    return best
        for r in pool:
            if r.get("lrc"):
                return r
        return pool[0]


    def bump(self, key: str) -> None:
        """识别成功一次就记一笔（自动入库/热度统计用）。"""
        with self._lock:
            self._conn.execute(
                "UPDATE songs SET hits=COALESCE(hits,0)+1, plays=COALESCE(plays,0)+1, updated=? WHERE key=?",
                (time.time(), key),
            )
            self._conn.commit()

    def set_asr(self, key: str, text: str, keep: int = 4) -> None:
        """记下最近听到的歌词文本（换版本/重排版时可复用定位）。"""
        text = (text or "").strip()
        if not text:
            return
        song = self.get(key) or {}
        old = (song.get("asr_text") or "").split(" ｜ ")
        old = [x for x in old if x and x != text]
        old.append(text)
        merged = " ｜ ".join(old[-keep:])
        with self._lock:
            self._conn.execute("UPDATE songs SET asr_text=? WHERE key=?", (merged, key))
            self._conn.commit()

    def ensure(self, title: str, artist: str, duration: float = 0, source: str = "自动入库") -> dict:
        """没歌词也先把这首歌记进库（时长分桶），下次直接认作熟歌。"""
        rec = self.resolve(title, artist, duration)
        if rec and (not duration or abs((rec.get("duration") or 0) - duration) <= 20):
            self.bump(rec["key"])
            return rec
        rec = self.save(title, artist, "", duration, "", source, touch=True)
        return rec


    def all(self) -> List[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM songs ORDER BY updated DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def search(self, q: str) -> List[dict]:
        q = (q or "").strip()
        if not q:
            return self.all()
        like = f"%{q}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM songs WHERE title LIKE ? OR artist LIKE ? OR album LIKE ? "
                "ORDER BY updated DESC",
                (like, like, like),
            ).fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0])

    # ---------------------------------------------------------- 写
    def save(
        self,
        title: str,
        artist: str,
        album: str = "",
        duration: float = 0,
        lrc_text: str = "",
        source: str = "",
        offset_ms: Optional[int] = None,
        touch: bool = True,
    ) -> dict:
        base = _base_key(title, artist)
        key = version_key(base, duration or 0)
        old = self.get(key) or {}
        if not old and not duration:
            old = self.resolve(title, artist) or {}
            key = old.get("key") or key        # 时长未知时退回这首歌最近的一条记录
        if offset_ms is None:
            offset_ms = old.get("offset_ms", 0) or 0
        fname = old.get("lrc_file") or f"{_safe_name(title)}-{_safe_name(artist)}-{abs(hash(key)) % 10000:04d}.lrc"
        fpath = self.lyrics_dir / fname
        try:
            if lrc_text:
                fpath.write_text(lrc_text, "utf-8")
        except Exception:
            pass
        now = time.time()
        lang = detect_lang(lrc_text) or old.get("lang") or ""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO songs(key,base_key,title,artist,album,duration,lrc,lrc_file,offset_ms,source,updated,plays,hits,lang)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)
                ON CONFLICT(key) DO UPDATE SET
                    base_key=excluded.base_key,
                    title=excluded.title, artist=excluded.artist, album=excluded.album,
                    duration=COALESCE(NULLIF(excluded.duration,0), songs.duration),
                    lrc=COALESCE(NULLIF(excluded.lrc,''), songs.lrc),
                    lrc_file=excluded.lrc_file, offset_ms=excluded.offset_ms,
                    lang=COALESCE(NULLIF(excluded.lang,''), songs.lang),
                    source=COALESCE(NULLIF(excluded.source,''), songs.source), updated=excluded.updated
                """,
                (key, base, title, artist, album, duration or 0, lrc_text or old.get("lrc") or "",
                 fname, offset_ms, source, now, old.get("plays", 0) + (1 if touch else 0), lang),
            )
            self._conn.commit()
        return self.get(key) or {}


    def update_lrc(self, key: str, lrc_text: str, source: Optional[str] = None) -> dict:
        song = self.get(key)
        if not song:
            raise KeyError(key)
        with self._lock:
            if source:
                self._conn.execute(
                    "UPDATE songs SET lrc=?, source=?, updated=? WHERE key=?",
                    (lrc_text, source, time.time(), key),
                )
            else:
                self._conn.execute(
                    "UPDATE songs SET lrc=?, updated=? WHERE key=?",
                    (lrc_text, time.time(), key),
                )
            self._conn.commit()
        try:
            if song.get("lrc_file"):
                (self.lyrics_dir / song["lrc_file"]).write_text(lrc_text, "utf-8")
        except Exception:
            pass
        return self.get(key) or {}

    def set_offset(self, key: str, offset_ms: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE songs SET offset_ms=?, updated=? WHERE key=?",
                (int(offset_ms), time.time(), key),
            )
            self._conn.commit()

    def set_rate(self, key: str, rate: float) -> None:
        """记住这首歌的播放速度倍率（翻唱、变速版用）。"""
        with self._lock:
            self._conn.execute(
                "UPDATE songs SET rate=?, updated=? WHERE key=?",
                (float(rate), time.time(), key),
            )
            self._conn.commit()

    def set_auto_rate(self, key: str, rate: float) -> None:
        """自动测速的倍率单独记一份，方便和手动调的值区分。"""
        with self._lock:
            self._conn.execute(
                "UPDATE songs SET auto_rate=?, updated=? WHERE key=?",
                (float(rate), time.time(), key),
            )
            self._conn.commit()

    def delete(self, key: str) -> None:
        song = self.get(key)
        with self._lock:
            self._conn.execute("DELETE FROM songs WHERE key=?", (key,))
            self._conn.commit()
        try:
            if song and song.get("lrc_file"):
                (self.lyrics_dir / song["lrc_file"]).unlink(missing_ok=True)
        except Exception:
            pass

    def lyrics_of(self, song: dict) -> List[tuple]:
        text = song.get("lrc") or ""
        if not text and song.get("lrc_file"):
            try:
                text = (self.lyrics_dir / song["lrc_file"]).read_text("utf-8")
            except Exception:
                text = ""
        return lyr.parse_lrc(text)

    def import_lrc(self, path: str) -> dict:
        p = Path(path)
        text = p.read_text("utf-8", errors="replace")
        meta = lyr.meta_from_lrc(text)
        title = meta.get("ti") or p.stem
        artist = meta.get("ar") or ""
        lines = lyr.parse_lrc(text)
        return self.save(title, artist, "", 0, lyr.build_lrc(lines, title, artist), f"导入 · {p.name}")

    def export_all(self, out_dir: str) -> int:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        n = 0
        for s in self.all():
            name = f"{_safe_name(s['title'])}-{_safe_name(s['artist'])}.lrc"
            (out / name).write_text(s.get("lrc") or "", "utf-8")
            n += 1
        return n
