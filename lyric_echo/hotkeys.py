"""全局热键（Win32 RegisterHotKey + Qt 原生事件过滤）。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_UP = 0x26
VK_DOWN = 0x28
VK_L = 0x4C
VK_H = 0x48
VK_S = 0x53


class _Filter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        try:
            et = bytes(eventType)
            if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    self.callback(int(msg.wParam))
                    return True, 0
        except Exception:
            pass
        return False, 0


class Hotkeys:
    def __init__(self, app, mapping: Dict[int, Tuple[int, int]], callback):
        """mapping: {hotkey_id: (modifiers, virtual_key)}"""
        self.app = app
        self.mapping = mapping
        self.callback = callback
        self._registered: Dict[int, bool] = {}
        self._filter = _Filter(self._on_hotkey)
        app.installNativeEventFilter(self._filter)
        self._register_all()

    def _register_all(self) -> None:
        user32 = ctypes.windll.user32
        for hid, (mods, vk) in self.mapping.items():
            ok = bool(user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk))
            self._registered[hid] = ok

    def _on_hotkey(self, hid: int) -> None:
        try:
            self.callback(hid)
        except Exception:
            pass

    @property
    def failed_ids(self) -> list:
        return [k for k, v in self._registered.items() if not v]

    def release(self) -> None:
        user32 = ctypes.windll.user32
        for hid in self.mapping:
            if self._registered.get(hid):
                user32.UnregisterHotKey(None, hid)
        try:
            self.app.removeNativeEventFilter(self._filter)
        except Exception:
            pass
