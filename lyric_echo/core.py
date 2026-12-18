"""核心引擎：把“听声音 → 识别 → 取歌词 → 计时 → 校准”串起来。"""
from __future__ import annotations

import logging
import re
import time
from typing import List, Optional

from PySide6.QtCore import QObject, QThread, Signal

from . import lyrics as lyr
from .audio import AudioCapture, default_loopback_name, list_loopback_devices  # noqa: F401
from .config import Config
from .library import Library, _base_key, detect_lang
from .recognize import RecognizeWorker, _locate_line, same_song

log = logging.getLogger(__name__)


def _has_cjk(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in (s or ""))


def _same_base(song: Optional[dict], title: str, artist: str) -> bool:
    """当前曲目和这首歌是不是同一首（忽略版本/时长差异）。"""
    if not song:
        return False
    key_base = song.get("base_key") or (song.get("key") or "").split("#")[0]
    return key_base == _base_key(title, artist)


class FetchWorker(QThread):
    """在线检索歌词，避免卡住界面。"""

    done = Signal(object)

    def __init__(self, title: str, artist: str, duration: Optional[float],
                 prefer_netease: bool = False, convert_zh: bool = True, want_lang: str = ""):
        super().__init__()
        self.title = title
        self.artist = artist
        self.duration = duration
        self.prefer_netease = prefer_netease
        self.convert_zh = convert_zh
        self.want_lang = want_lang

    def run(self) -> None:
        try:
            res = lyr.fetch_lyrics(self.title, self.artist, self.duration, self.prefer_netease)
            if res and self.want_lang:
                res = self._same_lang(res)
            if res and self.convert_zh:
                res["lrc"] = lyr.to_simplified(res["lrc"])
                res["lines"] = lyr.parse_lrc(res["lrc"])
            self.done.emit(res or {})
        except Exception:
            self.done.emit({})

    def _same_lang(self, res: dict) -> dict:
        """取回的歌词语种和正在唱的不一致时，直接按语种再搜一遍（中文歌配到英文/韩文版最常见）。"""
        lrc = res.get("lrc") or ""
        if detect_lang(lrc) == self.want_lang:
            return res
        try:
            for it in lyr.search_netease(self.title, self.artist, limit=10):
                raw = lyr.fetch_netease_lyric(it["id"])
                if raw and detect_lang(raw) == self.want_lang and lyr.parse_lrc(raw):
                    log.info("按语种换源命中：%s ← 网易云 %s", self.title, it.get("title"))
                    return {"lrc": raw, "lines": lyr.parse_lrc(raw),
                            "source": f"网易云·{it.get('title') or ''}",
                            "duration": it.get("duration") or res.get("duration") or 0}
        except Exception:
            pass
        return res



class SearchWorker(QThread):
    resultsReady = Signal(object)

    def __init__(self, title: str, artist: str, source: str, duration: Optional[float] = None):
        super().__init__()
        self.title = title
        self.artist = artist
        self.source = source
        self.duration = duration

    def run(self) -> None:
        try:
            if self.source == "netease":
                items = lyr.search_netease(self.title, self.artist, limit=12)
                for it in items:
                    raw = lyr.fetch_netease_lyric(it["id"])
                    it["lrc"] = raw
                    it["synced"] = bool(lyr.parse_lrc(raw))
                    it["lines"] = lyr.parse_lrc(raw)
            else:
                items = lyr.search_lrclib(self.title, self.artist, self.duration, limit=15)
                for it in items:
                    it["lines"] = lyr.parse_lrc(it.get("lrc") or "")
            self.resultsReady.emit(items)
        except Exception:
            self.resultsReady.emit([])


