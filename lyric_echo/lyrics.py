"""LRC 解析、序列化，以及在线歌词源检索。

取歌词正文统一走 syncedlyrics（多源：LRCLIB / 网易云 / Musixmatch / Megalobiz，自动回退）；
控制台“在线搜索”页仍用 search_lrclib / search_netease 拉候选列表，供用户自己挑。
"""
from __future__ import annotations

import base64
import difflib
import json
import re
from typing import Iterable, List, Optional, Tuple

import requests

try:
    import zhconv
except Exception:  # 可选依赖
    zhconv = None

try:
    import syncedlyrics
except Exception:  # 可选依赖：缺失时降级为只用直连接口
    syncedlyrics = None

UA = {
    "User-Agent": "LyricEcho/1.0 (Windows; lyrics overlay)",
    "Accept": "application/json, text/plain, */*",
}

TS_RE = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
ENHANCED_RE = re.compile(r"<\d{1,2}:\d{1,2}(?:[.:]\d{1,3})?>")
META_RE = re.compile(r"^\[(ti|ar|al|by|offset|re|ve|length|au|tool|kugou|qq)\s*:", re.I)
# 网易云等平台塞进正文的署名行
CREDIT_RE = re.compile(
    r"(作词|作詞|作曲|编曲|編曲|制作人|製作人|监制|監製|出品|发行|發行|混音|录音|錄音|母带|母帶|"
    r"吉他|贝斯|鼓|键盘|鍵盤|和声|和聲|弦乐|弦樂|编写|編寫|统筹|統籌|策划|策劃|"
    r"Lyricist|Composer|Arranger|Producer|Written by|Mixed by|Recorded by)\s*[:：]",
    re.I,
)


def _to_seconds(mm: str, ss: str) -> float:
    s = ss.replace(":", ".")
    return int(mm) * 60 + float(s)


def parse_lrc(text: str) -> List[Tuple[float, str]]:
    """解析 LRC（含多时间戳标签、增强型逐字标签、offset 偏移）。"""
    if not text:
        return []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    offset = 0.0
    for line in text.split("\n"):
        m = re.match(r"^\[offset\s*:\s*([+-]?\d+)\]", line.strip(), re.I)
        if m:
            offset = int(m.group(1)) / 1000.0

    rows: List[Tuple[float, str]] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or META_RE.match(line):
            continue
        stamps = TS_RE.findall(line)
        if not stamps:
            continue
        content = TS_RE.sub("", line).strip()
        content = ENHANCED_RE.sub("", content).strip()
        if not content:
            continue
        if CREDIT_RE.search(content) and len(content) < 40:
            continue
        if content in ("[Music]", "Music", "♪", "•••"):
            continue
        for mm, ss in stamps:
            rows.append((_to_seconds(mm, ss) + offset, content))

    rows.sort(key=lambda r: r[0])
    # 去重（同时间同文本）
    out: List[Tuple[float, str]] = []
    for t, s in rows:
        if out and abs(out[-1][0] - t) < 0.005 and out[-1][1] == s:
            continue
        out.append((t, s))
    return out


def build_lrc(lines: Iterable[Tuple[float, str]], title: str = "", artist: str = "") -> str:
    head = []
    if title:
        head.append(f"[ti:{title}]")
    if artist:
        head.append(f"[ar:{artist}]")
    head.append("[by:LyricEcho]")
    body = []
    for t, s in lines:
        t = max(0.0, float(t))
        m = int(t // 60)
        sec = t - m * 60
        body.append(f"[{m:02d}:{sec:05.2f}]{s}")
    return "\n".join(head + body) + ("\n" if body else "")


def to_simplified(text: str) -> str:
    if not text or zhconv is None:
        return text
    try:
        return zhconv.convert(text, "zh-cn")
    except Exception:
        return text


def _norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)|（.*?）|\[.*?\]|【.*?】", "", s)
    s = re.sub(r"[\s\-_·.,'’\"!?]+", "", s)
    return s.strip()


