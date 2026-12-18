"""控制台：状态、当前歌词、歌词库、在线搜索、设置，以及歌词校准编辑器。"""
from __future__ import annotations

import os
import time
from typing import List, Optional

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import lyrics as lyr
from .config import Config
from .core import Engine
from .library import Library

QSS = """
QMainWindow, QDialog { background: #15171d; }
QWidget { color: #e6e8ee; font-family: "Microsoft YaHei UI"; font-size: 13px; }
QTabWidget::pane { border: 1px solid #2a2e38; border-radius: 8px; background: #181b22; }
QTabBar::tab { background: #1d2028; color: #9aa0ad; padding: 8px 18px; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 2px; }
QTabBar::tab:selected { background: #262b36; color: #ffc53d; }
QPushButton { background: #262b36; border: 1px solid #333a47; border-radius: 6px; padding: 7px 14px; }
QPushButton:hover { background: #303748; }
QPushButton:pressed { background: #3a4256; }
QPushButton:checked { background: #3d3320; border-color: #7a6224; color: #ffc53d; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QFontComboBox { background: #1f232c; border: 1px solid #323947; border-radius: 6px; padding: 5px 8px; }
QTableWidget { background: #161a21; alternate-background-color: #1b1f28; gridline-color: #2a2f3a; border: 1px solid #2a2e38; }
QHeaderView::section { background: #232833; border: none; padding: 6px; color: #b9c0cd; }
QTableWidget::item:selected { background: #3d3320; color: #ffd76a; }
QPlainTextEdit { background: #161a21; border: 1px solid #2a2e38; border-radius: 6px; }
QGroupBox { border: 1px solid #2a2e38; border-radius: 8px; margin-top: 12px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #8d95a5; }
QProgressBar { background: #1f232c; border: 1px solid #323947; border-radius: 4px; text-align: center; max-height: 8px; }
QProgressBar::chunk { background: #ffc53d; border-radius: 4px; }
QFrame#card { background: #1b1f27; border: 1px solid #2a2e38; border-radius: 10px; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QLabel#title { font-size: 21px; font-weight: 700; }
QLabel#artist { color: #9aa0ad; font-size: 13px; }
QLabel#status { color: #7fd18b; font-size: 12px; }
QLabel#meta { color: #6f7787; font-size: 11px; }
/* 菜单/下拉弹层：全局 QSS 里 QWidget{color} 会把字刷成浅色，而弹层默认是白底 —— 必须显式给底色 */
QMenu { background: #1b1e26; color: #e8e8ee; border: 1px solid #333a47; padding: 4px; }
QMenu::item { padding: 7px 22px 7px 4px; background: transparent; color: #e8e8ee; }
QMenu::item:selected { background: #2f3542; color: #ffd76a; }
QMenu::item:disabled { color: #6a7180; }
QMenu::separator { height: 1px; background: #333a47; margin: 5px 8px; }
QMenu::indicator { width: 0px; height: 0px; }
QMenu::indicator:checked { width: 0px; height: 0px; }
QMenuBar { background: #15171d; color: #e6e8ee; }
QMenuBar::item { background: transparent; color: #e6e8ee; padding: 5px 10px; }
QMenuBar::item:selected { background: #2f3542; }
QToolTip { background: #1b1e26; color: #e8e8ee; border: 1px solid #333a47; padding: 4px 6px; }
QComboBox QAbstractItemView, QFontComboBox QAbstractItemView { background: #1f232c; color: #e6e8ee; border: 1px solid #323947; selection-background-color: #3d3320; selection-color: #ffd76a; outline: none; }
QComboBox QAbstractItemView::item, QFontComboBox QAbstractItemView::item { padding: 4px 8px; color: #e6e8ee; }
QComboBox QAbstractItemView::item:selected, QFontComboBox QAbstractItemView::item:selected { background: #3d3320; color: #ffd76a; }
QComboBox QAbstractItemView::item:hover, QFontComboBox QAbstractItemView::item:hover { background: #2f3542; color: #ffd76a; }
QMessageBox { background: #15171d; }
QMessageBox QLabel { color: #e6e8ee; }
QCheckBox, QRadioButton { color: #e6e8ee; }
QScrollBar:vertical { background: #161a21; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #3a4256; border-radius: 5px; min-height: 26px; }
QScrollBar:horizontal { background: #161a21; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: #3a4256; border-radius: 5px; min-width: 26px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""


class LevelBar(QWidget):
    """细长的输入电平条（自绘，避免 QProgressBar 样式在不同平台表现不一）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(8)
        self._pct = 0.0

    def set_level(self, pct: float) -> None:
        pct = max(0.0, min(1.0, float(pct)))
        if abs(pct - self._pct) > 0.005:
            self._pct = pct
            self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1f232c"))
        p.drawRoundedRect(r, 4, 4)
        if self._pct > 0:
            p.setBrush(QColor("#4d7f5a") if self._pct < 0.6 else QColor("#ffc53d"))
            p.drawRoundedRect(QRectF(0, 0, max(3.0, r.width() * self._pct), r.height()), 4, 4)
        p.end()


