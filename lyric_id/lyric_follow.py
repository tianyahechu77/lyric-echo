"""歌词跟随：识别成功后，持续用 ASR 文本校准"唱到第几行"。

思路借鉴提词器的"AI 语音跟随滚动"：不盲信 LRC 时间轴（主播翻唱速度
不一样、间奏长短不一），而是每轮拿 ASR 出来的歌词文本和 LRC 行做模糊
匹配定位；匹配不上时才按"上次锚点 + 走过的墙钟"内推。两边互相校准：
文本锚点纠时间漂移，时间轴补 ASR 空窗（间奏/静默）。
"""
from __future__ import annotations

import time
from typing import List, Optional, Tuple

from .norm import normalize, similar

MATCH_MIN = 0.45      # 模糊匹配定位的最低置信
SPAN = 3              # 一个 ASR 窗口最多覆盖几行歌词


class LyricFollower:
    """输入 LRC（[(秒, 文本)]），实时跟踪当前唱到哪一行。"""

    def __init__(self, lines: List[Tuple[float, str]],
                 title: str = "", artist: str = "") -> None:
        self.times = [t for t, _ in lines]
        self.texts = [tx for _, tx in lines]
        self.norms = [normalize(tx) for tx in self.texts]
        self.title, self.artist = title, artist
        self.pos = 0                     # 当前唱到的行号
        self._anchor_wall: Optional[float] = None   # 上次文本定位的墙钟
        self._anchor_pos = 0

    # ---------- 核心：每轮 ASR 文本进来校准一次 ----------
    def update(self, asr_text: str, now: Optional[float] = None) -> bool:
        """用一段 ASR 文本定位；返回行号是否变化。"""
        if not self.texts:
            return False
        now = time.time() if now is None else now
        q = normalize(asr_text)
        if len(q) >= 4:
            i, s = self._search(q)
            if s >= MATCH_MIN:
                changed = i != self.pos
                self.pos = i
                self._anchor_wall, self._anchor_pos = now, i   # 文本锚点
                return changed
        # 匹配不上（间奏/静默/ASR 空窗）：按时间内推
        if self._anchor_wall is not None:
            est = self.times[self._anchor_pos] + (now - self._anchor_wall)
            i = self._anchor_pos
            while i + 1 < len(self.times) and self.times[i + 1] <= est:
                i += 1
            if i != self.pos:
                self.pos = i
                return True
        return False

    def _search(self, q: str) -> Tuple[int, float]:
        """在当前位置附近找最匹配的行；ASR 窗口可能横跨 2~3 行，拼接块一起比。

        关键：完整包含会给 similar 满分 1.0，但"多拼一行"的长块不该靠包含
        抢位——按 长度比例 打折，让恰好转好那几行的块胜出。
        """
        lo = max(0, self.pos - 3)                 # 允许小幅回跳（对唱/重复段）
        hi = min(len(self.norms), self.pos + 16)  # 允许快进（漏听几句）
        best_i, best_s = self.pos, 0.0
        for i in range(lo, hi):
            for span in range(1, SPAN + 1):
                j = min(len(self.norms), i + span)
                block = "".join(self.norms[i:j])
                if not block:
                    continue
                s = similar(q, block)
                s *= min(len(q), len(block)) / max(len(q), len(block))
                if s > best_s:
                    best_s, best_i = s, i
        return best_i, best_s

    # ---------- 展示 ----------
    def mmss(self) -> str:
        t = int(self.times[self.pos]) if self.texts else 0
        return f"{t // 60:02d}:{t % 60:02d}"

    def view(self, back: int = 1, fwd: int = 2) -> List[Tuple[int, str, bool]]:
        """[(行号, 文本, 是否当前)]，供控制台/悬浮窗显示。"""
        out = []
        for i in range(max(0, self.pos - back),
                       min(len(self.texts), self.pos + fwd + 1)):
            out.append((i, self.texts[i], i == self.pos))
        return out
