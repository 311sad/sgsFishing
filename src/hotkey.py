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
    """无阻塞快捷键轮询器，返回标准化动作名：'toggle' / 'debug' / 'shot' / 'quit'。"""

    DEBOUNCE_SEC = 0.22

    def __init__(self, global_mode: bool = False):
        self.global_mode = bool(global_mode) and (os.name == 'nt')
        self._prev_down: dict[int, bool] = {}
        self._last_fire: dict[str, float] = {}
        self._user32 = ctypes.windll.user32 if self.global_mode else None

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
        mapping = (
            (VK_SPACE, 'toggle'),
            (VK_F9, 'debug'),
            (VK_F10, 'shot'),
            (VK_ESCAPE, 'quit'),
        )
        for vk, action in mapping:
            down = bool(self._user32.GetAsyncKeyState(vk) & 0x8000)
            was = self._prev_down.get(vk, False)
            self._prev_down[vk] = down
            if down and not was and self._allow(action):
                actions.append(action)
        return actions

    def _poll_console(self) -> list[str]:
        if msvcrt is None:
            return []
        actions: list[str] = []
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ('\x00', '\xe0'):
                code = msvcrt.getwch()
                if code == '\x43' and self._allow('debug'):       # F9
                    actions.append('debug')
                elif code == '\x44' and self._allow('shot'):      # F10
                    actions.append('shot')
            elif ch == ' ' and self._allow('toggle'):
                actions.append('toggle')
            elif ch in ('\x1b', 'q', 'Q') and self._allow('quit'):
                actions.append('quit')
            elif ch in ('d', 'D') and self._allow('debug'):
                actions.append('debug')
            elif ch in ('s', 'S') and self._allow('shot'):
                actions.append('shot')
        return actions

    def decode_cv_key(self, key_code: int) -> str | None:
        if key_code <= 0:
            return None
        if key_code == 32 and self._allow('toggle'):
            return 'toggle'
        if key_code in (27, ord('q'), ord('Q')) and self._allow('quit'):
            return 'quit'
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
            # 清空控制台缓冲防止退出后残留字符
            if msvcrt is not None:
                while msvcrt.kbhit():
                    msvcrt.getwch()
        else:
            actions.extend(self._poll_console())
            cv_action = self.decode_cv_key(cv_key)
            if cv_action is not None:
                actions.append(cv_action)
        return actions