def fmt_time(t: float) -> str:
    if t is None:
        return "--:--"
    t = max(0.0, float(t))
    return f"{int(t // 60):02d}:{t % 60:05.2f}"


def parse_time(s: str) -> Optional[float]:
    s = s.strip().replace("：", ":").replace(",", ".")
    try:
        if ":" in s:
            m, sec = s.split(":", 1)
            return int(m) * 60 + float(sec)
        return float(s)
    except Exception:
        return None


class ColorButton(QPushButton):
    def __init__(self, color: str, parent=None):
        super().__init__(parent)
        self._color = color
        self.setFixedWidth(90)
        self.clicked.connect(self._pick)
        self._refresh()

    def _refresh(self) -> None:
        self.setStyleSheet(
            f"QPushButton{{background:{self._color};color:#111;font-weight:600;border-radius:6px;padding:5px;}}"
        )
        self.setText(self._color.upper())

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self._color), self, "选择颜色")
        if c.isValid():
            self._color = c.name()
            self._refresh()

    def value(self) -> str:
        return self._color


# ==================================================================== 歌词编辑器
class LyricEditor(QDialog):
    def __init__(self, engine: Engine, lib: Library, song: dict, lines: List[tuple], cfg: Config, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.lib = lib
        self.cfg = cfg
        self.song = song
        self.lines = list(lines)
        self.setWindowTitle(f"编辑歌词 · {song.get('title', '')}")
        self.resize(760, 640)
        self.setStyleSheet(QSS)

        layout = QVBoxLayout(self)
        header = QLabel(f"{song.get('title', '')}  ·  {song.get('artist', '')}　共 {len(self.lines)} 行")
        header.setObjectName("artist")
        layout.addWidget(header)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # --- 行编辑 ---
        page = QWidget()
        v = QVBoxLayout(page)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["时间 (mm:ss.xx)", "歌词"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 130)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        v.addWidget(self.table, 1)

        row_btns = QHBoxLayout()
        for text, fn in (("＋ 插入行", self._insert), ("－ 删除行", self._remove),
                         ("↑ 上移", lambda: self._move(-1)), ("↓ 下移", lambda: self._move(1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row_btns.addWidget(b)
        row_btns.addStretch(1)
        v.addLayout(row_btns)

        self.capture_btn = QPushButton("⏱ 把当前播放时间写进选中行")
        self.capture_btn.setEnabled(self.engine.song is not None and self.engine.song.get("key") == song.get("key"))
        self.capture_btn.clicked.connect(self._capture_current)
        v.addWidget(self.capture_btn)

        self.align_btn = QPushButton("⇄ 让选中行从现在开始（只改整体偏移）")
        self.align_btn.setEnabled(self.capture_btn.isEnabled())
        self.align_btn.clicked.connect(self._align_current)
        v.addWidget(self.align_btn)

        self.tabs.addTab(page, "逐行校准")

        # --- 原文编辑 ---
        page2 = QWidget()
        v2 = QVBoxLayout(page2)
        self.raw = QPlainTextEdit()
        self.raw.setPlainText(lyr.build_lrc(self.lines, song.get("title", ""), song.get("artist", "")))
        v2.addWidget(self.raw, 1)
        hint = QLabel("直接编辑 LRC 原文，[mm:ss.xx] 为时间标签；改完点“应用文本”。")
        hint.setObjectName("meta")
        v2.addWidget(hint)
        b_apply = QPushButton("应用文本")
        b_apply.clicked.connect(self._apply_raw)
        v2.addWidget(b_apply, alignment=Qt.AlignmentFlag.AlignLeft)
        self.tabs.addTab(page2, "LRC 原文")

        # --- 底部 ---
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("整体偏移"))
        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-30.0, 30.0)
        self.offset_spin.setSingleStep(0.1)
        self.offset_spin.setDecimals(2)
        self.offset_spin.setSuffix(" s")
        self.offset_spin.setValue(float(song.get("offset_ms") or 0) / 1000.0)
        bottom.addWidget(self.offset_spin)
        b_offset = QPushButton("应用偏移")
        b_offset.clicked.connect(self._apply_offset)
        bottom.addWidget(b_offset)
        bottom.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Save).setText("保存到歌词库")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        bottom.addWidget(bb)
        layout.addLayout(bottom)

        self._fill_table()

    # ---------------------------------------------------------------- 表格
    def _fill_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.lines))
        for i, (t, s) in enumerate(self.lines):
            it_t = QTableWidgetItem(fmt_time(t))
            it_t.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_s = QTableWidgetItem(s)
            self.table.setItem(i, 0, it_t)
            self.table.setItem(i, 1, it_s)
        self.table.blockSignals(False)

    def _read_table(self) -> List[tuple]:
        rows = []
        for i in range(self.table.rowCount()):
            t_item = self.table.item(i, 0)
            s_item = self.table.item(i, 1)
            if not s_item or not s_item.text().strip():
                continue
            t = parse_time(t_item.text()) if t_item else None
            if t is None:
                t = 0.0
            rows.append((float(t), s_item.text().strip()))
        return rows

    def _selected(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _insert(self) -> None:
        idx = self._selected()
        if idx < 0:
            idx = self.table.rowCount() - 1
        lines = self._read_table()
        t = lines[idx][0] + 1.0 if 0 <= idx < len(lines) else (lines[-1][0] + 1.0 if lines else 0.0)
        lines.insert(idx + 1 if idx >= 0 else 0, (round(t, 2), "新歌词行"))
        self.lines = lines
        self._fill_table()
        self.table.selectRow(idx + 1 if idx >= 0 else 0)

    def _remove(self) -> None:
        idx = self._selected()
        if idx < 0:
            return
        lines = self._read_table()
        if 0 <= idx < len(lines):
            lines.pop(idx)
        self.lines = lines
        self._fill_table()

    def _move(self, step: int) -> None:
        idx = self._selected()
        lines = self._read_table()
        j = idx + step
        if idx < 0 or not (0 <= j < len(lines)):
            return
        lines[idx], lines[j] = lines[j], lines[idx]
        self.lines = lines
        self._fill_table()
        self.table.selectRow(j)

    def _capture_current(self) -> None:
        idx = self._selected()
        if idx < 0:
            QMessageBox.information(self, "提示", "先选中要校准的一行")
            return
        lines = self._read_table()
        if not (0 <= idx < len(lines)):
            return
        pos = round(self.engine.position(), 2)
        delta = pos - lines[idx][0]
        for i in range(idx, len(lines)):
            lines[i] = (max(0.0, round(lines[i][0] + delta, 2)), lines[i][1])
        self.lines = lines
        self._fill_table()
        self.table.selectRow(idx)
        self.engine.set_lines(lines)  # 立即生效，悬浮窗马上对齐
        self.engine.statusChanged.emit(f"第 {idx + 1} 行已校准到 {fmt_time(pos)}")

    def _align_current(self) -> None:
        idx = self._selected()
        if idx < 0:
            return
        self.engine.align_to_line(idx)
        self.offset_spin.setValue(self.engine.offset_s)
        self.accept()

    def _apply_raw(self) -> None:
        text = self.raw.toPlainText()
        lines = lyr.parse_lrc(text)
        if not lines:
            QMessageBox.warning(self, "解析失败", "没有解析到任何带 [mm:ss.xx] 的歌词行")
            return
        self.lines = lines
        self._fill_table()
        self.engine.set_lrc_text(text)
        self.engine.statusChanged.emit("已应用 LRC 原文")

    def _apply_offset(self) -> None:
        self.engine.nudge_offset(self.offset_spin.value() - self.engine.offset_s)

    def _save(self) -> None:
        lines = self._read_table()
        if not lines:
            QMessageBox.warning(self, "提示", "歌词为空")
            return
        self.lib.update_lrc(
            self.song["key"],
            lyr.build_lrc(lines, self.song.get("title", ""), self.song.get("artist", "")),
        )
        if self.engine.song and self.engine.song.get("key") == self.song["key"]:
            self.engine.lines = lines
            self.engine.lyricsChanged.emit()
        self.engine.libraryChanged.emit()
        self.accept()


# ==================================================================== 主控制台
class MainPanel(QMainWindow):
    overlayToggleRequested = Signal()
    clickThroughRequested = Signal(bool)

    def __init__(self, engine: Engine, lib: Library, cfg: Config, overlay=None):
        super().__init__()
        self.engine = engine
        self.lib = lib
        self.cfg = cfg
        self.overlay = overlay
        self.setWindowTitle("LyricEcho · 听音歌词")
        self.resize(900, 700)
        self.setStyleSheet(QSS)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # ---------- 状态卡
        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        self.lb_title = QLabel("等待音乐…")
        self.lb_title.setObjectName("title")
        self.lb_artist = QLabel("识别到歌曲后会自动加载歌词")
        self.lb_artist.setObjectName("artist")
        cl.addWidget(self.lb_title)
        cl.addWidget(self.lb_artist)

        row = QHBoxLayout()
        row.setSpacing(14)
        self.lb_pos = QLabel("00:00.00")
        self.lb_pos.setStyleSheet("font-family:Consolas;font-size:15px;color:#ffc53d;")
        row.addWidget(self.lb_pos)
        self.lb_offset = QLabel("偏移 +0.00s")
        self.lb_offset.setObjectName("meta")
        row.addWidget(self.lb_offset)
        self.lb_source = QLabel("")
        self.lb_source.setObjectName("meta")
        row.addWidget(self.lb_source, 1)
        cl.addLayout(row)

        self.lb_status = QLabel("")
        self.lb_status.setObjectName("status")
        cl.addWidget(self.lb_status)
        meter = QHBoxLayout()
        meter.setSpacing(8)
        cap = QLabel("输入电平")
        cap.setObjectName("meta")
        meter.addWidget(cap)
        self.vol = LevelBar()
        meter.addWidget(self.vol, 1)
        cl.addLayout(meter)
        root.addWidget(card)

        # ---------- 按钮排
        btns = QHBoxLayout()
        self.b_rec = QPushButton("重新识别")
        self.b_rec.clicked.connect(self.engine.force_recognize)
        btns.addWidget(self.b_rec)
        self.b_pause = QPushButton("暂停识别")
        self.b_pause.setCheckable(True)
        self.b_pause.toggled.connect(self._toggle_recognition)
        btns.addWidget(self.b_pause)
        self.b_edit = QPushButton("编辑 / 校准歌词")
        self.b_edit.clicked.connect(self._edit_current)
        btns.addWidget(self.b_edit)
        self.b_import = QPushButton("导入 LRC")
        self.b_import.clicked.connect(self._import)
        btns.addWidget(self.b_import)
        self.b_through = QPushButton("鼠标穿透")
        self.b_through.setCheckable(True)
        self.b_through.setChecked(bool(cfg.get("click_through")))
        self.b_through.toggled.connect(self.clickThroughRequested.emit)
        btns.addWidget(self.b_through)
        btns.addStretch(1)
        root.addLayout(btns)

        self.tabs = QTabWidget()
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        root.addWidget(self.tabs, 1)
        self._build_lyrics_tab()
        self._build_library_tab()
        self._build_search_tab()
        self._build_settings_tab()

        self.engine.songChanged.connect(self._on_song)
        self.engine.lyricsChanged.connect(self._refresh_lyrics)
        self.engine.statusChanged.connect(self.lb_status.setText)
        self.engine.libraryChanged.connect(self._refresh_library)
        self.engine.rateChanged.connect(self._on_rate)
        self.engine.audioStateChanged.connect(lambda _a: None)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(200)
        self._refresh_library()
        self._on_song(self.engine.song)

    # ---------------------------------------------------------------- 当前歌词
    def _build_lyrics_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        self.lyr_table = QTableWidget(0, 3)
        self.lyr_table.setHorizontalHeaderLabels(["#", "时间", "歌词"])
        for i in (0, 1):
            self.lyr_table.horizontalHeaderItem(i).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lyr_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.lyr_table.setColumnWidth(0, 46)
        self.lyr_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.lyr_table.setColumnWidth(1, 96)
        self.lyr_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.lyr_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lyr_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.lyr_table.setAlternatingRowColors(True)
        self.lyr_table.verticalHeader().setVisible(False)
        self.lyr_table.doubleClicked.connect(self._align_row)
        v.addWidget(self.lyr_table, 1)

        bar = QHBoxLayout()
        for text, delta in (("延后 0.2s", 0.2), ("提前 0.2s", -0.2), ("延后 1s", 1.0), ("提前 1s", -1.0)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, d=delta: self.engine.nudge_offset(d))
            bar.addWidget(b)
        b0 = QPushButton("偏移归零")
        b0.clicked.connect(self.engine.reset_offset)
        bar.addWidget(b0)
        b1 = QPushButton("双击某行 = 让该行从现在开始")
        b1.clicked.connect(lambda: self._align_row(self.lyr_table.currentIndex()))
        bar.addWidget(b1)
        bar.addStretch(1)
        v.addLayout(bar)

        row2 = QHBoxLayout()
        cap2 = QLabel("播放速度")
        cap2.setObjectName("meta")
        row2.addWidget(cap2)
        self.sp_rate = QDoubleSpinBox()
        self.sp_rate.setFixedWidth(96)
        self.sp_rate.setRange(0.80, 1.20)
        self.sp_rate.setDecimals(2)
        self.sp_rate.setSingleStep(0.01)
        self.sp_rate.setSuffix(" ×")
        self.sp_rate.setValue(float(getattr(self.engine, "rate", 1.0)))
        self.sp_rate.valueChanged.connect(self._apply_rate)
        row2.addWidget(self.sp_rate)
        b_auto = QPushButton("自动测速")
        b_auto.setToolTip("用最近两次识别结果算倍率（翻唱比原版快/慢时用）")
        b_auto.clicked.connect(self.engine.auto_rate)
        row2.addWidget(b_auto)
        b_one = QPushButton("回到 1.00×")
        b_one.clicked.connect(lambda: self.engine.set_rate(1.0))
        row2.addWidget(b_one)
        tip2 = QLabel("翻唱/变速版调它；Ctrl+Alt+Shift+↑/↓ = ±1%")
        tip2.setObjectName("meta")
        row2.addWidget(tip2, 1)
        v.addLayout(row2)
        self.tabs.addTab(page, "当前歌词")

    def _align_row(self, index) -> None:
        row = index.row() if hasattr(index, "row") else index
        if row >= 0:
            self.engine.align_to_line(row)
            self.lyr_table.selectRow(row)

    # ---------------------------------------------------------------- 歌词库
    def _build_library_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        bar = QHBoxLayout()
        self.lib_search = QLineEdit()
        self.lib_search.setPlaceholderText("搜索歌名 / 歌手…")
        self.lib_search.textChanged.connect(self._refresh_library)
        bar.addWidget(self.lib_search, 1)
        b_import = QPushButton("导入 LRC")
        b_import.clicked.connect(self._import)
        bar.addWidget(b_import)
        b_export = QPushButton("导出全部")
        b_export.clicked.connect(self._export_all)
        bar.addWidget(b_export)
        b_folder = QPushButton("打开歌词文件夹")
        b_folder.clicked.connect(self._open_folder)
        bar.addWidget(b_folder)
        v.addLayout(bar)

        self.lib_table = QTableWidget(0, 6)
        self.lib_table.setHorizontalHeaderLabels(["歌名", "歌手", "时长", "来源", "偏移", "更新"])
        self.lib_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.lib_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.lib_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lib_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.lib_table.setAlternatingRowColors(True)
        self.lib_table.verticalHeader().setVisible(False)
        self.lib_table.doubleClicked.connect(lambda _i: self._edit_library())
        v.addWidget(self.lib_table, 1)

        bar2 = QHBoxLayout()
        b_edit = QPushButton("编辑选中")
        b_edit.clicked.connect(self._edit_library)
        bar2.addWidget(b_edit)
        b_use = QPushButton("设为当前歌曲")
        b_use.clicked.connect(self._use_library)
        bar2.addWidget(b_use)
        b_del = QPushButton("删除")
        b_del.clicked.connect(self._delete_library)
        bar2.addWidget(b_del)
        bar2.addStretch(1)
        self.lib_count = QLabel("")
        self.lib_count.setObjectName("meta")
        bar2.addWidget(self.lib_count)
        v.addLayout(bar2)
        self.tabs.addTab(page, "歌词库")

    def _refresh_library(self) -> None:
        rows = self.lib.search(self.lib_search.text() if hasattr(self, "lib_search") else "")
        self.lib_table.setRowCount(len(rows))
        for i, s in enumerate(rows):
            self.lib_table.setItem(i, 0, QTableWidgetItem(s["title"]))
            self.lib_table.setItem(i, 1, QTableWidgetItem(s.get("artist") or ""))
            self.lib_table.setItem(i, 2, QTableWidgetItem(fmt_time(s.get("duration") or 0)))
            self.lib_table.setItem(i, 3, QTableWidgetItem((s.get("source") or "")[:28]))
            self.lib_table.setItem(i, 4, QTableWidgetItem(f"{(s.get('offset_ms') or 0) / 1000:+.2f}s"))
            self.lib_table.setItem(i, 5, QTableWidgetItem(time.strftime("%m-%d %H:%M", time.localtime(s.get("updated") or 0))))
            self.lib_table.item(i, 0).setData(Qt.ItemDataRole.UserRole, s["key"])
        self.lib_count.setText(f"共 {self.lib.count()} 首")

    def _selected_song(self) -> Optional[dict]:
        idx = self.lib_table.currentRow()
        if idx < 0:
            return None
        key = self.lib_table.item(idx, 0).data(Qt.ItemDataRole.UserRole)
        return self.lib.get(key)

    def _edit_library(self) -> None:
        song = self._selected_song()
        if not song:
            return
        lines = self.lib.lyrics_of(song)
        if not lines:
            QMessageBox.information(self, "提示", "这首歌还没有歌词，去“在线搜索”里找一份吧")
            return
        dlg = LyricEditor(self.engine, self.lib, song, lines, self.cfg, self)
        dlg.exec()
        self._refresh_library()

    def _edit_current(self) -> None:
        song = self.engine.song
        if not song:
            QMessageBox.information(self, "提示", "还没有识别到歌曲")
            return
        lines = self.engine.lines or self.lib.lyrics_of(song)
        dlg = LyricEditor(self.engine, self.lib, song, lines, self.cfg, self)
        dlg.exec()
        self._refresh_lyrics()

    def _use_library(self) -> None:
        song = self._selected_song()
        if not song:
            return
        self.engine.song = song
        self.engine.lines = self.lib.lyrics_of(song)
        self.engine.offset_s = (song.get("offset_ms") or 0) / 1000.0
        self.engine.anchor_pos = 0.0
        self.engine.anchor_mono = time.monotonic()
        self.engine.songChanged.emit(song)
        self.engine.lyricsChanged.emit()
        self.engine.statusChanged.emit("已手动切换到该歌曲的歌词（进度从 0 开始）")

    def _delete_library(self) -> None:
        song = self._selected_song()
        if not song:
            return
        if QMessageBox.question(self, "删除", f"删除《{song['title']}》的歌词记录？") == QMessageBox.StandardButton.Yes:
            self.lib.delete(song["key"])
            self._refresh_library()
            self.engine.libraryChanged.emit()

    def _export_all(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "导出到文件夹")
        if d:
            n = self.lib.export_all(d)
            QMessageBox.information(self, "完成", f"已导出 {n} 份 LRC 到 {d}")

    def _open_folder(self) -> None:
        os.startfile(str(self.lib.lyrics_dir))  # noqa: S606

    def _import(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "导入 LRC 歌词", "", "LRC 歌词 (*.lrc *.txt);;所有文件 (*)")
        for p in paths:
            self.engine.import_lrc(p)
        self._refresh_library()

    # ---------------------------------------------------------------- 在线搜索
    def _build_search_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        bar = QHBoxLayout()
        self.s_title = QLineEdit()
        self.s_title.setPlaceholderText("歌名")
        bar.addWidget(self.s_title, 2)
        self.s_artist = QLineEdit()
        self.s_artist.setPlaceholderText("歌手")
        bar.addWidget(self.s_artist, 2)
        self.s_source = QComboBox()
        self.s_source.addItems(["LRCLIB（推荐）", "网易云音乐"])
        bar.addWidget(self.s_source, 1)
        b = QPushButton("搜索")
        b.clicked.connect(self._do_search)
        bar.addWidget(b)
        b_cur = QPushButton("用当前歌曲名")
        b_cur.clicked.connect(self._fill_current)
        bar.addWidget(b_cur)
        v.addLayout(bar)

        self.s_table = QTableWidget(0, 5)
        self.s_table.setHorizontalHeaderLabels(["歌名", "歌手", "时长", "来源", "同步"])
        self.s_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.s_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.s_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.s_table.setAlternatingRowColors(True)
        self.s_table.verticalHeader().setVisible(False)
        self.s_table.doubleClicked.connect(lambda _i: self._use_result())
        v.addWidget(self.s_table, 1)

        bar2 = QHBoxLayout()
        b_use = QPushButton("使用选中结果")
        b_use.clicked.connect(self._use_result)
        bar2.addWidget(b_use)
        self.s_hint = QLabel("")
        self.s_hint.setObjectName("meta")
        bar2.addWidget(self.s_hint, 1)
        v.addLayout(bar2)
        self.tabs.addTab(page, "在线搜索")
        self._search_results: List[dict] = []

    def _fill_current(self) -> None:
        if self.engine.song:
            self.s_title.setText(self.engine.song.get("title") or "")
            self.s_artist.setText(self.engine.song.get("artist") or "")

    def _do_search(self) -> None:
        title = self.s_title.text().strip()
        artist = self.s_artist.text().strip()
        if not title:
            QMessageBox.information(self, "提示", "先输入歌名")
            return
        self.s_hint.setText("搜索中…")
        src = "netease" if self.s_source.currentIndex() == 1 else "lrclib"

        def cb(items):
            self._search_results = items or []
            self.s_table.setRowCount(len(self._search_results))
            for i, it in enumerate(self._search_results):
                self.s_table.setItem(i, 0, QTableWidgetItem(it.get("title") or ""))
                self.s_table.setItem(i, 1, QTableWidgetItem(it.get("artist") or ""))
                self.s_table.setItem(i, 2, QTableWidgetItem(fmt_time(it.get("duration") or 0)))
                self.s_table.setItem(i, 3, QTableWidgetItem(it.get("source") or ""))
                self.s_table.setItem(i, 4, QTableWidgetItem("有" if it.get("synced") else "无"))
            self.s_hint.setText(f"共 {len(self._search_results)} 条，双击可直接使用")
            if self.cfg.get("convert_zh"):
                for it in self._search_results:
                    it["lrc"] = lyr.to_simplified(it.get("lrc") or "")
                    it["lines"] = lyr.parse_lrc(it["lrc"])

        self.engine.search(title, artist, src, cb)

    def _use_result(self) -> None:
        idx = self.s_table.currentRow()
        if idx < 0 or idx >= len(self._search_results):
            return
        item = dict(self._search_results[idx])
        if not item.get("lines"):
            item["lines"] = lyr.parse_lrc(item.get("lrc") or "")
        title = item.get("title") or self.s_title.text().strip()
        artist = item.get("artist") or self.s_artist.text().strip()
        self.engine.use_result(item, title, artist)
        self.s_hint.setText("已写入歌词库")
        self._refresh_library()

    # ---------------------------------------------------------------- 设置
    def _build_settings_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)

        g1 = QGroupBox("音频与识别")
        f1 = QGridLayout(g1)
        f1.setHorizontalSpacing(12)
        f1.setVerticalSpacing(8)
        f1.addWidget(QLabel("监听设备（系统回环）"), 0, 0)
        self.cb_device = QComboBox()
        self.cb_device.setMaximumWidth(420)
        self.cb_device.addItem("默认扬声器")
        from .audio import list_loopback_devices
        for d in list_loopback_devices():
            self.cb_device.addItem(d)
        if self.cfg.get("device"):
            i = self.cb_device.findText(self.cfg.get("device"))
            if i >= 0:
                self.cb_device.setCurrentIndex(i)
        f1.addWidget(self.cb_device, 0, 1, 1, 3)
        b_dev = QPushButton("切换设备")
        b_dev.clicked.connect(self._change_device)
        f1.addWidget(b_dev, 0, 4)

        f1.addWidget(QLabel("未识别的重试间隔"), 1, 0)
        self.sp_interval = QSpinBox()
        self.sp_interval.setFixedWidth(100)
        self.sp_interval.setRange(3, 30)
        self.sp_interval.setSuffix(" s")
        self.sp_interval.setValue(int(self.cfg.get("detect_interval")))
        self.sp_interval.valueChanged.connect(self._apply_detect)
        f1.addWidget(self.sp_interval, 1, 1)

        f1.addWidget(QLabel("已识别的复核间隔"), 1, 2)
        self.sp_verify = QSpinBox()
        self.sp_verify.setFixedWidth(100)
        self.sp_verify.setRange(5, 60)
        self.sp_verify.setSuffix(" s")
        self.sp_verify.setValue(int(self.cfg.get("verify_interval")))
        self.sp_verify.valueChanged.connect(self._apply_verify)
        f1.addWidget(self.sp_verify, 1, 3)

        f1.addWidget(QLabel("静音判定阈值"), 2, 0)
        self.sp_silence = QDoubleSpinBox()
        self.sp_silence.setFixedWidth(120)
        self.sp_silence.setRange(-90, -10)
        self.sp_silence.setSuffix(" dB")
        self.sp_silence.setValue(float(self.cfg.get("silence_db")))
        self.sp_silence.valueChanged.connect(lambda v: self.cfg.update(silence_db=float(v)))
        f1.addWidget(self.sp_silence, 2, 1)

        self.chk_zh = QCheckBox("繁体歌词转简体")
        self.chk_zh.setChecked(bool(self.cfg.get("convert_zh")))
        self.chk_zh.toggled.connect(lambda on: self.cfg.update(convert_zh=bool(on)))
        f1.addWidget(self.chk_zh, 3, 0, 1, 2)

        self.chk_ncm = QCheckBox("歌词优先网易云（默认 LRCLIB）")
        self.chk_ncm.setChecked(bool(self.cfg.get("prefer_netease")))
        self.chk_ncm.toggled.connect(lambda on: self.cfg.update(prefer_netease=bool(on)))
        f1.addWidget(self.chk_ncm, 3, 2, 1, 2)
        v.addWidget(g1)

        g2 = QGroupBox("悬浮窗")
        f2 = QGridLayout(g2)
        f2.setHorizontalSpacing(12)
        f2.setVerticalSpacing(8)
        f2.addWidget(QLabel("显示行数"), 0, 0)
        self.cb_lines = QComboBox()
        self.cb_lines.setFixedWidth(110)
        self.cb_lines.addItems(["1 行", "2 行", "3 行"])
        self.cb_lines.setCurrentIndex({1: 0, 2: 1, 3: 2}.get(int(self.cfg.get("lines")), 2))
        self.cb_lines.currentIndexChanged.connect(self._apply_lines)
        f2.addWidget(self.cb_lines, 0, 1)

        self.chk_vertical = QCheckBox("竖排显示（中文竖写）")
        self.chk_vertical.setChecked(bool(self.cfg.get("vertical")))
        self.chk_vertical.toggled.connect(self._apply_vertical)
        f2.addWidget(self.chk_vertical, 0, 2, 1, 2)

        f2.addWidget(QLabel("字号"), 1, 0)
        self.sp_font = QSpinBox()
        self.sp_font.setFixedWidth(90)
        self.sp_font.setRange(16, 90)
        self.sp_font.setValue(int(self.cfg.get("font_size")))
        self.sp_font.valueChanged.connect(self._apply_font_size)
        f2.addWidget(self.sp_font, 1, 1)

        f2.addWidget(QLabel("字体"), 2, 0)
        self.cb_font = QFontComboBox()
        self.cb_font.setMaximumWidth(320)
        self.cb_font.setCurrentFont(QFont(self.cfg.get("font_family")))
        self.cb_font.currentFontChanged.connect(self._apply_font_family)
        f2.addWidget(self.cb_font, 2, 1, 1, 3)

        f2.addWidget(QLabel("主色"), 3, 0)
        self.btn_base = ColorButton(self.cfg.get("base_color"))
        self.btn_base.clicked.connect(lambda: self._apply_color("base_color", self.btn_base.value()))
        f2.addWidget(self.btn_base, 3, 1)

        f2.addWidget(QLabel("高亮色"), 3, 2)
        self.btn_accent = ColorButton(self.cfg.get("accent_color"))
        self.btn_accent.clicked.connect(lambda: self._apply_color("accent_color", self.btn_accent.value()))
        f2.addWidget(self.btn_accent, 3, 3)

        f2.addWidget(QLabel("背景不透明度"), 4, 0)
        self.sp_bg = QDoubleSpinBox()
        self.sp_bg.setFixedWidth(90)
        self.sp_bg.setRange(0, 1)
        self.sp_bg.setSingleStep(0.05)
        self.sp_bg.setValue(float(self.cfg.get("bg_opacity")))
        self.sp_bg.valueChanged.connect(self._apply_bg)
        f2.addWidget(self.sp_bg, 4, 1)

        self.chk_title = QCheckBox("显示歌名")
        self.chk_title.setChecked(bool(self.cfg.get("show_title")))
        self.chk_title.toggled.connect(self._apply_title)
        f2.addWidget(self.chk_title, 4, 2, 1, 2)

        self.chk_through = QCheckBox("鼠标穿透（悬浮窗不挡点击）")
        self.chk_through.setChecked(bool(self.cfg.get("click_through")))
        self.chk_through.toggled.connect(self._apply_through)
        f2.addWidget(self.chk_through, 5, 0, 1, 4)
        v.addWidget(g2)

        g3 = QGroupBox("快捷键")
        f3 = QVBoxLayout(g3)
        f3.addWidget(QLabel("Ctrl+Alt+← / →　歌词提前 / 延后 0.2 秒"))
        f3.addWidget(QLabel("Ctrl+Alt+Shift+← / →　歌词提前 / 延后 1 秒"))
        f3.addWidget(QLabel("Ctrl+Alt+L　鼠标穿透开关"))
        f3.addWidget(QLabel("Ctrl+Alt+H　显示 / 隐藏悬浮窗"))
        f3.addWidget(QLabel("Ctrl+Alt+S　把“当前歌词行”锚定到此刻"))
        f3.addWidget(QLabel("Ctrl+Alt+↑ / ↓　字号增大 / 减小"))
        v.addWidget(g3)

        row = QHBoxLayout()
        b_data = QPushButton("打开数据目录")
        b_data.clicked.connect(lambda: os.startfile(str(self.lib.dir)))  # noqa: S606
        row.addWidget(b_data)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, "设置")

    # ---------------------------------------------------------------- 应用设置
    def _apply_detect(self, v) -> None:
        self.cfg["detect_interval"] = int(v)
        self.engine.detect_interval = int(v)
        if not self.engine.song:
            self.engine.worker.set_interval(int(v))

    def _apply_rate(self, v) -> None:
        self.engine.set_rate(float(v))

    def _on_rate(self, r) -> None:
        if hasattr(self, "sp_rate"):
            self.sp_rate.blockSignals(True)
            self.sp_rate.setValue(min(1.20, max(0.80, float(r))))
            self.sp_rate.blockSignals(False)

    def _apply_verify(self, v) -> None:
        self.cfg["verify_interval"] = int(v)
        self.engine.verify_interval = int(v)
        if self.engine.song:
            self.engine.worker.set_interval(int(v))

    def _apply_lines(self, idx) -> None:
        n = [1, 2, 3][idx]
        self.cfg["lines"] = n
        if self.overlay:
            self.overlay.set_lines(n)

    def _apply_vertical(self, on) -> None:
        self.cfg["vertical"] = bool(on)
        if self.overlay:
            self.overlay.set_vertical(bool(on))

    def _apply_font_size(self, v) -> None:
        if self.overlay:
            self.overlay.set_font_size(int(v))

    def _apply_font_family(self, font) -> None:
        self.cfg["font_family"] = font.family()
        if self.overlay:
            self.overlay.restyle()

    def _apply_color(self, key, value) -> None:
        self.cfg[key] = value
        if self.overlay:
            self.overlay.restyle()

    def _apply_bg(self, v) -> None:
        self.cfg["bg_opacity"] = float(v)
        if self.overlay:
            self.overlay.update()

    def _apply_title(self, on) -> None:
        self.cfg["show_title"] = bool(on)
        if self.overlay:
            self.overlay.restyle()

    def _apply_through(self, on) -> None:
        self.b_through.setChecked(bool(on))
        if self.overlay:
            self.overlay.set_click_through(bool(on), announce=False)

    def _change_device(self) -> None:
        name = "" if self.cb_device.currentIndex() == 0 else self.cb_device.currentText()
        self.engine.restart_audio(name)

    # ---------------------------------------------------------------- 刷新
    def _on_song(self, song) -> None:
        if song:
            self.lb_title.setText(song.get("display_title") or song.get("title") or "")
            artist = song.get("artist") or ""
            album = song.get("album") or ""
            self.lb_artist.setText(" · ".join(x for x in (artist, album) if x))
            self.lb_source.setText(song.get("source") or "")
        else:
            self.lb_title.setText("等待音乐…")
            self.lb_artist.setText("识别到歌曲后会自动加载歌词")
            self.lb_source.setText("")
        self._refresh_lyrics()

    def _refresh_lyrics(self) -> None:
        lines = self.engine.lines
        self.lyr_table.setRowCount(len(lines))
        for i, (t, s) in enumerate(lines):
            it0 = QTableWidgetItem(str(i + 1))
            it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it1 = QTableWidgetItem(fmt_time(t))
            it1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it2 = QTableWidgetItem(s)
            for j, it in enumerate((it0, it1, it2)):
                it.setData(Qt.ItemDataRole.UserRole, i)
                self.lyr_table.setItem(i, j, it)
        if self.engine.song:
            self.lb_offset.setText(f"偏移 {(self.engine.offset_s):+.2f}s")

    def _tick(self) -> None:
        if self.engine.song:
            self.lb_pos.setText(fmt_time(self.engine.position()))
            self.lb_offset.setText(f"偏移 {self.engine.offset_s:+.2f}s")
        level = self.engine.audio.level
        self.vol.set_level((level + 60) / 55)
        idx = self.engine.current_index()
        if idx >= 0 and idx < self.lyr_table.rowCount() and not self.lyr_table.hasFocus():
            if self.lyr_table.currentRow() != idx:
                self.lyr_table.selectRow(idx)
            if self.isVisible() and self.tabs.currentIndex() == 0:
                self.lyr_table.scrollToItem(self.lyr_table.item(idx, 1))

    def _toggle_recognition(self, on: bool) -> None:
        self.engine.set_recognition_enabled(not on)
        self.b_pause.setText("恢复识别" if on else "暂停识别")

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.hide()


