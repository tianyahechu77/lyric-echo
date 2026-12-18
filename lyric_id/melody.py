"""旋律路：F0 音高轮廓 + 子序列 DTW 匹配。

干什么用：主播翻唱跑调/变速/改词，歌词路（ASR 文本）会失效，但旋律还在。
本模块把"唱的旋律"和"原曲的旋律"按音高轮廓对齐比较，与歌词路互补。

做法（全部纯 numpy，不依赖 librosa/scipy）：
  1. 分帧 FFT 自相关提 F0（60~1000Hz），无声帧置 0；
  2. 转半音并减去中位数 → 移调不变；
  3. 子序列 DTW（query 是歌里的一小段，起点未知，首行自由进入），
     逐行用"累积最小值"技巧向量化，10 秒 query × 4 分钟歌曲毫秒级；
  4. 距离除以 query 帧数 → 可比的平均距离，越小越像。

歌库侧：`build()` 从原曲音频提轮廓存进 SQLite（同一张库的不同表），
查询侧 `match()` 返回 top-k。
"""
from __future__ import annotations

import sqlite3
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import List, Optional

import numpy as np

from .asr import load_wav
from .config import DB_PATH, SAMPLE_RATE

FRAME_MS = 40
HOP_MS = 20
FMIN, FMAX = 60.0, 1000.0
AC_THRESH = 0.30          # 自相关置信度门限

SCHEMA = """
CREATE TABLE IF NOT EXISTS melody(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  artist TEXT DEFAULT '',
  path TEXT UNIQUE,
  contour BLOB NOT NULL
);
"""


def _connect(db: str | Path | None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db or DB_PATH))
    conn.executescript(SCHEMA)
    return conn


def extract_f0(samples: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """返回每帧 F0（Hz），无声/清辅音帧为 0。"""
    n_frame = int(sr * FRAME_MS / 1000)
    hop = int(sr * HOP_MS / 1000)
    if len(samples) < n_frame:
        return np.zeros(0, dtype=np.float32)
    n = 1 + (len(samples) - n_frame) // hop
    lag_min = max(2, int(sr / FMAX))
    lag_max = min(n_frame - 2, int(sr / FMIN))
    idx = np.arange(n)[:, None] * hop + np.arange(n_frame)[None, :]
    frames = samples[idx] * np.hanning(n_frame)[None, :]
    # FFT 自相关
    nfft = 1
    while nfft < 2 * n_frame:
        nfft *= 2
    spec = np.fft.rfft(frames, nfft, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), axis=1)[:, :lag_max + 1]
    ac0 = ac[:, 0].copy()
    ac0[ac0 <= 1e-9] = 1e-9
    ac = ac / ac0[:, None]
    seg = ac[:, lag_min:lag_max + 1]
    best = seg.argmax(axis=1) + lag_min
    conf = seg.max(axis=1)
    f0 = np.where(conf > AC_THRESH, sr / np.maximum(best, 1), 0.0)
    return f0.astype(np.float32)


def to_contour(f0: np.ndarray) -> np.ndarray:
    """F0 → 移调不变的半音轮廓（float32；无声帧 = NaN，因为 0 也是合法音高）。"""
    out = np.full(f0.shape, np.nan, dtype=np.float32)
    voiced = f0 > 0
    if voiced.sum() == 0:
        return out
    st = 12.0 * np.log2(f0[voiced] / 440.0) + 69.0
    # 移调归一：减去“整数化”的中位数。必须是整数——量化取整只对整数平移
    # 保持不变（round(x-k)=round(x)-k），片段与整曲的音程才能完全一致。
    st = st - round(float(np.median(st)))
    out[voiced] = st.astype(np.float32)
    return out


