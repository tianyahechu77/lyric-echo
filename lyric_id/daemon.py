"""常驻服务：模型只加载一次，边听边识别，自动发现切歌，歌词跟随显示。

解决"切歌识别慢"：
  - FireRedASR 739MB 只在启动时加载一次（原先每次命令行调用都冷启动十几秒）；
  - 滚动窗口每 LOOP 秒识别一次最近 WINDOW 秒，切歌后第一个循环就能出候选；
  - 切歌检测：相邻两次 ASR 文本相似度骤降 / 能量门限变化 → 视为新歌，立刻识别；
  - 同一首歌连续确认 2 次才报"确认"，避免误报。

歌词跟随（借鉴主播提词器的"语音跟随滚动"）：
  - 歌曲识别成功后拉带时间轴的 LRC，此后每轮 ASR 文本都用来校准"唱到第几行"；
  - 文本锚点纠时间漂移（主播翻唱节奏不同），时间轴补 ASR 空窗（间奏/静默）。

用法：  python -m lyric_id daemon [--loop 5] [--window 12] [--no-follow]
退出：  Ctrl+C
"""
from __future__ import annotations

import collections
import time

import numpy as np

from .asr import Recognizer, rms
from .config import SAMPLE_RATE, STATE_PATH
from .fusion import identify
from .lyric_follow import LyricFollower
from .norm import normalize, same_song, similar
from .online import fetch_lrc_ts

DEFAULT_LOOP = 5.0        # 每 5 秒跑一轮
DEFAULT_WINDOW = 12.0     # 每轮看最近 12 秒
ENERGY_GATE = 0.004
CHANGE_DROP = 0.35        # 文本相似度低于此 → 疑似切歌


def _show(follow: LyricFollower) -> None:
    """打印歌词窗口：当前行 ▶，前后行灰色辅助。"""
    rows = follow.view(back=1, fwd=2)
    head = f"  ♪ [{follow.mmss()}]"
    cur = next((tx for _, tx, on in rows if on), "")
    nxt = [tx for _, tx, on in rows if not on]
    nxt = nxt[-1] if nxt else ""
    print(f"{head} {cur}", flush=True)
    if nxt:
        print(f"        → {nxt}", flush=True)


def run(loop: float = DEFAULT_LOOP, window: float = DEFAULT_WINDOW,
        use_online: bool = True, use_melody: bool = True,
        use_fp: bool = True, follow: bool = True, device: str = "") -> None:
    from .capture import record_loopback

    print(f"[启动] 加载 ASR 模型…", flush=True)
    t0 = time.time()
    rec = Recognizer()
    print(f"[就绪] {rec.dir.name}  加载耗时 {time.time() - t0:.1f}s", flush=True)
    print(f"[就绪] 每 {loop:.0f}s 识别一次，窗口 {window:.0f}s。Ctrl+C 退出。\n", flush=True)

    buf: collections.deque[tuple[float, np.ndarray]] = collections.deque()
    buf_sec = 0.0
    last_text = ""
    last_song = ""
    pending_song = ""
    pending_count = 0
    follower: LyricFollower | None = None

    while True:
        chunk = record_loopback(max(loop, 1.0), device_name=device)
        now = time.time()
        buf.append((now, chunk))
        buf_sec += len(chunk) / SAMPLE_RATE
        while buf_sec > window and len(buf) > 1:
            _, old = buf.popleft()
            buf_sec -= len(old) / SAMPLE_RATE

        audio = np.concatenate([c for _, c in buf])
        r = rms(audio)
        if r < ENERGY_GATE:
            print(".", end="", flush=True)     # 静默：只打点，不跑 ASR
            if follower is not None:
                follower.update("", now)       # 时间轴照常推进
            continue

        text = rec.transcribe(audio)
        q = normalize(text)
        if len(q) < 6:
            continue

        # 歌词跟随：每轮 ASR 文本都来校准行号（当前曲目不变期间持续生效）
        if follower is not None:
            if follower.update(text, now):
                _show(follower)

        sim_prev = similar(text, last_text) if last_text else 0.0
        changed = last_text and sim_prev < CHANGE_DROP
        first = not last_text
        last_text = text

        if not (first or changed):
            continue                          # 同一首歌在继续，不重复识别

        tag = "切歌" if changed else "开播"
        print(f"\n[{tag}] 听到：{text[:40]}{'…' if len(text) > 40 else ''}", flush=True)
        cands = identify(text, top_k=3, use_online=use_online,
                         samples=audio, use_melody=use_melody,
                         use_fp=use_fp)
        if not cands:
            print("  （没查到候选，继续听…）", flush=True)
            continue

        best = cands[0]
        conf = best.get("confidence", 0.0)
        line = f"  → {best['title']}  —  {best.get('artist','')}"
        line += f"   [分 {best['score']:.2f} 路线 {best['routes']}]"
        # 同一首歌不同版本（Live/DJ版）名字有差异，用 same_song 判同歌
        if conf >= 0.25 and same_song(best['title'], pending_song):
            pending_count += 1
        else:
            pending_song, pending_count = best['title'], 1

        if same_song(best['title'], last_song):
            continue                          # 没换歌
        if pending_count >= 2 or conf >= 0.35:
            print(line + ("  ✓确认" if pending_count >= 2 else "  (可能)"), flush=True)
            last_song = best['title']
            if follow:
                follower = _make_follower(best)
                if follower is not None:
                    _show(follower)
        else:
            print(line + "  …再听听", flush=True)

        for alt in cands[1:]:
            print(f"     备选：{alt['title']} — {alt.get('artist','')}"
                  f" [{alt['score']:.2f} {alt['routes']}]", flush=True)


def _make_follower(best: dict) -> LyricFollower | None:
    """识别成功后拉带时间轴 LRC，建歌词跟随器。失败返回 None（跟随静默降级）。"""
    sid = best.get("song_id")
    lines = fetch_lrc_ts(sid) if sid else []
    if not lines:
        print("  （这首歌没拿到带时间轴的歌词，跳过跟随显示）", flush=True)
        return None
    f = LyricFollower(lines, title=best.get("title", ""),
                      artist=best.get("artist", ""))
    print(f"  ♪ 歌词跟随已就绪（{len(lines)} 行）", flush=True)
    return f
