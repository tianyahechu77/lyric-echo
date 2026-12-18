"""桌面悬浮歌词窗（无边框 / 置顶 / 半透明 / 可穿透鼠标）。

支持两种排版：
- 横排（默认）：一行行居中显示，当前行按时间进度从左往右填充高亮。
- 竖排：中文竖排，每句歌词一列、单字自上而下，列从右往左排（传统竖写）；
  窗口自动变成窄长条，并会按屏幕高度自动缩小字号，避免长句顶出屏幕。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QColor, QFont, QFontMetrics, QGuiApplication, QIcon,
                           QPainter, QPen, QPixmap)
from PySide6.QtWidgets import QMenu, QWidget

from .config import Config

PAD = 16

_MENU_ICONS: dict = {}


def menu_icons() -> Tuple[QIcon, QIcon]:
    """菜单勾选用图标表示：勾中=金色对勾，未勾中=等宽透明占位。

    这样所有菜单项文字都能对齐到同一列，也不会出现系统默认那种
    “白底上几乎看不见的小方框”。
    """
    if "on" in _MENU_ICONS:
        return _MENU_ICONS["on"], _MENU_ICONS["off"]
    size = 16
    on = QPixmap(size, size)
    on.fill(QColor(0, 0, 0, 0))
    p = QPainter(on)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor("#ffd76a"), 2.2))
    p.drawLine(3, 8, 6, 12)
    p.drawLine(6, 12, 13, 3)
    p.end()
    off = QPixmap(size, size)
    off.fill(QColor(0, 0, 0, 0))
    _MENU_ICONS["on"] = QIcon(on)
    _MENU_ICONS["off"] = QIcon(off)
    return _MENU_ICONS["on"], _MENU_ICONS["off"]



def _color(hexstr: str, alpha: int = 255) -> QColor:
    c = QColor(hexstr)
    if not c.isValid():
        c = QColor("#FFFFFF")
    c.setAlpha(alpha)
    return c


def _split_vertical(text: str, per_col: int) -> list:
    """把一行歌词按每列字数切段；优先在空格/标点处断开，避免把一个词劈两半。"""
    segs = []
    i = 0
    n = len(text)
    breaks = " ，,、。.！!？?…—-~"
    while i < n:
        end = min(n, i + per_col)
        if end < n:
            cut = -1
            for j in range(end - 1, i + 2, -1):
                if text[j] in breaks:
                    cut = j + 1
                    break
            if cut > i:
                end = cut
        seg = text[i:end]
        if segs:
            seg = seg.lstrip()
        if seg:
            segs.append(seg)
        i = end
    return segs or [text]


class OverlayWindow(QWidget):
    openPanel = Signal()
    editLyrics = Signal()
    visibilityRequested = Signal(bool)
    clickThroughChanged = Signal(bool)

    def __init__(self, engine, cfg: Config):
        super().__init__(None)
        self.engine = engine
        self.cfg = cfg
        self._drag_offset: Optional[QPoint] = None
        self._font_size = int(cfg.get("font_size"))
        self._lines = max(1, min(5, int(cfg.get("lines"))))
        self._vertical = bool(cfg.get("vertical"))
        self._title = ""
        self._artist = ""

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(33)

        self.engine.songChanged.connect(self._on_song)
        self.engine.lyricsChanged.connect(self._on_lyrics)
        self.engine.statusChanged.connect(lambda *_: self.update())

        # 先把窗口摆到上次的位置，才能判断它属于哪块屏（双屏扩展时不要被拉回主屏）
        geo = self.cfg.get(self._geom_key())
        if geo:
            x, y = int(geo[0]), int(geo[1])
            self.setGeometry(x, y, 240, 240)
        else:
            p0 = QGuiApplication.primaryScreen().availableGeometry()
            x, y = p0.center().x() - 120, int(p0.bottom() - 420)
            self.setGeometry(x, y, 240, 240)

        screen = self._screen().availableGeometry()
        if self._vertical:
            w, h = self._needed_size()
        else:
            w, h = min(1100, int(screen.width() * 0.72)), self._h_height()
        if not geo:
            x = screen.center().x() - w // 2
            y = int(screen.bottom() - h - screen.height() * 0.12)
        x = max(screen.left(), min(x, screen.right() - w))
        y = max(screen.top(), min(y, screen.bottom() - h))
        self.resize(w, h)
        self.move(x, y)

        # 上次所在的屏如果还在，按“离该屏左上角的相对偏移”搬回去。
        # 双屏扩展时窗口在负坐标屏上，任何按主屏算的夹取都会把它拽回主屏。
        try:
            want = self.cfg.get("overlay_screen")
            rel = self.cfg.get("overlay_screen_rel")
            if want and rel and len(rel) == 2:
                for scr in QGuiApplication.screens():
                    if scr.name() == want:
                        sg = scr.geometry()
                        nx, ny = int(sg.x() + int(rel[0])), int(sg.y() + int(rel[1]))
                        nx = max(sg.left(), min(nx, sg.right() - w))
                        ny = max(sg.top(), min(ny, sg.bottom() - h))
                        if (self.x(), self.y()) != (nx, ny):
                            self.move(nx, ny)
                        break
        except Exception:
            pass

        try:
            self._save_geometry()      # 记下“当前在哪块屏”，下次启动才有得恢复
        except Exception:
            pass

        self.set_click_through(bool(cfg.get("click_through")), announce=False)
        if cfg.get("overlay_visible"):
            self.show()

    # ---------------------------------------------------------------- 尺寸/布局
    def _geom_key(self) -> str:
        return "overlay_geometry_v" if self._vertical else "overlay_geometry"

    def _screen(self):
        """返回悬浮窗当前所在的那块屏（双屏扩展时绝不能拉回主屏）。

        只看中心点是不够的：窗口刚变宽/变高时中心可能临时落到别的屏（甚至屏外），
        这时 screenAt 返回 None，旧代码会退回 primaryScreen，于是窗口被拽回主屏。
        现在依次用中心点、左上角、上次所在的屏兜底。
        """
        scr = None
        try:
            geo = self.geometry()
            scr = QGuiApplication.screenAt(geo.center()) or QGuiApplication.screenAt(geo.topLeft())
        except Exception:
            scr = None
        if scr is None:
            scr = getattr(self, "_last_screen", None)
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        self._last_screen = scr
        return scr

    def _title_font(self, px: int | None = None) -> QFont:
        f = QFont(self.cfg.get("font_family"))
        f.setPixelSize(px or max(13, int(self._font_size * 0.42)))
        f.setWeight(QFont.Weight.Normal)
        return f

    def _title_height(self) -> int:
        if not self.cfg.get("show_title"):
            return 0
        return QFontMetrics(self._title_font()).height() + 6

    def _line_height(self) -> int:
        fm = QFontMetrics(self._lyric_font())
        return int(fm.height() * 1.28) + 4

    def _lyric_font(self, px: Optional[int] = None) -> QFont:
        f = QFont(self.cfg.get("font_family"))
        f.setPixelSize(px or self._font_size)
        f.setBold(bool(self.cfg.get("bold")))
        return f

    def _h_height(self) -> int:
        return PAD * 2 + self._title_height() + self._lines * self._line_height()

    def _visible_slice(self, lines, idx) -> tuple:
        """当前该显示哪几行：以当前行为中间，返回 [start, end)。"""
        n = self._lines
        total = len(lines)
        if total <= 0:
            return 0, 0
        start = 0 if idx < 0 else idx - n // 2
        start = max(0, min(start, max(0, total - n)))
        return start, min(total, start + n)

    def _v_rows(self, lines, idx) -> tuple:
        """竖排布局：返回 (size, adv, col_w, per_col, rows)，rows=[(行号, [列文本…]), …]。

        默认“一行 = 一列”（行数就是用户设的 1~5 行）；只有这一行在这个字号下实在
        竖不进屏幕（典型是英文整句），才把它折成第二列，绝不为了长句把字号无限缩小。
        """
        size, adv, col_w, per_col = self._v_metrics()
        start, end = self._visible_slice(lines, idx)
        rows = []
        for k in range(start, end):
            rows.append((k, _split_vertical(lines[k][1], per_col)))
        return size, adv, col_w, per_col, rows

    def _v_metrics(self) -> Tuple[int, int, int, int]:
        """竖排度量：(字号, 单字步进, 列宽, 每列最多字数)。

        字号先按“当前屏这几行最长的一句能不能竖着放下”来定，最小不低于用户的 0.55 倍；
        再长就交给 _split_vertical 折列，所以不会出现“唱一会儿行数自己变多”。
        """
        avail_h = self._screen().availableGeometry().height()
        max_h = max(140, int(avail_h * 0.94) - PAD * 2 - self._title_height() - 8)
        lines = self.engine.lines or []
        idx = self.engine.current_index() if lines else -1
        start, end = self._visible_slice(lines, idx) if lines else (0, 0)
        longest = max((len(lines[k][1]) for k in range(start, end)), default=0)
        if longest <= 0:
            longest = 8
        size = self._font_size
        floor = max(18, int(self._font_size * 0.55))
        while True:
            adv = max(size, int(size * 1.18))
            per_col = max(4, max_h // adv)
            if longest <= per_col or size <= floor:
                break
            size = max(floor, int(size * 0.92))
        col_w = adv + max(6, int(size * 0.30))
        return size, adv, col_w, per_col

    def _needed_size(self) -> Tuple[int, int]:
        if self._vertical:
            size, adv, col_w, per_col = self._v_metrics()
            lines = self.engine.lines or []
            if not lines:                      # 待机：只留一条窄条，别撑成一整根长柱
                h = PAD * 2 + self._title_height() + int(self._font_size * 1.6) * 2
                return max(160, int(col_w * 1.9)), int(h)
            idx = self.engine.current_index()
            _s, _a, _cw, _pc, rows = self._v_rows(lines, idx)
            cols = sum(len(segs) for _k, segs in rows) or 1
            longest_seg = max((len(seg) for _k, segs in rows for seg in segs), default=8)
            w = PAD * 2 + cols * col_w
            h = PAD * 2 + self._title_height() + min(per_col, longest_seg) * adv
            return max(120, int(w)), int(h)
        screen = self._screen().availableGeometry()
        return min(1100, int(screen.width() * 0.72)), self._h_height()


    def _needed_height(self) -> int:
        return self._needed_size()[1]

    def _apply_size(self) -> None:
        """尺寸变化时固定底边（横排）/底边与水平中心（竖排），避免长出屏幕。"""
        old = self.geometry()
        if self._vertical:
            w, h = self._needed_size()
            x = old.x()                        # 左上角不动：变宽只会向右长，不会飘去别的屏
            y = old.y() + old.height() - h
        else:
            w, h = old.width(), self._h_height()
            x, y = old.x(), old.y() + old.height() - h
        avail = self._screen().availableGeometry()
        x = max(avail.left(), min(x, avail.right() - w))
        y = max(avail.top(), min(y, avail.bottom() - h))
        self.resize(w, h)
        self.move(x, y)

    def _save_geometry(self) -> None:
        g = self.geometry()
        self.cfg[self._geom_key()] = [g.x(), g.y(), g.width(), g.height()]
        # 同时记住“用户把它放在哪块屏、离屏幕左上角多远”，重启/换歌才能回原位，
        # 而不是被算到主屏去（双屏扩展时最烦的就是自己跳回主屏）。
        try:
            scr = self._screen()
            if scr is not None:
                sg = scr.geometry()
                self.cfg["overlay_screen"] = scr.name()
                self.cfg["overlay_screen_rel"] = [g.x() - sg.x(), g.y() - sg.y()]
        except Exception:
            pass

    # ---------------------------------------------------------------- 属性
    def set_click_through(self, on: bool, announce: bool = True) -> None:
        self.cfg["click_through"] = bool(on)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, bool(on))
        self.show()
        if announce:
            self.clickThroughChanged.emit(bool(on))

    def toggle_click_through(self) -> None:
        self.set_click_through(not bool(self.cfg.get("click_through")))

    def toggle_visible(self) -> None:
        vis = not self.isVisible()
        self.cfg["overlay_visible"] = vis
        self.setVisible(vis)
        self.visibilityRequested.emit(vis)

    def set_lines(self, n: int) -> None:
        self._lines = max(1, min(5, int(n)))
        self.cfg["lines"] = self._lines
        self._apply_size()
        self.update()

    def set_font_size(self, px: int) -> None:
        self._font_size = max(14, min(120, int(px)))
        self.cfg["font_size"] = self._font_size
        self._apply_size()
        self.update()

    def set_vertical(self, on: bool) -> None:
        on = bool(on)
        self._save_geometry()
        self._vertical = on
        self.cfg["vertical"] = on
        geo = self.cfg.get(self._geom_key())
        if geo:
            x, y = int(geo[0]), int(geo[1])
            self.setGeometry(x, y, 240, 240)      # 先落位，好判断属于哪块屏
        screen = self._screen().availableGeometry()
        w, h = self._needed_size()
        if not geo:
            x = screen.center().x() - w // 2
            y = int(screen.bottom() - h - screen.height() * 0.12)
        x = max(screen.left(), min(x, screen.right() - w))
        y = max(screen.top(), min(y, screen.bottom() - h))
        self.resize(w, h)
        self.move(x, y)
        self._save_geometry()      # 记住竖排自己的位置，下次切回来原位
        self.update()

    def restyle(self) -> None:
        self._apply_size()
        self.update()

    # ---------------------------------------------------------------- 事件
    def _on_song(self, song) -> None:
        if song:
            self._title = song.get("display_title") or song.get("title") or ""
            self._artist = song.get("artist") or ""
        else:
            self._title = ""
            self._artist = ""
        self._apply_size()
        self.update()

    def _on_lyrics(self) -> None:
        if self._vertical:
            # 竖排窗口高度取决于最长一句：换歌后重新量一次
            self._apply_size()
        self.update()

    def _on_tick(self) -> None:
        if not self.isVisible():
            return
        # 有歌在放才重绘（省电），但 pause 状态需要至少画一次
        if self.engine.has_content():
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        rect = QRectF(self.rect())
        opacity = float(self.cfg.get("bg_opacity") or 0)
        if opacity > 0.01:
            alpha = int(255 * min(1.0, opacity))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(12, 14, 20, alpha))
            p.drawRoundedRect(rect.adjusted(1, 1, -1, -1),
                              float(self.cfg.get("bg_radius")), float(self.cfg.get("bg_radius")))

        song = self.engine.song
        y = PAD
        if self.cfg.get("show_title") and song:
            tf = self._title_font(max(11, min(int(self._font_size * 0.42), self.width() // 9)))
            p.setFont(tf)
            fm = QFontMetrics(tf)
            text = f"♪ {self._title}"
            if self._artist:
                text += f"  ·  {self._artist}"
            avail = self.width() - PAD * 2
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, avail)
            p.setPen(_color(self.cfg.get("base_color"), 175))
            p.drawText(QRectF(PAD, y, avail, fm.height()),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, text)
            y += fm.height() + 6

        lines = self.engine.lines
        if not lines:
            self._paint_idle(p)
            return

        pos = self.engine.position()
        idx = self.engine.current_index(pos)
        n = self._lines
        total = len(lines)
        start = 0 if idx < 0 else idx - n // 2
        start = max(0, min(start, max(0, total - n)))

        if self._vertical:
            self._paint_vertical(p, lines, idx, start, total, y)
        else:
            self._paint_horizontal(p, lines, idx, start, total, y)

    def _paint_horizontal(self, p: QPainter, lines, idx, start, total, y) -> None:
        n = self._lines
        line_h = self._line_height()
        accent = _color(self.cfg.get("accent_color"))
        base = _color(self.cfg.get("base_color"))
        pos = self.engine.position()

        # 同屏所有行共用一个字号：取“最长那行还能放下”的大小，避免长短句字号不一
        size = self._font_size
        avail = self.width() - 32
        fm0 = QFontMetrics(self._lyric_font(size))
        need = 0
        for k in range(start, min(total, start + n)):
            need = max(need, fm0.horizontalAdvance(lines[k][1]))
        if need > avail > 0:
            size = max(12, int(size * avail / need))

        for k in range(start, min(total, start + n)):
            t, text = lines[k]
            cy = y + (k - start) * line_h
            is_current = k == idx
            frac = None
            if is_current:
                if k + 1 < total:
                    span = max(0.25, lines[k + 1][0] - t)
                    frac = max(0.0, min(1.0, (pos - t) / span))
                else:
                    frac = 1.0
            if is_current:
                dim = QColor(accent)
                dim.setAlpha(150)
            elif k < idx:
                dim = QColor(base)
                dim.setAlpha(105)
            else:
                dim = QColor(base)
                dim.setAlpha(150)
            self._draw_line(p, text, cy, line_h, dim, accent if is_current else None, frac, size)

    def _paint_vertical(self, p: QPainter, lines, idx, start, total, y) -> None:
        size, adv, col_w, per_col, rows = self._v_rows(lines, idx)
        accent = _color(self.cfg.get("accent_color"))
        base = _color(self.cfg.get("base_color"))
        pos = self.engine.position()

        flat = []
        for k, segs in rows:
            a = 0
            for seg in segs:
                flat.append((k, seg, a))
                a += len(seg)
        total_w = len(flat) * col_w
        left = (self.width() - total_w) / 2.0
        band_h = self.height() - y - PAD

        for i, (k, text, a) in enumerate(flat):
            t, _full_text = lines[k]
            full = max(1, len(_full_text))
            hh = len(text) * adv
            # 同一行的各列共用一个顶部（垂直居中对齐），不同行各自居中
            ty = y + max(0.0, (band_h - hh) / 2.0)
            cx = left + total_w - (i + 1) * col_w + col_w / 2.0   # 第一列在最右
            is_current = k == idx
            frac = None
            if is_current:
                if k + 1 < total:
                    span = max(0.25, lines[k + 1][0] - t)
                    whole = max(0.0, min(1.0, (pos - t) / span))
                else:
                    whole = 1.0
                frac = max(0.0, min(1.0, (whole * full - a) / max(1, len(text))))
            if is_current:
                dim = QColor(accent)
                dim.setAlpha(150)
            elif k < idx:
                dim = QColor(base)
                dim.setAlpha(105)
            else:
                dim = QColor(base)
                dim.setAlpha(150)
            self._draw_column(p, text, cx, ty, size, adv, col_w,
                              dim, accent if is_current else None, frac)

    def _paint_idle(self, p: QPainter) -> None:
        f = self._lyric_font(max(15, min(self._font_size, max(15, self.width() // 12))))
        p.setFont(f)
        fm = QFontMetrics(f)
        f2 = self._title_font()
        fm2 = QFontMetrics(f2)
        song = self.engine.song
        if song:
            status = f"♪ {song.get('display_title') or song.get('title')} · 正在获取歌词…"
        elif not self.engine.recognition_enabled:
            status = "识别已暂停"
        else:
            status = "正在聆听系统声音…"
        avail = self.width() - 24
        status = fm.elidedText(status, Qt.TextElideMode.ElideRight, avail)
        hint = "Ctrl+Alt+H 隐藏 / 显示　Ctrl+Alt+L 鼠标穿透　双击托盘图标打开控制台"
        hint = fm2.elidedText(hint, Qt.TextElideMode.ElideRight, avail) if avail > 60 else ""
        block_h = fm.height() + (fm2.height() + 4 if hint else 0)
        top = max(6, (self.height() - block_h) / 2 - 4)
        p.setPen(_color(self.cfg.get("base_color"), 170))
        p.drawText(QRectF(12, top, avail, fm.height()),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, status)
        if hint:
            p.setFont(f2)
            p.setPen(_color(self.cfg.get("base_color"), 95))
            p.drawText(QRectF(12, top + fm.height() + 4, avail, fm2.height()),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, hint)

    def _draw_line(self, p: QPainter, text: str, y: int, line_h: int,
                   base_color: QColor, accent: Optional[QColor], frac: Optional[float],
                   size: Optional[int] = None) -> None:
        size = int(size or self._font_size)
        avail = self.width() - 32
        font = self._lyric_font(size)
        p.setFont(font)
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(text)
        if w > avail and w > 0:
            size = max(12, int(size * avail / w))
            font = self._lyric_font(size)
            p.setFont(font)
            fm = QFontMetrics(font)
            w = fm.horizontalAdvance(text)
        x = (self.width() - w) / 2
        baseline = y + line_h / 2 + fm.ascent() / 2 - 1

        # 阴影
        p.setPen(QColor(0, 0, 0, 190))
        p.drawText(QRectF(x + 1.5, baseline - fm.ascent() + 2, w + 4, fm.height() + 4),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        # 底色文字
        p.setPen(base_color)
        p.drawText(QRectF(x, baseline - fm.ascent(), w + 4, fm.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        # 逐行推进的高亮
        if accent is not None and frac is not None and frac > 0.005:
            clip_w = max(1.0, w * frac)
            p.save()
            p.setClipRect(QRectF(x, baseline - fm.ascent() - 2, clip_w, fm.height() + 4))
            p.setPen(accent)
            p.drawText(QRectF(x, baseline - fm.ascent(), w + 4, fm.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            p.restore()

    def _draw_column(self, p: QPainter, text: str, cx: float, top: float,
                     size: int, adv: int, col_w: int,
                     base_color: QColor, accent: Optional[QColor], frac: Optional[float]) -> None:
        """竖排单列：一个字一个字往下摞；高亮按时间比例从列顶往下填。"""
        font = self._lyric_font(size)
        p.setFont(font)
        fm = QFontMetrics(font)
        ascent = fm.ascent()
        pad_y = max(0.0, (adv - fm.height()) / 2.0)
        span_h = adv * max(1, len(text))

        def draw_all(pen: QColor, dx: float = 0.0, dy: float = 0.0) -> None:
            p.setPen(pen)
            for i, ch in enumerate(text):
                cw = fm.horizontalAdvance(ch)
                p.drawText(QRectF(cx - cw / 2 + dx, top + i * adv + pad_y + dy, cw + 2, fm.height()),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, ch)

        draw_all(QColor(0, 0, 0, 190), 1.5, 2.0)     # 阴影
        draw_all(base_color)                          # 底色
        if accent is not None and frac is not None and frac > 0.005:
            p.save()
            p.setClipRect(QRectF(cx - col_w / 2.0, top, col_w, span_h * frac))
            draw_all(accent)
            p.restore()

    # ---------------------------------------------------------------- 鼠标
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            self._save_geometry()
            event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.openPanel.emit()

    def wheelEvent(self, event) -> None:  # noqa: N802
        step = 2 if event.angleDelta().y() > 0 else -2
        self.set_font_size(self._font_size + step)
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        on_icon, off_icon = menu_icons()

        def mk(text: str, checked: bool | None = None) -> QAction:
            act = QAction(text, self)
            act.setIcon(on_icon if checked else off_icon)
            return act

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu{background:#1b1e26;color:#e8e8e8;border:1px solid #333;padding:4px;}"
            "QMenu::item{padding:7px 22px 7px 4px;background:transparent;color:#e8e8e8;}"
            "QMenu::item:selected{background:#2f3542;color:#ffd76a;}"
            "QMenu::separator{height:1px;background:#333;margin:5px 8px;}"
            "QMenu::indicator{width:0px;height:0px;}"
        )

        act_edit = mk("编辑 / 校准歌词")
        act_edit.triggered.connect(self.editLyrics.emit)
        menu.addAction(act_edit)

        act_panel = mk("打开控制台")
        act_panel.triggered.connect(self.openPanel.emit)
        menu.addAction(act_panel)

        act_rec = mk("重新识别当前歌曲")
        act_rec.triggered.connect(self.engine.force_recognize)
        menu.addAction(act_rec)

        menu.addSeparator()
        act_v = mk("竖排显示", self._vertical)
        act_v.triggered.connect(lambda: self.set_vertical(not self._vertical))
        menu.addAction(act_v)

        sub = menu.addMenu("显示行数")
        sub.setStyleSheet(menu.styleSheet())
        sub.setIcon(off_icon)
        for n in (1, 2, 3):
            act = mk(f"{n} 行", n == self._lines)
            act.triggered.connect(lambda _=False, k=n: self.set_lines(k))
            sub.addAction(act)

        menu.addSeparator()
        for label, delta in (("歌词延后 +0.2s", 0.2), ("歌词提前 -0.2s", -0.2),
                             ("歌词延后 +1.0s", 1.0), ("歌词提前 -1.0s", -1.0)):
            act = mk(label)
            act.triggered.connect(lambda _=False, d=delta: self.engine.nudge_offset(d))
            menu.addAction(act)
        act_zero = mk("偏移归零")
        act_zero.triggered.connect(self.engine.reset_offset)
        menu.addAction(act_zero)

        menu.addSeparator()
        act_ct = mk("鼠标穿透", bool(self.cfg.get("click_through")))
        act_ct.triggered.connect(lambda: self.set_click_through(not bool(self.cfg.get("click_through"))))
        menu.addAction(act_ct)

        act_hide = mk("隐藏悬浮窗")
        act_hide.triggered.connect(self.toggle_visible)
        menu.addAction(act_hide)

        menu.exec(event.globalPos())