def _artist_list(s: str) -> List[str]:
    return [p.strip() for p in re.split(r"[,&/、，]|feat\.|ft\.", s or "", flags=re.I) if p.strip()]


# ---------------------------------------------------------------- LRCLIB
def _get(url: str, params: Optional[dict] = None, timeout: float = 12) -> requests.Response:
    return requests.get(url, params=params, headers=UA, timeout=timeout)


def search_lrclib(title: str, artist: str = "", duration: Optional[float] = None, limit: int = 12):
    params = {}
    if title:
        params["track_name"] = title
    if artist:
        params["artist_name"] = artist
    if not params:
        return []
    try:
        r = _get("https://lrclib.net/api/search", params)
        if r.status_code != 200:
            return []
        items = r.json()
    except Exception:
        return []
    out = []
    for it in items or []:
        if it.get("instrumental"):
            continue
        out.append(
            {
                "title": it.get("trackName") or "",
                "artist": it.get("artistName") or "",
                "album": it.get("albumName") or "",
                "duration": it.get("duration") or 0,
                "synced": bool(it.get("syncedLyrics")),
                "lrc": it.get("syncedLyrics") or it.get("plainLyrics") or "",
                "source": "lrclib",
                "line_count": len(parse_lrc(it.get("syncedLyrics") or "")),
            }
        )
        if len(out) >= limit:
            break
    return out


def _pick(cands, title: str, artist: str, duration: Optional[float], prefer_synced=True):
    if not cands:
        return None
    tnorm = _norm(title)
    artists = [_norm(a) for a in _artist_list(artist)]

    def score(c):
        s = 0.0
        if c["synced"] and prefer_synced:
            s += 60
        if _norm(c["title"]) == tnorm:
            s += 30
        elif tnorm and tnorm in _norm(c["title"]):
            s += 12
        ca = [_norm(a) for a in _artist_list(c["artist"])]
        if artists and any(a and a in ca for a in artists):
            s += 25
        if duration and c.get("duration"):
            diff = abs(float(c["duration"]) - float(duration))
            s += max(0.0, 15.0 - diff * 2.0)
        # 同一首歌常有“合并成一句”的粗糙版本，行数多的同步更细
        s += min(8.0, float(c.get("line_count") or 0) / 25.0)
        return s

    return max(cands, key=score)


# ---------------------------------------------------------------- 网易云
NCM_HEADERS = {
    **UA,
    "Referer": "https://music.163.com/",
}


def search_netease(title: str, artist: str = "", limit: int = 10):
    q = " ".join(x for x in (title, artist) if x)
    if not q:
        return []
    try:
        r = requests.post(
            "https://music.163.com/api/search/get",
            data={"s": q, "type": 1, "limit": limit, "offset": 0},
            headers=NCM_HEADERS,
            timeout=12,
        )
        data = r.json()
    except Exception:
        return []
    songs = ((data or {}).get("result") or {}).get("songs") or []
    out = []
    for s in songs:
        artists = [a.get("name", "") for a in (s.get("artists") or [])]
        out.append(
            {
                "id": s.get("id"),
                "title": s.get("name") or "",
                "artist": " / ".join(artists),
                "album": (s.get("album") or {}).get("name") or "",
                "duration": (s.get("duration") or 0) / 1000.0,
                "synced": True,
                "lrc": "",
                "source": "netease",
            }
        )
    return out


def fetch_netease_lyric(song_id) -> str:
    try:
        r = requests.post(
            "https://music.163.com/api/song/lyric",
            data={"id": song_id, "lv": 1, "kv": 1, "tv": -1},
            headers=NCM_HEADERS,
            timeout=12,
        )
        data = r.json() or {}
        return (data.get("lrc") or {}).get("lyric") or ""
    except Exception:
        return ""


