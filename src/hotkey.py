# -*- coding: utf-8 -*-
"""快捷键监听：支持聚焦防误触模式（默认）与可选系统级全局热键模式。

键位约定：
- Space ：开始 / 暂停自动钓鱼
- F9    ：开关 OpenCV 实时调试画窗
- F10   ：抓拍当前模拟器画面（原图 + 调试叠框图）
- Esc   ：安全退出
"""
from __future__ import annotations

import ctypes
import os
import time

if os.name == 'nt':
    import msvcrt
else:
    msvcrt = None  # type: ignore[assignment]

VK_SPACE = 0x20
VK_ESCAPE = 0x1B
VK_F9 = 0x78
VK_F10 = 0x79

# Windows OpenCV waitKeyEx 常见 F9 / F10 码值
CV_F9_CODES = {0x780000, 7340032, 65478}
CV_F10_CODES = {0x790000, 7405568, 65479}


class HotkeyPoller:
    """无阻塞快捷键轮询器，返回标准化动作名：'toggle' / 'menu' / 'debug' / 'shot' / 'quit'。"""

    DEBOUNCE_SEC = 0.22

    def __init__(self, global_mode: bool = False, allow_debug: bool = True):
        self.global_mode = bool(global_mode) and (os.name == 'nt')
        self.allow_debug = bool(allow_debug)
        self._prev_down: dict[int, bool] = {}
        self._last_fire: dict[str, float] = {}
        self._user32 = ctypes.windll.user32 if self.global_mode else None

    def flush_console_input(self) -> None:
        """清空控制台残留按键缓冲，避免菜单输入与热键互相串扰。"""
        if msvcrt is not None:
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ('\x00', '\xe0') and msvcrt.kbhit():
                    msvcrt.getwch()
        self._prev_down.clear()

    def _allow(self, action: str) -> bool:
        now = time.perf_counter()
        if (now - self._last_fire.get(action, 0.0)) < self.DEBOUNCE_SEC:
            return False
        self._last_fire[action] = now
        return True

    def _poll_global(self) -> list[str]:
        if not self.global_mode or self._user32 is None:
            return []
        actions: list[str] = []
        mapping: list[tuple[int, str]] = [
            (VK_SPACE, 'toggle'),
            (VK_ESCAPE, 'quit'),
        ]
        if self.allow_debug:
            mapping.extend([(VK_F9, 'debug'), (VK_F10, 'shot')])
        for vk, action in mapping:
            down = bool(self._user32.GetAsyncKeyState(vk) & 0x8000)
            was = self._prev_down.get(vk, False)
            self._prev_down[vk] = down
            if down and not was and self._allow(action):
                actions.append(action)
        return actions

    def _poll_console(self, menu_only: bool = False) -> list[str]:
        if msvcrt is None:
            return []
        actions: list[str] = []
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ('\x00', '\xe0'):
                code = msvcrt.getwch() if msvcrt.kbhit() else ''
                if not menu_only and self.allow_debug:
                    if code == '\x43' and self._allow('debug'):       # F9
                        actions.append('debug')
                    elif code == '\x44' and self._allow('shot'):      # F10
                        actions.append('shot')
            elif ch in ('m', 'M') and self._allow('menu'):
                actions.append('menu')
            elif not menu_only:
                if ch == ' ' and self._allow('toggle'):
                    actions.append('toggle')
                elif ch in ('\x1b', 'q', 'Q') and self._allow('quit'):
                    actions.append('quit')
                elif self.allow_debug and ch in ('d', 'D') and self._allow('debug'):
                    actions.append('debug')
                elif self.allow_debug and ch in ('s', 'S') and self._allow('shot'):
                    actions.append('shot')
        return actions

    def decode_cv_key(self, key_code: int) -> str | None:
        if key_code <= 0:
            return None
        if key_code == 32 and self._allow('toggle'):
            return 'toggle'
        if key_code in (27, ord('q'), ord('Q')) and self._allow('quit'):
            return 'quit'
        if key_code in (ord('m'), ord('M')) and self._allow('menu'):
            return 'menu'
        if self.allow_debug:
            if (key_code in CV_F9_CODES or key_code in (ord('d'), ord('D'))) and self._allow('debug'):
                return 'debug'
            if (key_code in CV_F10_CODES or key_code in (ord('s'), ord('S'))) and self._allow('shot'):
                return 'shot'
        return None

    def poll(self, cv_key: int = -1) -> list[str]:
        """聚合读取控制台、调试画窗或全局按键事件。"""
        actions: list[str] = []
        if self.global_mode:
            actions.extend(self._poll_global())
            # 全局热键模式下，控制台聚焦时仍允许按 M 进入设置菜单，其余按键清空防残留
            actions.extend(self._poll_console(menu_only=True))
        else:
            actions.extend(self._poll_console(menu_only=False))
            cv_action = self.decode_cv_key(cv_key)
            if cv_action is not None:
                actions.append(cv_action)
        return actions
