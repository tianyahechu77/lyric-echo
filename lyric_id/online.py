"""在线“按歌词搜歌”：网易云 /search 的 type=1006（歌词搜索）+ 取歌词。

说明：这是非官方接口，可能限流或改版；任何异常都吞掉并返回空，
调用方会自动降级到本地索引。
"""
from __future__ import annotations

import re
from typing import List

import requests

from .norm import normalize

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_HEADERS = {"User-Agent": _UA, "Referer": "https://music.163.com/",
            "Cookie": "appver=2.0.2; os=pc;"}
_SEARCH = "https://music.163.com/api/search/get"
_LYRIC = "https://music.163.com/api/song/lyric"
_LRC = re.compile(r"\[[^\]]*\]")


def netease_lyric_search(query: str, limit: int = 10, timeout: float = 5.0) -> List[dict]:
    q = normalize(query)
    if len(q) < 4:                      # 太短的关键词搜出来全是噪音
        return []
    try:
        r = requests.get(_SEARCH, params={"s": q, "type": 1006, "limit": limit, "offset": 0},
                         headers=_HEADERS, timeout=timeout)
        if r.status_code != 200:
            return []
        data = r.json()
    except Exception:
        return []
    songs = (data.get("result") or {}).get("songs") or []
    out = []
    for s in songs[:limit]:
        artists = s.get("artists") or []
        out.append({
            "title": s.get("name") or "",
            "artist": " / ".join(a.get("name", "") for a in artists),
            "album": (s.get("album") or {}).get("name", ""),
            "song_id": s.get("id"),
            "score": 0.5,
            "hit": "",
            "source": "netease",
        })
    return out


def fetch_lyric(song_id: int | str, timeout: float = 5.0) -> List[str]:
    """取某首歌的歌词行（去掉时间轴）。失败返回空列表。"""
    rows = fetch_lrc_ts(song_id, timeout=timeout)
    lines: List[str] = []
    for _, t in rows:
        if t and t not in lines:
            lines.append(t)
    return lines


_LRC_TS = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")


def fetch_lrc_ts(song_id: int | str, timeout: float = 5.0) -> List[tuple]:
    """取带时间轴的 LRC：[(秒, 文本)]，按时间升序。失败返回空列表。

    同一行可能带多个时间标签（副歌重复段），逐个展开。
    """
    if not song_id:
        return []
    try:
        r = requests.get(_LYRIC, params={"id": song_id, "lv": 1, "kv": 1, "tv": -1},
                         headers=_HEADERS, timeout=timeout)
        if r.status_code != 200:
            return []
        data = r.json()
    except Exception:
        return []
    raw = (data.get("lrc") or {}).get("lyric") or ""
    out: List[tuple] = []
    for row in raw.splitlines():
        tags = _LRC_TS.findall(row)
        if not tags:
            continue
        text = _LRC_TS.sub("", row).strip()
        if not text:
            continue
        for m, s, frac in tags:
            t = int(m) * 60 + int(s) + (float("0." + frac) if frac else 0.0)
            out.append((t, text))
    out.sort(key=lambda x: x[0])
    return out