def fetch_netease_translation(song_id) -> str:
    try:
        r = requests.post(
            "https://music.163.com/api/song/lyric",
            data={"id": song_id, "lv": -1, "kv": -1, "tv": -1},
            headers=NCM_HEADERS,
            timeout=12,
        )
        data = r.json() or {}
        return (data.get("tlyric") or {}).get("lyric") or ""
    except Exception:
        return ""


def clean_netease(lrc: str) -> str:
    """去掉网易云歌词里夹带在 0~5 秒的署名行。"""
    rows = parse_lrc(lrc)
    return build_lrc(rows)


PROVIDER_LABEL = {
    "Lrclib": "LRCLIB",
    "NetEase": "网易云",
    "Musixmatch": "Musixmatch",
    "Megalobiz": "Megalobiz",
}


def _synced_search(query: str, provider: str) -> str:
    """单源取一份同步歌词；失败返回空串。"""
    if syncedlyrics is None or not query:
        return ""
    try:
        return syncedlyrics.search(query, providers=[provider]) or ""
    except Exception:
        return ""


def fetch_lyrics(title: str, artist: str, duration: Optional[float] = None, prefer_netease=False):
    """按“多源回退”取同步歌词，返回 {lines, lrc, source, duration} 或 None。

    回退链：LRCLIB → 网易云 → 酷狗 → Megalobiz（prefer_netease 时网易云优先）。
    每个源先试“歌名+歌手”，没结果再试纯歌名，提高中文歌/英文名的命中率。
    """
    title = (title or "").strip()
    artist = (artist or "").strip()
    if not title:
        return None

    providers = ["NetEase", "Kugou", "Lrclib", "Megalobiz"] if prefer_netease \
        else ["Lrclib", "NetEase", "Kugou", "Megalobiz"]

    queries = [f"{title} {artist}".strip(), title]
    for query in queries:
        for prov in providers:
            if prov == "Kugou":
                raw = kugou_lrc(query, "", duration)
            else:
                raw = _synced_search(query, prov)
            if not raw:
                continue
            lines = parse_lrc(raw)
            if prov == "Kugou" and lines:
                lines = _strip_kugou_credits(lines, title, artist)
            if not lines:
                continue
            # parse_lrc 已过滤署名行/元信息，build_lrc 输出标准化 LRC
            return {
                "lines": lines,
                "lrc": build_lrc(lines),
                "source": "酷狗" if prov == "Kugou" else f"syncedlyrics · {PROVIDER_LABEL.get(prov, prov)}",
                "duration": duration,
            }
    return None


KUGOU_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://www.kugou.com/",
}


def _kugou_search(keyword: str, limit: int = 6) -> List[dict]:
    r = requests.get(
        "https://songsearch.kugou.com/song_search_v2",
        params={"format": "json", "keyword": keyword, "page": 1, "pagesize": limit,
                "platform": "WebFilter", "tag": "em", "filter": "2",
                "iscorrection": "1", "privilege_filter": "0", "clientver": "2000"},
        headers=KUGOU_HEADERS, timeout=6,
    )
    lists = (((r.json() or {}).get("data") or {}).get("lists") or [])
    out = []
    for it in lists:
        h = it.get("FileHash") or it.get("HQFileHash") or ""
        if not h:
            continue
        out.append({
            "hash": h,
            "duration": float(it.get("Duration") or it.get("HQDuration") or 0),
            "song": re.sub(r"<[^>]+>", "", it.get("SongName") or ""),
            "singer": re.sub(r"<[^>]+>", "", it.get("SingerName") or ""),
        })
    return out


