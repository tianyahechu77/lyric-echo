"""LyricEcho 入口：悬浮歌词 + 系统声音识别 + 本地歌词库 + 实时校准。"""
from __future__ import annotations

import logging
import os
import socket
import sys
import traceback

# pythonw 启动时没有控制台，sys.stderr 为 None。这时把 stdout/stderr 接到日志文件，
# 保证任何 import/启动期崩溃都留痕（否则双击图标后什么都没发生，无从排查）。
if sys.stderr is None:
    import os

    _err_path = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                             "LyricEcho", "launch_err.log")
    try:
        os.makedirs(os.path.dirname(_err_path), exist_ok=True)
        _err_file = open(_err_path, "a", encoding="utf-8", buffering=1)
        sys.stderr = _err_file
        sys.stdout = _err_file
    except OSError:
        pass

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from lyric_echo.config import APP_NAME, APP_TITLE, Config, data_dir, log_path
from lyric_echo.core import Engine
from lyric_echo.hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    VK_DOWN,
    VK_H,
    VK_L,
    VK_LEFT,
    VK_RIGHT,
    VK_S,
    VK_UP,
    Hotkeys,
)
from lyric_echo.library import Library
from lyric_echo.overlay import OverlayWindow, menu_icons
from lyric_echo.panel import MainPanel, QSS


HOTKEYS = {
    1: (MOD_CONTROL | MOD_ALT, VK_LEFT),
    2: (MOD_CONTROL | MOD_ALT, VK_RIGHT),
    3: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_LEFT),
    4: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_RIGHT),
    5: (MOD_CONTROL | MOD_ALT, VK_L),
    6: (MOD_CONTROL | MOD_ALT, VK_H),
    7: (MOD_CONTROL | MOD_ALT, VK_S),
    8: (MOD_CONTROL | MOD_ALT, VK_UP),
    9: (MOD_CONTROL | MOD_ALT, VK_DOWN),
    10: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_UP),
    11: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_DOWN),
}