class Engine(QObject):
    songChanged = Signal(object)
    lyricsChanged = Signal()
    statusChanged = Signal(str)
    libraryChanged = Signal()
    audioStateChanged = Signal(bool)
    rateChanged = Signal(float)      # 播放速度倍率（翻唱/变速版）

    def __init__(self, cfg: Config, lib: Library):
        super().__init__()
        self.cfg = cfg
        self.lib = lib
        self.audio = AudioCapture(
            cfg.get("device"),
            silence_db=float(cfg.get("silence_db")),
            silence_hold=float(cfg.get("silence_hold")),
            pause_db=float(cfg.get("pause_db", -74.0)),
        )
        self.worker = RecognizeWorker(self.audio, interval=int(cfg.get("detect_interval")))
        self.worker.identified.connect(self._on_identified)
        self.worker.noMatch.connect(self._on_no_match)
        self.worker.status.connect(self.statusChanged)
        self.worker.failed.connect(self.statusChanged)
        self.audio.playingChanged.connect(self._on_active)
        self.audio.activeChanged.connect(self.audioStateChanged.emit)
        self.audio.discontinuity.connect(self._on_break)
        self.audio.failed.connect(self.statusChanged)

        self.song: Optional[dict] = None
        self.lines: List[tuple] = []
        self.offset_s = 0.0
        self.rate = 1.0                  # 歌词时间轴的播放速度倍率
        self._anchors: List[tuple] = []  # [(片段起点monotonic, 歌内偏移)] 用于自动测速
        self.anchor_pos = 0.0
        self.anchor_mono = time.monotonic()
        self.playing = False
        self._misses = 0
        self._last_asr_text = ""
        self._last_asr_mono = 0.0
        self._rate_samples: List[tuple] = []   # [(切片起点, 歌内位置, 片段长度)] 自动测速样本
        self._rate_hist: List[float] = []      # 最近几次测出的倍率，用来判断“稳不稳”
        self._lang_retry = False               # 歌词语种不符时只换源重试一次
        self._last_break = 0.0
        self._fetch: Optional[FetchWorker] = None
        self._search: List[SearchWorker] = []
        self.recognition_enabled = True
        self._started = False
        self.detect_interval = int(cfg.get("detect_interval"))
        self.verify_interval = int(cfg.get("verify_interval"))

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.audio.start()
        self.worker.start()
        self.statusChanged.emit("正在聆听系统声音…")

    def shutdown(self) -> None:
        self.worker.stop()
        self.audio.stop()

    # ---------------------------------------------------------------- 状态
    def position(self) -> float:
        if not self.song:
            return 0.0
        return max(0.0, self.position_raw() + self.offset_s)

    def position_raw(self) -> float:
        base = self.anchor_pos
        if self.playing:
            base += (time.monotonic() - self.anchor_mono) * self.rate
        return max(0.0, base)

    def current_index(self, pos: Optional[float] = None) -> int:
        if not self.lines:
            return -1
        pos = self.position() if pos is None else pos
        lo, hi = 0, len(self.lines) - 1
        idx = -1
        while lo <= hi:
            mid = (lo + hi) // 2
            if self.lines[mid][0] <= pos + 0.02:
                idx = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return idx

    def has_content(self) -> bool:
        return bool(self.song)

    # ---------------------------------------------------------------- 音频空闲
    def _on_active(self, active: bool) -> None:
        if not active and self.playing:
            self.anchor_pos = self.position_raw()
            self.anchor_mono = time.monotonic()
            self.playing = False
        elif active and not self.playing:
            self.anchor_mono = time.monotonic()
            self.playing = True
        self.audioStateChanged.emit(active)

    # ---------------------------------------------------------------- 识别结果
    def _on_identified(self, res: dict) -> None:
        self._misses = 0
        log.info("识别到：%s - %s（片段起点 %.1fs）", res.get("title"), res.get("artist"), res.get("offset", 0))
        self.worker.set_interval(self.verify_interval)
        if self.song and same_song(self.song, res):
            self._remember_anchor(res)
            self._auto_calibrate(res)
            self._reanchor(res)
            if self.song.get("key") and bool(self.cfg.get("auto_ingest", True)):
                self.lib.set_asr(self.song["key"], res.get("text") or "")
                self.lib.bump(self.song["key"])
            return
        self._start_song(res)

    # ---------------------------------------------------------------- 自动测速（自适应不同人/不同速度）
    def _auto_calibrate(self, res: dict) -> None:
        """跟唱越久越容易偏：拿“切片起点 ↔ 歌内位置”做线性回归，算出这一版的实际速度。

        人唱的比原版慢/快、副歌重复段被定位到别处，都会体现在斜率上；残差太大就
        判定为识别错位，宁可不改，避免把好好的时间轴拖歪。
        """
        if not self.song or not bool(self.cfg.get("auto_calibrate", True)):
            return
        try:
            t = float(res.get("clip_start") or 0.0)
            off = float(res.get("offset") or 0.0)
            ln = float(res.get("clip_len") or 12.0)
        except Exception:
            return
        if off <= 0.1 and self.position_raw() > 20:
            return                      # 片头定位不到，不参与测速
        self._rate_samples.append((t, off, ln))
        self._rate_samples = [p for p in self._rate_samples if t - p[0] <= 240][-12:]
        pts = self._rate_samples
        if len(pts) < 4:
            return
        span = pts[-1][0] - pts[0][0]
        if span < 45:
            return
        t0, o0 = pts[0][0], pts[0][1]
        xs = [p[0] - t0 for p in pts]
        ys = [p[1] - o0 for p in pts]
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 1:
            return
        sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        rate = sxy / sxx
        resid = max(abs(y - (my + rate * (x - mx))) for x, y in zip(xs, ys))
        if resid > 6.0 or not (0.72 <= rate <= 1.40):
            return                      # 这段不可信（副歌抢位/识别错行）
        # 稳定性门槛：最近 3 次拟合要互相接近才动手。
        # 之前每次拟合都直接生效，实测一首歌能改上百次、倍率在 0.79~1.12 之间乱跳，
        # 屏幕上就是“歌词时快时慢”。
        self._rate_hist.append(rate)
        self._rate_hist = self._rate_hist[-3:]
        if len(self._rate_hist) < 3:
            return
        med = sorted(self._rate_hist)[1]
        if abs(med - rate) > 0.02:
            return                      # 三次结果不一致，多半是定位跳行，先不动
        target = round(0.6 * self.rate + 0.4 * med, 3)      # 低通，平滑靠近
        target = max(self.rate - 0.10, min(self.rate + 0.10, target))
        if abs(target - 1.0) < 0.015 or abs(target - self.rate) < 0.015:
            return
        log.info("自动测速 %.3f×（样本 %d，跨度 %.0fs，残差 %.1fs，平滑后 %.3f×，原倍率 %.2f）",
                 med, n, span, resid, target, self.rate)
        self._apply_rate(target)

    def _apply_rate(self, rate: float) -> None:
        rate = max(0.70, min(1.40, round(float(rate), 3)))
        cur = self.position()
        self.rate = rate
        self.anchor_pos = max(0.0, cur - self.offset_s)
        self.anchor_mono = time.monotonic()
        if self.song:
            self.lib.set_rate(self.song["key"], rate)
            self.lib.set_auto_rate(self.song["key"], rate)
            self.song["rate"] = rate
        self.rateChanged.emit(rate)
        self.statusChanged.emit(
            f"已自动测速：这版比原唱{'慢' if rate < 1 else '快'} {abs(1 - rate) * 100:.0f}%，歌词时间轴已同步伸缩")
        self.lyricsChanged.emit()

    def _remember_anchor(self, res: dict) -> None:
        """记下“片段起始时刻 ↔ 歌内偏移”，用于自动测速（判断播放的是不是变速/翻唱版）。"""
        self._anchors.append((float(res.get("clip_start") or 0.0), float(res.get("offset") or 0.0)))
        del self._anchors[:-3]

    def _on_no_match(self, *args) -> None:
        self._misses += 1
        log.info("未识别到（连续第 %d 次）", self._misses)
        if self.song and self._misses >= 2:
            # 连着两段都听不出来：多半已经换歌/进广告，先撤掉旧歌词，避免一直空跑别人的词
            self._clear_song()
            self.statusChanged.emit("未识别到歌曲，重新聆听中…")

    def _on_break(self) -> None:
        """音频断过（切歌、暂停后恢复）：用更短的间隔快速复核一次，别干等复核周期。"""
        if not self.song:
            return
        now = time.monotonic()
        if now - self._last_break < 3.0:      # 防抖动：连续小断裂不重复触发
            return
        self._last_break = now
        self.worker.set_interval(self.detect_interval)
        self.worker.trigger()
        self.statusChanged.emit("检测到音频切换，正在重新确认曲目…")

    def _reanchor(self, res: dict) -> None:
        # clip_start 是“音频片段起点”的系统时间，乘上倍率才对应歌内时间轴
        expected = self.position_raw() - (time.monotonic() - res["clip_start"]) * self.rate
        drift = res["offset"] - expected
        if abs(drift) > 0.4:
            self.anchor_pos = res["offset"]
            self.anchor_mono = res["clip_start"]
            hint = ""
            if abs(drift) > 1.2 and abs(self.rate - 1.0) < 1e-6:
                hint = "　（若是翻唱/变速版，点“自动测速”）"
            self.statusChanged.emit(f"已同步进度（偏差 {drift:+.1f}s 已修正）{hint}")
            self.lyricsChanged.emit()
        else:
            self.statusChanged.emit(f"已识别 · 同步正常（偏差 {drift:+.2f}s）")

    def _start_song(self, res: dict) -> None:
        base = _base_key(res["title"], res["artist"])
        dur = float(res.get("duration") or 0)
        asr_lang = detect_lang(res.get("text") or "")
        self._lang_retry = False
        self.worker.set_interval(self.verify_interval)
        # 自动入库：不管有没有歌词，先把这首歌（按时长分版本）记进库
        if bool(self.cfg.get("auto_ingest", True)):
            try:
                self.lib.ensure(res["title"], res["artist"], dur)
            except Exception:
                log.warning("自动入库失败", exc_info=True)
        rec = self.lib.resolve(res["title"], res["artist"], dur, asr_lang or None)
        if rec and self.lib.lyrics_of(rec):
            self.lib.save(res["title"], res["artist"], res.get("album") or rec.get("album") or "",
                          rec.get("duration") or dur, "", "", touch=True)
            rec = self.lib.get(rec["key"]) or rec
            self._apply_song(rec, res["offset"], res["clip_start"])
            self._rate_samples = [(float(res["clip_start"]), float(res["offset"]),
                                   float(res.get("clip_len") or 12.0))]
            if rec.get("key"):
                self.lib.set_asr(rec["key"], res.get("text") or "")
            self.statusChanged.emit(f"本地歌词库命中 · {rec.get('title')}")
            return

        self.song = {
            "key": rec.get("key") if rec else base,
            "base_key": base,
            "title": res["title"],
            "artist": res["artist"],
            "album": res.get("album") or "",
            "lrc": "",
            "offset_ms": rec.get("offset_ms", 0) if rec else 0,
            "rate": (rec.get("rate") or 1.0) if rec else 1.0,
            "source": "",
            "duration": dur,
        }
        self.lines = []
        self.offset_s = float(self.song.get("offset_ms") or 0) / 1000.0
        self.rate = float(self.song.get("rate") or 1.0)
        self.rateChanged.emit(self.rate)
        self._anchors = [(float(res["clip_start"]), float(res["offset"]))]
        self._rate_samples = [(float(res["clip_start"]), float(res["offset"]),
                               float(res.get("clip_len") or 12.0))]
        self.anchor_pos = res["offset"]
        self.anchor_mono = res["clip_start"]
        self._last_asr_text = res.get("text") or ""
        self._last_asr_mono = float(res.get("clip_start") or 0.0)
        self.playing = self.audio.clock_active
        self.songChanged.emit(self.song)
        self.lyricsChanged.emit()
        # 识别引擎已经拿到过带时间轴的歌词（多来自识别命中的那一版），直接用，
        # 免得二次联网换回英文/翻译版歌词，导致中文歌声对不上行。
        preset = res.get("lines") or []
        if preset and asr_lang and detect_lang("".join(t for _s, t in preset)) not in ("", asr_lang):
            log.info("识别引擎给的歌词语种不符（%s ≠ %s），改用联网检索",
                     detect_lang("".join(t for _s, t in preset)), asr_lang)
            preset = []
        if preset:
            text = lyr.build_lrc(preset, res["title"], res["artist"])
            rec = self.lib.save(res["title"], res["artist"], "", dur,
                                text, res.get("source") or "识别同步歌词", touch=False)
            self.song = rec
            self.song["base_key"] = base
            self.lines = preset
            self.offset_s = float(rec.get("offset_ms") or 0) / 1000.0
            self.songChanged.emit(self.song)
            self.lyricsChanged.emit()
            self.statusChanged.emit("歌词已就绪 · 识别同步歌词")
            return
        self.statusChanged.emit("正在获取歌词…")
        self._fetch_lyrics(res["title"], res["artist"], None)

    def _fetch_lyrics(self, title: str, artist: str, duration: Optional[float],
                      force: bool = False, prefer: Optional[bool] = None) -> None:
        if self._fetch and self._fetch.isRunning():
            try:
                self._fetch.done.disconnect()
            except Exception:
                pass
            self._fetch.quit()
        if prefer is None:
            prefer = bool(self.cfg.get("prefer_netease"))
        # 语种以“正在唱的内容”(ASR) 为主、歌名为辅：中文歌被识别成英文名
        # （读你→Read You、唯一→The Only）时，靠歌名判断会把中文歌词全拦掉。
        _asr = self._last_asr_text or ""
        want = (detect_lang(_asr) if len(_asr) >= 8 else "") or detect_lang(title)
        w = FetchWorker(title, artist, duration,
                        prefer_netease=prefer,
                        convert_zh=bool(self.cfg.get("convert_zh")),
                        want_lang=want)
        w.done.connect(lambda res: self._on_fetched(title, artist, res, force))
        w.finished.connect(lambda: self._search.remove(w) if w in self._search else None)
        self._search.append(w)
        self._fetch = w
        w.start()

    def _on_fetched(self, title: str, artist: str, res: dict, force: bool) -> None:
        if not res or not res.get("lines"):
            if _same_base(self.song, title, artist):
                self.statusChanged.emit("未找到歌词，可在控制台里手动搜索或导入 LRC")
            return
        if not _same_base(self.song, title, artist) and not force:
            return  # 已经切歌
        # 语种校验：中文歌手里混进韩文/英文版歌词是最常见的“唱一半变外语”
        _asr = self._last_asr_text or ""
        asr_lang = (detect_lang(_asr) if len(_asr) >= 8 else "") or detect_lang(title)
        got_lang = detect_lang(res.get("lrc") or "")
        if asr_lang and got_lang and asr_lang != got_lang:
            if not self.lines:
                # 还没有任何歌词时，宁可显示一版可疑的，也别一片空白
                log.info("歌词语种存疑（%s vs %s），暂无歌词，先采用：%s",
                         asr_lang, got_lang, res.get("source"))
            else:
                log.info("歌词语种不符：%s - %s（识别为 %s，歌词为 %s，来源 %s），丢弃",
                         title, artist, asr_lang, got_lang, res.get("source"))
                if not self._lang_retry:
                    self._lang_retry = True
                    self.statusChanged.emit("这版歌词语种对不上，正在换源重试…")
                    self._fetch_lyrics(title, artist, res.get("duration"), force=True,
                                       prefer=not bool(self.cfg.get("prefer_netease")))
                else:
                    self.statusChanged.emit("歌词语言对不上，先保持当前歌词")
                return
        self._lang_retry = False
        rec = self.lib.save(title, artist, "", res.get("duration") or 0,
                            res["lrc"], res.get("source") or "", touch=False)
        alias = ""
        src = res.get("source") or ""
        if "·" in src:
            alias = src.split("·", 1)[1].strip()
        if alias and not _has_cjk(title) and _has_cjk(alias):
            rec = dict(rec)
            rec["display_title"] = alias  # 例：Shazam 给 "Sunny Day"，歌词源给 "晴天"
        log.info("歌词就绪：%s ← %s（%d 行）", title, res.get("source"), len(res.get("lines") or []))
        self.libraryChanged.emit()
        if _same_base(self.song, title, artist):
            self.song = rec
            self.song.setdefault("base_key", _base_key(title, artist))
            self.lines = lyr.parse_lrc(rec.get("lrc") or "")
            self.offset_s = float(rec.get("offset_ms") or 0) / 1000.0
            # 歌词到手后用识别时的 ASR 文本精确定位一次（片头常是中段进歌）
            if self._last_asr_text and self.lines:
                pos, s = _locate_line(self.lines, self._last_asr_text)
                if s >= 0.55:
                    self.anchor_pos = max(0.0, pos - self.offset_s)
                    self.anchor_mono = self._last_asr_mono or time.monotonic()
            if rec.get("key"):
                self.lib.set_asr(rec["key"], self._last_asr_text)
            self.songChanged.emit(self.song)
            self.lyricsChanged.emit()
            self.statusChanged.emit(f"歌词已就绪 · {res.get('source')}")

    def _apply_song(self, rec: dict, anchor_pos: float, anchor_mono: float) -> None:
        self.song = rec
        self.lines = self.lib.lyrics_of(rec)
        self.offset_s = float(rec.get("offset_ms") or 0) / 1000.0
        self.rate = float(rec.get("rate") or 1.0)
        self.rateChanged.emit(self.rate)
        self._anchors = [(float(anchor_mono), float(anchor_pos))]
        self.anchor_pos = anchor_pos
        self.anchor_mono = anchor_mono
        self.playing = self.audio.clock_active
        self.songChanged.emit(self.song)
        self.lyricsChanged.emit()

    def _clear_song(self) -> None:
        self.worker.clear_cache()
        self.song = None
        self.lines = []
        self.offset_s = 0.0
        self.rate = 1.0
        self._anchors = []
        self._rate_samples = []
        self._rate_hist = []
        self._misses = 0
        self.worker.set_interval(self.detect_interval)
        self.rateChanged.emit(1.0)
        self.songChanged.emit(None)
        self.lyricsChanged.emit()

    # ---------------------------------------------------------------- 校准
    def nudge_offset(self, delta: float) -> None:
        if not self.song:
            return
        self.offset_s = round(self.offset_s + delta, 3)
        self.lib.set_offset(self.song["key"], int(round(self.offset_s * 1000)))
        self.song["offset_ms"] = int(round(self.offset_s * 1000))
        self.statusChanged.emit(f"歌词偏移 {self.offset_s:+.2f}s")
        self.lyricsChanged.emit()

    def reset_offset(self) -> None:
        if not self.song:
            return
        self.offset_s = 0.0
        self.lib.set_offset(self.song["key"], 0)
        self.song["offset_ms"] = 0
        self.statusChanged.emit("歌词偏移已归零")
        self.lyricsChanged.emit()

    # ---------------------------------------------------------------- 速度倍率
    def set_rate(self, rate: float, persist: bool = True) -> None:
        """调整歌词时间轴的速度倍率（主播翻唱、变速版比原版快/慢时用）。

        改倍率的瞬间按“当前位置”重新锚定，歌词不会跳。
        """
        rate = max(0.70, min(1.40, round(float(rate), 3)))
        if not self.song:
            self.rate = rate
            self.rateChanged.emit(rate)
            return
        cur = self.position()
        self.rate = rate
        self.anchor_pos = max(0.0, cur - self.offset_s)
        self.anchor_mono = time.monotonic()
        if persist:
            self.lib.set_rate(self.song["key"], rate)
            self.song["rate"] = rate
        self.rateChanged.emit(rate)
        msg = f"播放速度 {rate:.2f}×（歌词时间轴按新倍率伸缩）"
        if absorb := abs(rate - 1.0):
            msg += f"，比原版{'慢' if rate < 1 else '快'} {absorb * 100:.1f}%"
        self.statusChanged.emit(msg)
        self.lyricsChanged.emit()

    def nudge_rate(self, delta: float) -> None:
        self.set_rate(self.rate + delta)

    def auto_rate(self):
        """用最近两次识别锚点估倍率：同一首歌内，歌内偏移增量 ÷ 实际经过时间。"""
        if not self.song:
            self.statusChanged.emit("还没有识别到歌曲")
            return None
        if len(self._anchors) < 2:
            self.statusChanged.emit("自动测速要两次识别结果，等下一轮复核（约 10 秒）再点")
            return None
        (t1, o1), (t2, o2) = self._anchors[0], self._anchors[-1]
        dt = t2 - t1
        if dt < 8:
            self.statusChanged.emit("两次识别间隔太短，晚点再点“自动测速”")
            return None
        cand = (o2 - o1) / dt
        if not (0.75 <= cand <= 1.35):
            self.statusChanged.emit(f"估出来 {cand:.2f}× 不可信（可能有识别错位），未采用")
            return None
        if abs(cand - 1.0) < 0.005:
            self.set_rate(1.0, persist=False)
            self.statusChanged.emit("测速 ≈ 1.00×：就是原速，差异只是识别误差")
            return 1.0
        self.set_rate(cand)
        self.statusChanged.emit(f"自动测速 {cand:.2f}× 已应用并写入本地库")
        return cand

    def align_to_line(self, idx: int) -> None:
        """让选中的这行歌词“就是现在” —— 换算成整体偏移。"""
        if not self.song or not self.lines or not (0 <= idx < len(self.lines)):
            return
        delta = self.lines[idx][0] - self.position()
        self.nudge_offset(delta)
        self.statusChanged.emit(f"已按第 {idx + 1} 行对齐（{delta:+.2f}s）")

    def capture_line_time(self, idx: int) -> List[tuple]:
        """把当前播放时间写进这一行，后续行同步平移，保持相对间隔。"""
        if not self.lines or not (0 <= idx < len(self.lines)):
            return self.lines
        pos = round(self.position(), 2)
        delta = pos - self.lines[idx][0]
        new_lines = list(self.lines)
        for i in range(idx, len(new_lines)):
            new_lines[i] = (max(0.0, round(new_lines[i][0] + delta, 2)), new_lines[i][1])
        if idx > 0 and new_lines[idx][0] <= new_lines[idx - 1][0]:
            new_lines[idx] = (round(new_lines[idx - 1][0] + 0.1, 2), new_lines[idx][1])
        self.set_lines(new_lines, persist=True)
        return new_lines

    def set_lines(self, lines: List[tuple], persist: bool = True) -> None:
        self.lines = sorted([(max(0.0, float(t)), str(s)) for t, s in lines], key=lambda r: r[0])
        if persist and self.song:
            text = lyr.build_lrc(self.lines, self.song.get("title", ""), self.song.get("artist", ""))
            self.song = self.lib.update_lrc(self.song["key"], text) or self.song
            self.libraryChanged.emit()
        self.lyricsChanged.emit()

    def set_lrc_text(self, text: str) -> None:
        if not self.song:
            return
        self.song = self.lib.update_lrc(self.song["key"], text) or self.song
        self.lines = lyr.parse_lrc(text)
        self.libraryChanged.emit()
        self.lyricsChanged.emit()

    # ---------------------------------------------------------------- 手动
    def use_result(self, item: dict, title: Optional[str] = None, artist: Optional[str] = None) -> None:
        """把搜索结果写进歌词库并立即显示。"""
        t = title or (self.song or {}).get("title") or item.get("title") or ""
        a = artist or (self.song or {}).get("artist") or item.get("artist") or ""
        text = item.get("lrc") or lyr.build_lrc(item.get("lines") or [])
        if not text:
            return
        if self.cfg.get("convert_zh"):
            text = lyr.to_simplified(text)
        rec = self.lib.save(t, a, item.get("album") or "", item.get("duration") or 0,
                            text, item.get("source") or "手动", touch=False)
        self.libraryChanged.emit()
        if _same_base(self.song, t, a):
            self.song = rec
            self.song.setdefault("base_key", _base_key(t, a))
            self.lines = lyr.parse_lrc(rec.get("lrc") or "")
            self.lyricsChanged.emit()
            self.songChanged.emit(self.song)
            self.statusChanged.emit("歌词已更新")

    def import_lrc(self, path: str) -> None:
        rec = self.lib.import_lrc(path)
        self.libraryChanged.emit()
        if self.song and rec.get("key") == self.song.get("key"):
            self._apply_song(rec, self.anchor_pos, self.anchor_mono)
        self.statusChanged.emit(f"已导入 {rec.get('title')}")

    def search(self, title: str, artist: str, source: str, callback) -> None:
        w = SearchWorker(title, artist, source)
        w.resultsReady.connect(callback)
        w.finished.connect(lambda: self._search.remove(w) if w in self._search else None)
        self._search.append(w)
        w.start()

    def force_recognize(self) -> None:
        self._misses = 0
        self.worker.trigger()
        self.statusChanged.emit("正在重新识别…")

    def set_recognition_enabled(self, on: bool) -> None:
        self.recognition_enabled = on
        self.worker.enabled = on
        self.statusChanged.emit("识别已开启" if on else "识别已暂停")

    def reload_source(self, title: str, artist: str) -> None:
        if not self.song:
            return
        self.statusChanged.emit("正在重新获取歌词…")
        self._fetch_lyrics(title, artist, None, force=True)

    def restart_audio(self, device: str) -> None:
        self.cfg["device"] = device
        self.audio.stop()
        self.audio = AudioCapture(device, silence_db=float(self.cfg.get("silence_db")),
                                  silence_hold=float(self.cfg.get("silence_hold")),
                                  pause_db=float(self.cfg.get("pause_db", -74.0)))
        self.audio.playingChanged.connect(self._on_active)
        self.audio.activeChanged.connect(self.audioStateChanged.emit)
        self.audio.discontinuity.connect(self._on_break)
        self.audio.failed.connect(self.statusChanged)
        self.audio.start()
        self.worker.audio = self.audio
        self.playing = False
        self.anchor_mono = time.monotonic()
        self.statusChanged.emit(f"音频设备：{device or '默认扬声器'}")

    def toggle_play_pause(self) -> None:
        """手动暂停/恢复歌词计时（音频断流时也会自动冻结）。"""
        if self.playing:
            self.anchor_pos = self.position_raw()
            self.anchor_mono = time.monotonic()
            self.playing = False
        else:
            self.anchor_mono = time.monotonic()
            self.playing = True
        self.lyricsChanged.emit()