def _kugou_lrc_of(hash_: str, duration: float) -> str:
    r = requests.get(
        "https://krcs.kugou.com/search",
        params={"ver": 1, "man": "yes", "client": "mobi", "keyword": "",
                "duration": int(duration or 0), "hash": hash_},
        headers=KUGOU_HEADERS, timeout=6,
    )
    for c in ((r.json() or {}).get("candidates") or [])[:3]:
        try:
            d = requests.get(
                "https://lyrics.kugou.com/download",
                params={"ver": 1, "client": "pc", "id": c["id"],
                        "accesskey": c["accesskey"], "fmt": "lrc", "charset": "utf8"},
                headers=KUGOU_HEADERS, timeout=6,
            )
            content = (d.json() or {}).get("content") or ""
            if content:
                return base64.b64decode(content).decode("utf-8", "replace")
        except Exception:
            continue
    return ""


def _norm_kw(s: str) -> str:
    return re.sub(r"[\s\-_~·・.,，。:：;；!！?？'\"“”‘’/\\()（）\[\]【】《》<>]", "", (s or "").lower())


def _title_ok(cand: str, title: str) -> bool:
    """候选歌名和要识别的是不是同一首（酷狗会给出别名的其他歌，必须挡掉）。"""
    a, b = _norm_kw(cand), _norm_kw(title)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.62


_KUGOU_CREDIT = re.compile(
    r"(和音|合音|改编|作词|作詞|作曲|演唱|原唱|制作|製作|编曲|編曲|录音|錄音|混音|母带|母帶|吉他|贝斯|貝斯|"
    r"鼓|键盘|鍵盤|弦乐|弦樂|统筹|統籌|出品|发行|發行|监制|監製|策划|策劃|总监|總監|OP[:：]|SP[:：]|OC[:：]|"
    r"Lyrics|Composed|Arranged|Producer|Produced|Mixed|Master|Program|Guitar|Bass|Drum|Keyboard|"
    r"Strings|Chorus|Backing|Recording|A&R)", re.I)


def _strip_kugou_credits(lines: List[Tuple[float, str]], title: str, artist: str) -> List[Tuple[float, str]]:
    """酷狗 LRC 开头常带“歌手 - 歌名”“和音：xxx”这类署名行，前 25 秒内清掉。"""
    out = []
    for t, s in lines:
        if t <= 25:
            dash_head = bool(re.match(r"^.{1,30}\s-\s.{1,30}$", s)) and (
                _norm_kw(title) in _norm_kw(s) or (artist and _norm_kw(artist) in _norm_kw(s)))
            if dash_head:
                continue
            if _KUGOU_CREDIT.search(s) and (":" in s or "：" in s or len(s) <= 14):
                continue
        out.append((t, s))
    return out


def kugou_lrc(title: str, artist: str = "", duration: Optional[float] = None) -> str:
    """酷狗公开接口取 LRC：中文歌 / 翻唱 / Live 版本覆盖比 LRCLIB 好，不需要 key。"""
    if not title:
        return ""
    seen = set()
    for kw in [f"{title} {artist}".strip(), title]:
        try:
            songs = _kugou_search(kw)
        except Exception:
            songs = []
        # 同名优先，其次看时长是否接近
        songs = [s for s in songs if _title_ok(s.get("song"), title)]
        songs.sort(key=lambda s: abs((s.get("duration") or 0) - (duration or 0)) if duration else 0)
        for s in songs:
            h = s.get("hash")
            if not h or h in seen:
                continue
            seen.add(h)
            dur = float(s.get("duration") or 0)
            # 时长差超过 40 秒基本不是同一个版本，避免配到别的歌
            if duration and dur and abs(dur - float(duration)) > 40:
                continue
            try:
                lrc = _kugou_lrc_of(h, dur or (duration or 0))
            except Exception:
                lrc = ""
            if lrc and "[" in lrc:
                return lrc
    return ""


def meta_from_lrc(text: str) -> dict:
    meta = {}
    for line in (text or "").splitlines()[:12]:
        m = re.match(r"^\[(ti|ar|al|by)\s*:\s*(.*?)\]", line.strip(), re.I)
        if m:
            meta[m.group(1).lower()] = m.group(2).strip()
    return meta