def make_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1b1f27"))
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setBrush(QColor("#FFC53D"))
    for i, h in enumerate((26, 38, 20)):
        p.drawRoundedRect(14 + i * 13, 32 - h // 2, 7, h, 3, 3)
    p.end()
    return QIcon(pm)


# 单实例锁：用本机回环端口，进程意外退出时端口由系统自动释放，
# 不会像文件锁那样留下“僵尸锁”把下一次启动挡在门外。
INSTANCE_PORT = 47654
_instance_sock: socket.socket | None = None


def acquire_instance() -> bool:
    global _instance_sock
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", INSTANCE_PORT))
        s.listen(1)
    except OSError:
        s.close()
        return False
    _instance_sock = s
    return True


def apply_dark_palette(app: QApplication) -> None:
    """给原生控件（下拉弹层的高亮行、消息框、滚动条等）也套上深色，
    否则 QSS 只管文字颜色，系统仍会画白底/亮蓝高亮。"""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#15171d"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#e6e8ee"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#161a21"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#1b1f28"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#e6e8ee"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#262b36"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#e6e8ee"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1b1e26"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#e8e8ee"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#3d3320"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffd76a"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#6a7180"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#6a7180"))
    app.setPalette(pal)


def start_selfcheck():
    """随程序启动后台自检/看门狗（单实例，自检自己会去重）。
    它只做记录，不改程序行为；程序正常退出时写标记，自检看到就收工。"""
    import os
    import subprocess

    root = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(root, "tools", "selfcheck.py")
    if not os.path.exists(script):
        return None
    exe = sys.executable or ""
    pyw = exe.replace("python.exe", "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = exe
    flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW：不弹黑框
    try:
        proc = subprocess.Popen(
            [pyw, script, "--app-pid", str(os.getpid()), "--restart"],
            cwd=root,
            creationflags=flags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        logging.info("自检已随程序启动（PID %s）", proc.pid)
        return proc
    except Exception:
        logging.warning("自检启动失败", exc_info=True)
        return None


def mark_clean_exit():
    """正常退出标记：自检据此判断“是该收工了”，而不是“程序崩了”。"""
    import os
    import time

    try:
        root = os.path.dirname(os.path.abspath(__file__))
        d = os.path.join(root, "selfcheck")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, ".app_quit"), "w", encoding="utf-8") as f:
            f.write(f"{time.time():.0f}\n")
    except OSError:
        pass


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    apply_dark_palette(app)
    app.setStyleSheet(QSS)
    app.setWindowIcon(make_icon())

    cfg = Config()
    lib = Library()

    if not acquire_instance():
        QMessageBox.information(None, APP_TITLE, "LyricEcho 已经在运行了（可在右下角托盘图标里打开控制台）。")
        return 0
    try:
        (data_dir() / "app.lock").unlink()  # 清掉旧版本留下的文件锁
    except OSError:
        pass

    logging.basicConfig(
        filename=str(log_path()),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )

    def hook(exc_type, exc, tb):
        logging.error("未捕获异常\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = hook

    # 底层 C 代码崩溃（典型：WASAPI 回环 AUDIOSES.DLL 访问违例）不会走 excepthook，
    # 连 stderr 都留不下。faulthandler 至少能把崩溃瞬间的线程栈写进文件。
    try:
        import faulthandler

        _fh_path = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                                "LyricEcho", "crash_fault.log")
        os.makedirs(os.path.dirname(_fh_path), exist_ok=True)
        faulthandler.enable(open(_fh_path, "a", buffering=1))
        logging.info("faulthandler 已开启：%s", _fh_path)
    except Exception:
        pass

    # 清掉上一次的“正常退出”标记，再拉起自检（自检内部保证单实例）
    try:
        os.remove(os.path.join(os.path.dirname(os.path.abspath(__file__)), "selfcheck", ".app_quit"))
    except OSError:
        pass
    sc_proc = start_selfcheck()

    engine = Engine(cfg, lib)
    overlay = OverlayWindow(engine, cfg)
    panel = MainPanel(engine, lib, cfg, overlay)

    def show_panel():
        panel.show()
        panel.setWindowState(panel.windowState() & ~Qt.WindowState.WindowMinimized)
        panel.raise_()
        panel.activateWindow()

    overlay.openPanel.connect(show_panel)
    overlay.editLyrics.connect(panel._edit_current)

    def refresh_menu():
        """托盘菜单勾选状态用金色对勾图标表示（系统小方块在深色底上几乎看不见）。"""
        try:
            on_icon, off_icon = menu_icons()
            act_show.setIcon(on_icon if overlay.isVisible() else off_icon)
            act_through.setIcon(on_icon if cfg.get("click_through") else off_icon)
        except (NameError, AttributeError):
            pass    # 托盘菜单还没建好（启动早期）

    def set_through(on: bool):
        overlay.set_click_through(bool(on), announce=False)
        if panel.b_through.isChecked() != bool(on):
            panel.b_through.blockSignals(True)
            panel.b_through.setChecked(bool(on))
            panel.b_through.blockSignals(False)
        panel.chk_through.blockSignals(True)
        panel.chk_through.setChecked(bool(on))
        panel.chk_through.blockSignals(False)
        refresh_menu()

    panel.clickThroughRequested.connect(set_through)
    overlay.clickThroughChanged.connect(lambda on: set_through(on))

    def on_hotkey(hid: int):
        if hid == 1:
            engine.nudge_offset(-0.2)
        elif hid == 2:
            engine.nudge_offset(0.2)
        elif hid == 3:
            engine.nudge_offset(-1.0)
        elif hid == 4:
            engine.nudge_offset(1.0)
        elif hid == 5:
            set_through(not bool(cfg.get("click_through")))
        elif hid == 6:
            overlay.toggle_visible()
        elif hid == 7:
            idx = engine.current_index()
            if idx >= 0:
                engine.align_to_line(idx)
                engine.statusChanged.emit(f"已把第 {idx + 1} 行锚定到当前时刻")
        elif hid == 8:
            overlay.set_font_size(overlay._font_size + 2)
            panel.sp_font.setValue(overlay._font_size)
        elif hid == 9:
            overlay.set_font_size(overlay._font_size - 2)
            panel.sp_font.setValue(overlay._font_size)
        elif hid == 10:
            engine.nudge_rate(0.01)
        elif hid == 11:
            engine.nudge_rate(-0.01)

    hotkeys = Hotkeys(app, HOTKEYS, on_hotkey)

    # ---------------------------------------------------------------- 托盘
    tray = QSystemTrayIcon(make_icon(), app)
    tray.setToolTip(APP_TITLE)
    menu = QMenu()
    _on_icon, _off_icon = menu_icons()

    def tray_act(text: str) -> QAction:
        a = QAction(text, menu)
        a.setIcon(_off_icon)     # 留出等宽图标位，所有菜单项文字对齐
        return a

    act_panel = tray_act("打开控制台")
    act_panel.triggered.connect(show_panel)
    menu.addAction(act_panel)

    act_show = tray_act("显示悬浮歌词")
    act_show.triggered.connect(overlay.toggle_visible)   # 状态由 visibilityRequested → refresh_menu 同步
    menu.addAction(act_show)

    act_through = tray_act("鼠标穿透")
    act_through.triggered.connect(lambda: set_through(not bool(cfg.get("click_through"))))
    menu.addAction(act_through)

    act_rec = tray_act("重新识别")
    act_rec.triggered.connect(engine.force_recognize)
    menu.addAction(act_rec)

    menu.addSeparator()

    def quit_app():
        try:
            engine.shutdown()
        finally:
            hotkeys.release()
            tray.hide()
            mark_clean_exit()
            app.quit()

    act_quit = tray_act("退出")
    act_quit.triggered.connect(quit_app)
    menu.addAction(act_quit)

    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: show_panel() if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
    tray.show()
    refresh_menu()
    overlay.visibilityRequested.connect(lambda _v: refresh_menu())

    if hotkeys.failed_ids:
        logging.warning("部分全局热键注册失败：%s", hotkeys.failed_ids)

    engine.start()
    overlay.show()
    overlay.raise_()

    if not cfg.get("overlay_visible"):
        overlay.setVisible(False)

    tray.showMessage(APP_TITLE, "已在后台聆听系统声音。双击托盘图标可打开控制台。", make_icon(), 4000)
    if not cfg.get("first_run_done"):
        cfg["first_run_done"] = True
        show_panel()

    try:
        return app.exec()
    finally:
        hotkeys.release()
        mark_clean_exit()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        try:
            with open(log_path(), "a", encoding="utf-8") as f:
                f.write("\n启动失败\n" + traceback.format_exc())
        except Exception:
            pass
        raise


