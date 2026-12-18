"""融合决策：歌词路 + 旋律路 + 指纹路 三路投票。

为什么三路：三条路的失效场景互不重叠——
  歌词路（ASR 文本）：不怕跑调变速，但怕改词/哼唱/ASR 错字；
  旋律路（F0+DTW）：不怕改词跑调，但怕纯说唱、库里没这首歌；
  指纹路（Shazam）：最准最快，但只认原版录音，主播翻唱基本不中。
三路都中 → 铁定；两路互补 → 高置信；只有一路 → 低置信标注来源。

置信度用 top1 与 top2 的分差：分差大说明结果稳定，分差小说明在两首歌之间摇摆。
"""
from __future__ import annotations

import asyncio
from typing import List, Optional

from . import index, melody
from .norm import normalize
from .online import fetch_lyric, netease_lyric_search

WIN = 12
STRIDE = 6

# 三路权重（总和 1）。指纹最准但覆盖窄，给 0.35；歌词是主力 0.45；旋律兜底 0.20
W_LYRIC, W_MELODY, W_FP = 0.45, 0.20, 0.35


def windows(q: str, win: int = WIN, stride: int = STRIDE) -> List[str]:
    if len(q) <= win:
        return [q]
    out = [q[i:i + win] for i in range(0, len(q) - win + 1, stride)]
    tail = q[-win:]
    if out[-1] != tail:
        out.append(tail)
    return out


def _best_line_score(q: str, lines: List[str]) -> float:
    from .norm import similar

    return max((similar(q, ln) for ln in lines), default=0.0)


def _lyric_candidates(text: str, top_k: int, use_online: bool,
                      db) -> List[dict]:
    """歌词路：本地 FTS + 网易云歌词搜索，窗口投票。"""
    q = normalize(text)
    if len(q) < 6:
        return []
    wins = windows(q)
    agg: dict[tuple, dict] = {}

    def add(title: str, artist: str, score: float, hit: str, source: str,
            sid=None) -> None:
        from .norm import similar as _s

        key = (normalize(title), normalize(artist))
        rec = agg.get(key)
        if rec is None:
            agg[key] = {"title": title, "artist": artist, "score": score,
                        "hit": hit, "source": source, "hits": 1, "song_id": sid}
        else:
            rec["score"] = max(rec["score"], score)
            rec["hits"] += 1
            if hit:
                rec["hit"] = hit
            if sid and not rec.get("song_id"):
                rec["song_id"] = sid

    for w in wins:
        for c in index.search(w, limit=top_k, db=db):
            s = max(c.get("score", 0) / 2.0, _best_line_score(w, [c.get("hit", "")]))
            add(c["title"], c.get("artist", ""), round(s, 3), c.get("hit", ""), "local")

    if use_online:
        probes = ([q] + wins[:3]) if len(wins) > 1 else [q]
        found: dict = {}
        for probe in probes:
            for c in netease_lyric_search(probe, limit=6):
                sid = c.get("song_id")
                if sid and sid not in found:
                    found[sid] = c
            if len(found) >= 8:
                break
        for sid, c in list(found.items())[:8]:
            lines = fetch_lyric(sid)
            if not lines:
                continue
            score = max(_best_line_score(w, lines) for w in wins)
            add(c.get("title", ""), c.get("artist", ""), round(score, 3),
                lines[0] if lines else "", "netease", sid=sid)

    out = sorted(agg.values(), key=lambda c: (-c["score"], -c["hits"]))[:top_k]
    for c in out:
        c["score"] = round(min(1.0, c["score"] + 0.02 * (c["hits"] - 1)), 3)
        c.pop("hits", None)
    return out


def _fingerprint(samples) -> Optional[dict]:
    """指纹路：Shazam 在线识别（shazamio，免费无 Key）。只认原版录音。
    注意：必须传 WAV 字节流而不是文件路径——路径分支会走不同的解码流程，
    16k 单声道实测匹配率掉到 0（传 bytes 实测可用）。
    """
    if samples is None:
        return None
    import io
    import wave as _wave

    import numpy as _np

    from .config import SAMPLE_RATE

    try:
        from shazamio import Shazam
    except Exception:
        return None

    async def _run():
        x = _np.clip(_np.asarray(samples, dtype=_np.float32), -1.0, 1.0)
        buf = io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((x * 32767.0).astype("<i2").tobytes())
        async with Shazam() as sh:
            r = await asyncio.wait_for(sh.recognize(buf.getvalue()), timeout=10)
        tr = (r or {}).get("track") or {}
        matches = (r or {}).get("matches") or []
        if not tr.get("title") or not matches:
            return None
        # timeskew 明显 → 变速/翻录版本，误匹配率高，丢弃
        if abs(float((matches[0] or {}).get("timeskew") or 0)) > 0.02:
            return None
        return {"title": tr.get("title", ""), "artist": tr.get("subtitle", ""),
                "score": 1.0, "source": "shazam"}

    try:
        return asyncio.run(_run())
    except Exception:
        return None


def identify(text: str, top_k: int = 5, use_online: bool = True,
             samples=None, use_melody: bool = True, use_fp: bool = True,
             db=None) -> List[dict]:
    """三路融合识别。samples 给了才会跑旋律路/指纹路。"""
    q = normalize(text)
    if len(q) < 6 and samples is None:
        return []

    merged: dict[tuple, dict] = {}

    def merge(c: dict, route_score: float, weight: float) -> None:
        from .norm import base_title

        # 同歌不同版本归并到同一候选（“爱错(Live)”和“爱错（原版翻唱）”是一首歌）
        key = (base_title(c.get("title", "")), normalize(c.get("artist", "")))
        rec = merged.get(key)
        if rec is None:
            merged[key] = {"title": c.get("title", ""), "artist": c.get("artist", ""),
                           "score": 0.0, "routes": [], "hit": c.get("hit", ""),
                           "song_id": c.get("song_id")}
            rec = merged[key]
        rec["score"] += route_score * weight
        rec["routes"].append(c.get("source", ""))
        if not rec["hit"] and c.get("hit"):
            rec["hit"] = c["hit"]
        if not rec.get("song_id") and c.get("song_id"):
            rec["song_id"] = c["song_id"]

    # 1) 歌词路
    if len(q) >= 6:
        for c in _lyric_candidates(text, top_k * 2, use_online, db):
            merge(c, c.get("score", 0), W_LYRIC)

    # 2) 旋律路（本地库，离线）
    if samples is not None and use_melody:
        for c in melody.match(samples, top_k=top_k, db=db):
            merge(c, c.get("score", 0), W_MELODY)

    # 3) 指纹路（在线，原版专用）
    fp = _fingerprint(samples) if (samples is not None and use_fp) else None
    if fp:
        merge(fp, 1.0, W_FP)

    out = sorted(merged.values(), key=lambda c: -c["score"])[:top_k]
    for c in out:
        c["score"] = round(min(1.0, c["score"]), 3)
        c["routes"] = "+".join(sorted(set(c["routes"])))
    # 置信度 = top1 与“不同名歌曲”最高分的分差。
    # 同名不同版本（Live/Remix/DJ版/各人翻唱）不该互相拆台——它们本来就是一首歌。
    if out:
        from .norm import same_song

        t0 = out[0]["title"]
        runner = next((c for c in out[1:] if not same_song(t0, c["title"])), None)
        out[0]["confidence"] = round(out[0]["score"] - (runner["score"] if runner else 0.0), 3)
    return out
