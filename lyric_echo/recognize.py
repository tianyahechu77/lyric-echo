"""歌曲识别（新版）：三路融合识别 + 文本锚点校准。

替换旧版纯 Shazam 实现，接口与旧版一致（identified/noMatch/status 信号、
trigger/set_interval/stop），core.py 基本不用改。
  - 主力：本机 FireRedASR 把歌声转文字 → 歌词检索（翻唱/跑调/变速也能中）
  - 辅助：旋律 + Shazam 指纹（fusion.identify 三路投票）
  - 识别成功后每轮用 ASR 文本在歌词行里定位（持续校准，防越唱越偏）
"""
from __future__ import annotations

import logging
import threading
import time
from typing import List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from .audio import AudioCapture, rms_db

log = logging.getLogger(__name__)

SCORE_ADOPT = 0.33     # 融合候选低于此分不当真（防广告/说话声乱入）
MATCH_MIN = 0.45       # 文本定位最低置信（与 LyricFollower 一致）
NEAR_SEC = 25.0        # 先在预计位置附近找行，防副歌重复段抢位


def _locate_line(lines: List[tuple], text: str,
                 near_sec: Optional[float] = None) -> Tuple[float, float]:
    """找 ASR 文本落在哪些歌词行（拼 1~3 行一起比），返回 (行起点秒, 相似度)。

    给了 near_sec 先在它附近找（副歌重复歌词不跳到第一遍），找不到再全局兜底。
    长度比折扣：多拼的长块不该靠“包含”抢位。
    """
    from lyric_id.norm import normalize, similar

    q = normalize(text)
    if not q or not lines:
        return 0.0, 0.0
    norms = [normalize(tx) for _, tx in lines]

    def _scan(idxs) -> Tuple[int, float]:
        best_i, best_s = 0, 0.0
        for i in idxs:
            for span in (1, 2, 3):
                j = min(len(norms), i + span)
                block = "".join(norms[i:j])
                if not block:
                    continue
                s = similar(q, block)
                s *= min(len(q), len(block)) / max(len(q), len(block))
                if s > best_s:
                    best_s, best_i = s, i
        return best_i, best_s

    if near_sec is not None:
        center = min(range(len(lines)), key=lambda i: abs(lines[i][0] - near_sec))
        lo, hi = max(0, center - 6), min(len(lines), center + 10)
        i, s = _scan(range(lo, hi))
        if s >= MATCH_MIN:
            return float(lines[i][0]), s
    i, s = _scan(range(len(lines)))
    return float(lines[i][0]), s