def contour_of(samples: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    return to_contour(extract_f0(samples, sr))


def _intervals(c: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """轮廓 → 音符级音程序列 + 有效掩码。

    两步：半音量化 + 游程压缩（同音持续若干帧算一个音符），再取相邻音符差。
    用音程而不是绝对音高匹配：query 是长曲里截的片段时，音区中位数和整曲不同，
    绝对值对不上；音程序列对“整体平移”天然免疫（翻唱升调/降调都不怕）。
    帧级音程太稀疏（一个音符内部全是 0），必须先压成音符再比。
    """
    notes: list[float] = []
    cur: float | None = None
    length = 0
    for x in np.asarray(c, np.float64):
        if not np.isfinite(x):
            if cur is not None and length >= 2:
                notes.append(cur)
            cur, length = None, 0
            continue
        r = round(float(x))
        if r == cur:
            length += 1
        else:
            if cur is not None and length >= 2:
                notes.append(cur)
            cur, length = r, 1
    if cur is not None and length >= 2:
        notes.append(cur)
    if len(notes) < 3:
        return np.zeros(0), np.zeros(0, dtype=bool)
    d = np.diff(np.asarray(notes, np.float64))
    ok = np.abs(d) <= 12.0
    return d, ok


def dtw_subseq(query: np.ndarray, ref: np.ndarray, band: int = 0) -> float:
    """子序列 DTW（音程序列表示）：query 可以对齐到 ref 的任意位置。
    返回 query 长度归一化的最小距离（越小越像）。query 空返回 inf。
    """
    q, q_ok = _intervals(np.asarray(query, np.float64))
    r, r_ok = _intervals(np.asarray(ref, np.float64))
    qv = q[q_ok]
    if qv.size < 3 or r_ok.sum() < 3:
        return float("inf")
    m, n = qv.size, r.size
    prev = np.zeros(n)                             # 首行自由进入
    for i in range(m):
        c = np.minimum(np.abs(r - qv[i]), 6.0)     # 6 半音封顶，压 F0 毛刺
        c[~r_ok] = 1e6                             # ref 无效帧不可对齐
        # row[j] = c[j] + min(prev[j], prev[j-1], row[j-1])
        #        = c[j] + min(m_j, row[j-1])，m_j = min(prev[j], prev[j-1])
        m_j = np.minimum(prev, np.concatenate(([1e9], prev[:-1])))
        if band > 0 and n > 2 * band:              # 窗口约束（防长 ref 走偏）
            lo = max(0, int(i * n / m) - band)
            hi = min(n, int(i * n / m) + band + 1)
            row = _row(m_j[lo:hi], c[lo:hi])
            new = np.full(n, 1e9)
            new[lo:hi] = row
            prev = new
        else:
            prev = _row(m_j, c)
    return float(prev.min() / m)


def _row(m_j: np.ndarray, c: np.ndarray) -> np.ndarray:
    """row[j] = c[j] + min(m_j[j], row[j-1])，用累积最小值展开。"""
    # row[j] = min_{k<=j} (m_j[k] + sum_{l=k..j} c[l])
    #        = S[j] + min_{k<=j} (m_j[k] - S[k-1])，S 为 c 的前缀和
    s = np.cumsum(c)
    u = m_j - np.concatenate(([0.0], s[:-1]))
    return s + np.minimum.accumulate(u)


def _split_name(stem: str) -> tuple[str, str]:
    parts = stem.split("-")
    if len(parts) >= 3 and parts[-1].isdigit():
        return "-".join(parts[:-2]), parts[-2]
    if len(parts) == 2:
        return parts[0], parts[1]
    return stem, ""


def _load_any(path: Path) -> Optional[np.ndarray]:
    """wav 直读；mp3/flac 等借 ffmpeg 转 16k 单声道。"""
    try:
        return load_wav(path)
    except Exception:
        pass
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "x.wav"
        r = subprocess.run([ffmpeg, "-v", "error", "-i", str(path),
                            "-ac", "1", "-ar", str(SAMPLE_RATE), "-y", str(out)],
                           capture_output=True, timeout=120)
        if r.returncode != 0 or not out.is_file():
            return None
        try:
            return load_wav(out)
        except Exception:
            return None


def _find_ffmpeg() -> Optional[str]:
    """找 ffmpeg：PATH 里优先，其次环境变量 FFMPEG_PATH（装 mp3/flac 旋律库时才需要）。"""
    import os
    import shutil

    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    env = os.environ.get("FFMPEG_PATH")
    return env if env and Path(env).is_file() else None


def build(paths: List[str | Path], db: str | Path | None = None) -> int:
    """给一批原曲音频（wav/mp3/flac）建旋律库，返回新增条数。"""
    conn = _connect(db)
    added = 0
    try:
        for p in paths:
            p = Path(p)
            if not p.is_file():
                continue
            if conn.execute("SELECT 1 FROM melody WHERE path=?", (str(p),)).fetchone():
                continue
            samples = _load_any(p)
            if samples is None or len(samples) < SAMPLE_RATE:
                continue
            cont = contour_of(samples)
            if np.isfinite(cont).sum() < 30:
                continue
            title, artist = _split_name(p.stem)
            conn.execute("INSERT INTO melody(title, artist, path, contour) VALUES(?,?,?,?)",
                         (title, artist, str(p), cont.astype(np.float32).tobytes()))
            added += 1
        conn.commit()
    finally:
        conn.close()
    return added


def match(samples: np.ndarray, top_k: int = 5,
          db: str | Path | None = None) -> List[dict]:
    """拿一段现场旋律去库里找歌。返回 [{title, artist, score}]，score 越大越像。"""
    q = contour_of(samples)
    if np.isfinite(q).sum() < 20:
        return []
    conn = _connect(db)
    try:
        rows = conn.execute("SELECT title, artist, contour FROM melody").fetchall()
    finally:
        conn.close()
    scored = []
    for title, artist, blob in rows:
        ref = np.frombuffer(blob, dtype=np.float32)
        d = dtw_subseq(q, ref, band=200)
        if np.isfinite(d):
            scored.append({"title": title, "artist": artist or "",
                           "score": round(float(1.0 / (1.0 + d)), 4),
                           "dist": round(float(d), 4), "source": "melody"})
    scored.sort(key=lambda x: -x["score"])
    return scored[:top_k]


def stats(db: str | Path | None = None) -> dict:
    conn = _connect(db)
    try:
        n = conn.execute("SELECT COUNT(*) FROM melody").fetchone()[0]
        return {"songs": n, "db": str(db or DB_PATH)}
    finally:
        conn.close()