class RecognizeWorker(QThread):
    """后台循环：听系统声音 → ASR 文本 → 定位校准 / 三路融合识别。"""

    identified = Signal(dict)
    noMatch = Signal()
    status = Signal(str)
    failed = Signal(str)

    def __init__(self, audio: AudioCapture, interval: int = 7, clip_seconds: float = 12.0):
        super().__init__()
        self.audio = audio
        self.interval = interval
        self.clip_seconds = clip_seconds
        self.enabled = True
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._next_at = 0.0
        self._busy = False
        self._since = 0.0
        self._rec = None                      # ASR 识别器（线程内加载一次常驻）
        self._cache_title = ""
        self._cache_artist = ""
        self._cache_lines: List[tuple] = []   # [(秒, 文本)]
        self._last_pos = 0.0
        self._last_wall = 0.0

    # ---------------------------------------------------------------- 控制
    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.wait(6000)

    def trigger(self) -> None:
        """立刻重新完整识别（“重新识别”按钮、切歌/断流事件）。"""
        self.clear_cache()
        self._next_at = 0.0
        self._wake.set()

    def clear_cache(self) -> None:
        self._cache_lines = []
        self._cache_title = ""
        self._cache_artist = ""
        self._last_pos = 0.0
        self._last_wall = 0.0

    def set_interval(self, seconds: int) -> None:
        self.interval = max(3, int(seconds))
        self._next_at = min(self._next_at, time.monotonic() + self.interval)
        self._wake.set()

    @property
    def busy(self) -> bool:
        return self._busy

    # ---------------------------------------------------------------- 主循环
    def run(self) -> None:
        try:
            self._main()
        except Exception as e:
            log.exception("识别线程异常")
            self.failed.emit(f"识别线程异常：{e}")

    def _main(self) -> None:
        from lyric_id.asr import Recognizer
        from lyric_id.fusion import identify
        from lyric_id.norm import normalize

        self.status.emit("正在加载识别模型（约 6 秒）…")
        t0 = time.time()
        self._rec = Recognizer()
        self.status.emit(f"模型就绪，正在聆听系统声音…（加载 {time.time() - t0:.0f}s）")

        while not self._stop.is_set():
            self._wake.clear()
            wait = self._next_at - time.monotonic()
            if wait > 0:
                for _ in range(int(wait * 10) + 1):
                    if self._stop.is_set():
                        return
                    if self._wake.wait(0.1):
                        break
                continue

            if not (self.enabled and self.audio.active and self.audio.running):
                self._next_at = time.monotonic() + 1.5
                continue

            clip, clip_start, dur = self.audio.get_clip(self.clip_seconds, since=self._since)
            if clip is None or len(clip) < int(16000 * 5.0):
                self._next_at = time.monotonic() + 1.5
                continue
            if rms_db(clip) < self.audio.silence_db + 3:
                self._next_at = time.monotonic() + 1.5
                continue

            self._busy = True
            ok = False
            retry = 5.0
            try:
                text = self._rec.transcribe(clip)
                if len(normalize(text)) < 6:
                    self._next_at = time.monotonic() + 2.0
                    self._busy = False
                    continue

                res = None
                # ① 已知曲目：先用文本在歌词里定位（本地、快、持续校准）
                if self._cache_lines:
                    near = None
                    if self._last_wall:
                        near = self._last_pos + (time.monotonic() - self._last_wall)
                    pos, score = _locate_line(self._cache_lines, text, near_sec=near)
                    if score >= MATCH_MIN:
                        self._last_pos, self._last_wall = pos, time.monotonic()
                        res = self._make_res(self._cache_title, self._cache_artist,
                                             pos, clip_start, dur, text)
                        res["calibrated"] = True

                # ② 定位不上（切歌/新歌/间奏）：三路融合识别
                if res is None:
                    self.status.emit("识别中…")
                    cands = identify(text, top_k=3, samples=clip)
                    best = cands[0] if cands else None
                    if best is None or float(best.get("score") or 0) < SCORE_ADOPT:
                        self._since = clip_start + dur
                        self.noMatch.emit()
                        self.status.emit("未识别到")
                        retry = 3.0
                    else:
                        offset, lines = self._lyrics_for(best, text)
                        self._cache_title = best.get("title") or ""
                        self._cache_artist = best.get("artist") or ""
                        self._cache_lines = lines
                        self._last_pos = offset
                        self._last_wall = time.monotonic()
                        res = self._make_res(self._cache_title, self._cache_artist,
                                             offset, clip_start, dur, text)
                        res["lines"] = lines          # 把刚拿到的同步歌词一并交给 UI 层，避免二次联网换错版本
                        res.update(album="", score=float(best.get("score") or 0),
                                   routes=best.get("routes", ""),
                                   confidence=float(best.get("confidence") or 0))
                        self._since = 0.0
                        self.status.emit(f"已识别（{res['routes']}）")

                if res is not None:
                    ok = True
                    self.identified.emit(res)
            except Exception as e:
                log.warning("识别异常：%s: %s", type(e).__name__, e)
                self.status.emit(f"识别失败：{type(e).__name__}")
                retry = 3.0
            finally:
                self._busy = False
                self._next_at = time.monotonic() + (max(5, self.interval) if ok else retry)

    # ---------------------------------------------------------------- 辅助
    @staticmethod
    def _make_res(title: str, artist: str, offset: float,
                  clip_start: float, dur: float, text: str) -> dict:
        """组装与旧版兼容的结果字典。offset = 片段起点对应的歌内秒数。"""
        return {
            "title": title, "artist": artist, "album": "",
            "offset": float(offset), "clip_start": float(clip_start),
            "clip_len": float(dur), "clip_end": float(clip_start) + float(dur),
            "key": "", "cover": "", "shazam_url": "", "text": text,
        }

    @staticmethod
    def _lyrics_for(best: dict, text: str) -> Tuple[float, List[tuple]]:
        """拉带时间轴歌词并定位 offset；拿不到歌词返回 (0.0, [])。"""
        sid = best.get("song_id")
        lines: List[tuple] = []
        if sid:
            try:
                from lyric_id.online import fetch_lrc_ts

                lines = fetch_lrc_ts(sid) or []
            except Exception:
                lines = []
        offset = 0.0
        if lines:
            offset, score = _locate_line(lines, text)
            if score < MATCH_MIN:
                offset = 0.0
        return offset, lines


def same_song(a: dict, b: dict) -> bool:
    """两份识别结果是否同一首歌（Live/DJ版/翻唱算同歌）。"""
    if not a or not b:
        return False
    from lyric_id.norm import normalize, same_song as _ss

    if _ss(a.get("title") or "", b.get("title") or ""):
        return True
    return normalize(a.get("title") or "") == normalize(b.get("title") or "")
