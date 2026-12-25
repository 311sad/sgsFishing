# -*- coding: utf-8 -*-
"""MuMu Nx / MuMu 12 原生共享内存显存直采与后台 IPC 触控模块。

仅依赖 Windows ctypes + external_renderer_ipc.dll，无需 ADB 轮询与视频编解码：
- 单帧显存读取 ~1~2ms，无 H.264 压缩色偏，支持模拟器最小化后台挂机；
- 触控通过 nemu_input_event_(finger_)touch_down/up 直接注入，不抢鼠标键盘；
- 自动将视觉归一化分辨率（如 800x450）线性映射回物理渲染分辨率（如 1600x900）。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Callable

if os.name == 'nt':
    import winreg
else:
    winreg = None  # type: ignore[assignment]

import cv2
import numpy as np


class Direction(Enum):
    UP = (0, -1)
    DOWN = (0, 1)
    LEFT = (-1, 0)
    RIGHT = (1, 0)


class WindowsHighResTimer:
    """将 Windows 系统定时精度提升至 1ms，确保提竿预约的 time.sleep(0.002) 真正达到毫秒级。"""

    def __init__(self, period_ms: int = 1):
        self._period = int(period_ms)
        self._active = False

    def __enter__(self) -> 'WindowsHighResTimer':
        if os.name == 'nt':
            try:
                if ctypes.windll.winmm.timeBeginPeriod(self._period) == 0:
                    self._active = True
            except Exception:
                self._active = False
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._active and os.name == 'nt':
            try:
                ctypes.windll.winmm.timeEndPeriod(self._period)
            except Exception:
                pass
            self._active = False


def locate_mumu_sdk(install_dir: str | Path) -> tuple[Path | None, Path | None]:
    """定位 external_renderer_ipc.dll 与 MuMuManager.exe，兼容 MuMu Nx（Android 12/15）与旧版 MuMu 12。"""
    if not install_dir:
        return None, None
    root = Path(install_dir)
    if not root.exists():
        return None, None
    dll_candidates: list[Path] = [
        root / 'nx_main' / 'sdk' / 'external_renderer_ipc.dll',
    ]
    nx_device = root / 'nx_device'
    if nx_device.is_dir():
        # 按版本目录倒序（如 15.0 优先于 12.0）
        for ver_dir in sorted(nx_device.iterdir(), key=lambda p: p.name, reverse=True):
            if ver_dir.is_dir():
                dll_candidates.append(ver_dir / 'shell' / 'sdk' / 'external_renderer_ipc.dll')
    dll_candidates.extend([
        root / 'shell' / 'sdk' / 'external_renderer_ipc.dll',
        root / 'shell' / 'external_renderer_ipc.dll',
        root / 'sdk' / 'external_renderer_ipc.dll',
    ])

    mgr_candidates = [
        root / 'nx_main' / 'MuMuManager.exe',
        root / 'shell' / 'MuMuManager.exe',
        root / 'MuMuManager.exe',
    ]
    dll = next((p for p in dll_candidates if p.is_file()), None)
    mgr = next((p for p in mgr_candidates if p.is_file()), None)
    return dll, mgr


@dataclass
class MuMuDiscoveryResult:
    install_dir: Path
    dll_path: Path
    manager_path: Path | None
    source: str
    access_denied_hint: bool = False


_MUMU_PROCESS_PRIORITY = (
    'mumunxdevice.exe',
    'mumuplayer.exe',
    'mumunxmain.exe',
    'mumunxservice.exe',
    'nemuplayer.exe',
)

_COMMON_RELATIVE_DIRS = (
    r'Program Files\Netease\MuMu',
    r'Program Files\Netease\MuMuPlayer-12.0',
    r'Program Files\Netease\MuMuPlayerGlobal-12.0',
    r'Program Files (x86)\Netease\MuMu',
    r'Program Files (x86)\Netease\MuMuPlayer-12.0',
    r'Netease\MuMu',
    r'Netease\MuMuPlayer-12.0',
    r'MuMu',
    r'MuMuPlayer-12.0',
)


def is_windows_admin() -> bool:
    if os.name != 'nt':
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _clean_path_text(raw: str) -> str:
    text = str(raw or '').strip().strip('"').strip("'")
    if not text:
        return ''
    # 兼容注册表 DisplayIcon/UninstallString 中附带 ",0" 或命令行参数的情况
    if '.exe' in text.lower() or '.ico' in text.lower():
        m = re.search(r'([A-Za-z]:\\[^"]*?\.(?:exe|ico|dll|lnk))', text, re.IGNORECASE)
        if m:
            return m.group(1)
    if ',' in text and not Path(text).exists():
        text = text.split(',', 1)[0].strip().strip('"')
    return text


def _resolve_windows_shortcut(lnk_path: Path) -> Path | None:
    if os.name != 'nt' or lnk_path.suffix.lower() != '.lnk' or not lnk_path.is_file():
        return None
    try:
        escaped = str(lnk_path).replace("'", "''")
        out = subprocess.check_output(
            [
                'powershell',
                '-NoProfile',
                '-Command',
                f"(New-Object -ComObject WScript.Shell).CreateShortcut('{escaped}').TargetPath",
            ],
            timeout=3,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        ).decode('utf-8', errors='ignore').strip()
        if out:
            return Path(out)
    except Exception:
        pass
    return None


def resolve_mumu_root(path_or_file: str | Path) -> tuple[Path, Path, Path | None] | None:
    """从目录、可执行文件或快捷方式向上回溯，优先命中同时含 DLL 与 MuMuManager 的根目录。"""
    cleaned = _clean_path_text(str(path_or_file))
    if not cleaned:
        return None
    p = Path(cleaned)
    if p.suffix.lower() == '.lnk':
        target = _resolve_windows_shortcut(p)
        if target is None:
            return None
        p = target
    if not p.exists():
        return None
    start = p if p.is_dir() else p.parent

    candidates = [start]
    cur = start
    for _ in range(5):
        parent = cur.parent
        if parent == cur:
            break
        candidates.append(parent)
        cur = parent

    best_dll_only: tuple[Path, Path, Path | None] | None = None
    for cand in candidates:
        dll, mgr = locate_mumu_sdk(cand)
        if dll is not None and mgr is not None:
            return cand, dll, mgr
        if dll is not None and best_dll_only is None:
            best_dll_only = (cand, dll, None)
    return best_dll_only


def find_running_mumu_processes() -> tuple[list[tuple[str, Path]], bool]:
    """通过 Win32 Toolhelp32 + QueryFullProcessImageNameW 枚举正在运行的 MuMu 进程路径。"""
    if os.name != 'nt':
        return [], False

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return [], False

    priority_map = {name: i for i, name in enumerate(_MUMU_PROCESS_PRIORITY)}
    found: list[tuple[int, str, Path]] = []
    access_denied = False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe_name = entry.szExeFile
            low = exe_name.lower()
            if low in priority_map:
                hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                if hproc:
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(len(buf))
                        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                            found.append((priority_map[low], exe_name, Path(buf.value)))
                    finally:
                        kernel32.CloseHandle(hproc)
                elif ctypes.get_last_error() == 5:
                    access_denied = True
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)

    found.sort(key=lambda item: item[0])
    dedup: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for _, name, exe_path in found:
        key = str(exe_path).lower()
        if key not in seen:
            seen.add(key)
            dedup.append((name, exe_path))
    return dedup, access_denied


def find_mumu_paths_from_registry() -> list[Path]:
    """从 Windows 卸载注册表中读取 MuMu 安装路径候选。"""
    if os.name != 'nt' or winreg is None:
        return []
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_CURRENT_USER, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
    )
    out: list[Path] = []
    seen: set[str] = set()
    for hive, sub_path in roots:
        try:
            key = winreg.OpenKey(hive, sub_path)
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(key)[0]
            for idx in range(count):
                try:
                    sub_name = winreg.EnumKey(key, idx)
                    sk = winreg.OpenKey(key, sub_name)
                except OSError:
                    continue
                try:
                    vals: dict[str, str] = {}
                    for field in ('DisplayName', 'InstallLocation', 'DisplayIcon', 'UninstallString'):
                        try:
                            val, _ = winreg.QueryValueEx(sk, field)
                            if isinstance(val, str) and val.strip():
                                vals[field] = val.strip()
                        except OSError:
                            pass
                    blob = f"{sub_name} {' '.join(vals.values())}".lower()
                    if 'mumu' not in blob and 'nemu' not in blob:
                        continue
                    for field in ('InstallLocation', 'DisplayIcon', 'UninstallString'):
                        raw = vals.get(field)
                        if not raw:
                            continue
                        cleaned = _clean_path_text(raw)
                        if cleaned:
                            low = cleaned.lower()
                            if low not in seen:
                                seen.add(low)
                                out.append(Path(cleaned))
                finally:
                    winreg.CloseKey(sk)
        finally:
            winreg.CloseKey(key)
    return out


def _list_fixed_drives() -> list[Path]:
    if os.name != 'nt':
        return []
    DRIVE_FIXED = 3
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_unicode_buffer(256)
    n = kernel32.GetLogicalDriveStringsW(len(buf), buf)
    if n <= 0:
        return [Path(f'{d}:\\') for d in ('C', 'D', 'E', 'F') if Path(f'{d}:\\').exists()]
    drives = [s for s in buf.value[:n].split('\x00') if s]
    return [Path(d) for d in drives if kernel32.GetDriveTypeW(d) == DRIVE_FIXED]


def find_mumu_paths_from_common_dirs() -> list[Path]:
    """扫描所有本地固定盘的常见 MuMu 安装目录。"""
    hits: list[Path] = []
    for drive in _list_fixed_drives():
        for rel in _COMMON_RELATIVE_DIRS:
            cand = drive / rel
            if cand.is_dir():
                hits.append(cand)
    return hits


def discover_mumu_install_dir(configured_dir: str | Path | None = None) -> MuMuDiscoveryResult | None:
    """按优先级自动发现 MuMu 安装根目录：

    1. 若配置了非 auto 的显式有效路径，优先尊重用户配置；
    2. 匹配正在运行的 MuMu 进程路径（最准确，用户先开模拟器即刻命中）；
    3. 查询 Windows 注册表卸载项；
    4. 扫描本机固定盘常见安装目录。
    """
    cfg_text = str(configured_dir or '').strip()
    is_auto = (not cfg_text) or (cfg_text.lower() == 'auto')
    if not is_auto:
        resolved = resolve_mumu_root(cfg_text)
        if resolved is not None:
            root, dll, mgr = resolved
            return MuMuDiscoveryResult(root, dll, mgr, '配置文件指定')

    proc_hits, access_denied = find_running_mumu_processes()
    for exe_name, exe_path in proc_hits:
        resolved = resolve_mumu_root(exe_path)
        if resolved is not None:
            root, dll, mgr = resolved
            return MuMuDiscoveryResult(root, dll, mgr, f'运行中进程 ({exe_name})', access_denied)

    for reg_path in find_mumu_paths_from_registry():
        resolved = resolve_mumu_root(reg_path)
        if resolved is not None:
            root, dll, mgr = resolved
            return MuMuDiscoveryResult(root, dll, mgr, '系统注册表', access_denied)

    for common_path in find_mumu_paths_from_common_dirs():
        resolved = resolve_mumu_root(common_path)
        if resolved is not None:
            root, dll, mgr = resolved
            return MuMuDiscoveryResult(root, dll, mgr, '常见目录扫描', access_denied)

    return None


def query_mumu_instances(manager_path: Path | None) -> list[dict]:
    """调用 MuMuManager.exe info -v all 查询实例状态列表。"""
    if manager_path is None or not manager_path.is_file():
        return []
    try:
        out = subprocess.check_output(
            [str(manager_path), 'info', '-v', 'all'],
            timeout=4,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == 'nt' else 0,
        ).decode('utf-8', errors='ignore').strip()
        if not out:
            return []
        data = json.loads(out)
        if isinstance(data, dict):
            if 'index' in data:
                return [data]
            return [v for v in data.values() if isinstance(v, dict)]
        if isinstance(data, list):
            return [v for v in data if isinstance(v, dict)]
    except Exception:
        pass
    return []


def list_running_mumu_instances(manager_path: Path | None) -> tuple[list[dict], list[dict]]:
    """返回 (全部实例列表, 正在运行的实例列表)。"""
    all_inst = query_mumu_instances(manager_path)
    running = [it for it in all_inst if it.get('is_android_started')]
    return all_inst, running


class TouchController:
    """高层触控控制器（支持真实 MuMu IPC 底层或单元测试用 Mock 底层）。"""

    def __init__(
        self,
        down_fn: Callable[[int, int, int], None],
        up_fn: Callable[[int], None],
        vision_res_fn: Callable[[], tuple[int, int]],
        phys_res_fn: Callable[[], tuple[int, int]],
        coords: dict,
        default_jitter: int = 2,
    ):
        self._down = down_fn
        self._up = up_fn
        self._vision_res_fn = vision_res_fn
        self._phys_res_fn = phys_res_fn
        self.coords = coords
        self.default_jitter = int(default_jitter)
        self._lock = threading.Lock()

    def _to_phys(self, vx: float, vy: float) -> tuple[int, int]:
        sw, sh = self._vision_res_fn()
        dw, dh = self._phys_res_fn()
        if sw <= 0 or sh <= 0 or dw <= 0 or dh <= 0 or (sw == dw and sh == dh):
            return int(round(vx)), int(round(vy))
        return int(round(vx * dw / float(sw))), int(round(vy * dh / float(sh)))

    def _rel_to_vision(self, rel_xy: list[float] | tuple[float, float]) -> tuple[float, float]:
        sw, sh = self._vision_res_fn()
        return rel_xy[0] * sw, rel_xy[1] * sh

    def _apply_jitter(self, vx: float, vy: float, jitter: int) -> tuple[float, float]:
        if jitter <= 0:
            return vx, vy
        return vx + random.randint(-jitter, jitter), vy + random.randint(-jitter, jitter)

    def click_pixel(self, vx: float, vy: float, hold_sec: float = 0.02, touch_id: int = 1) -> None:
        """点击视觉空间指定像素坐标（用于模板匹配中心，不加抖动）。"""
        px, py = self._to_phys(vx, vy)
        with self._lock:
            self._down(px, py, touch_id)
            if hold_sec > 0:
                time.sleep(hold_sec)
            self._up(touch_id)

    def click_rel(
        self,
        rel_xy: list[float] | tuple[float, float],
        hold_sec: float = 0.0,
        jitter: int | None = None,
        touch_id: int = 1,
    ) -> None:
        """点击相对坐标 [rx, ry]，带轻微随机抖动。"""
        j = self.default_jitter if jitter is None else jitter
        vx, vy = self._rel_to_vision(rel_xy)
        vx, vy = self._apply_jitter(vx, vy, j)
        self.click_pixel(vx, vy, hold_sec=hold_sec, touch_id=touch_id)

    def drag_rel(
        self,
        rel_xy: list[float] | tuple[float, float],
        direction: Direction,
        distance_px: float,
        step_length: int = 8,
        step_delay: float = 0.008,
        touch_id: int = 1,
    ) -> None:
        """从相对坐标起沿 direction 滑动 distance_px（视觉空间像素），附带 ±3° 随机偏角。"""
        sx_v, sy_v = self._rel_to_vision(rel_xy)
        dx, dy = direction.value
        angle = math.radians(random.uniform(-3.0, 3.0))
        move_x = distance_px * (dx * math.cos(angle) - dy * math.sin(angle))
        move_y = distance_px * (dx * math.sin(angle) + dy * math.cos(angle))
        ex_v, ey_v = sx_v + move_x, sy_v + move_y

        sx, sy = self._to_phys(sx_v, sy_v)
        ex, ey = self._to_phys(ex_v, ey_v)
        sw, _ = self._vision_res_fn()
        dw, _ = self._phys_res_fn()
        scaled_step = max(4.0, step_length * (dw / float(max(1, sw))))
        dist = math.hypot(ex - sx, ey - sy)
        steps = max(4, min(20, int(dist / scaled_step)))

        with self._lock:
            self._down(sx, sy, touch_id)
            for i in range(1, steps + 1):
                t = i / steps
                ix = int(round(sx + (ex - sx) * t))
                iy = int(round(sy + (ey - sy) * t))
                self._down(ix, iy, touch_id)
                if step_delay > 0:
                    time.sleep(step_delay)
            self._up(touch_id)

    def tap_qte_sequence(self, keys: list[str], hold_sec: float = 0.028, gap_sec: float = 0.14) -> None:
        """依次按下 QTE 斩杀键序列（带 28ms 按压驻留，防 0ms 瞬点被手游吞键）。"""
        qte_map = self.coords.get('qte_keys') or {}
        for idx, key in enumerate(keys):
            rel = qte_map.get(key)
            if rel is None:
                continue
            self.click_rel(rel, hold_sec=hold_sec)
            if idx + 1 < len(keys) and gap_sec > 0:
                time.sleep(gap_sec)


_DLL_LOAD_LOCK = threading.Lock()
_DLL_NUL_HANDLE: int | None = None


def _load_mumu_dll(dll_path: Path, suppress_native_output: bool = True) -> ctypes.CDLL:
    """加载 MuMu external_renderer_ipc.dll，并静默其底层静态 CRT 的控制台打印。

    MuMu 官方 IPC DLL 静态链接 MSVC CRT，在 DllMain 初始化时缓存进程的
    STD_OUTPUT_HANDLE / STD_ERROR_HANDLE，随后在每次触控注入时向 C stdout 打印
    ``x: ..., rotation: ..., after convert, x_point: ...`` 等调试信息。
    加载瞬间将标准句柄临时指向 ``NUL`` 再立即恢复，可零开销静默底层刷屏且不影响
    Python 自身的控制台输出。
    """
    if os.name != 'nt' or not suppress_native_output:
        return ctypes.CDLL(str(dll_path))

    global _DLL_NUL_HANDLE
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.GetStdHandle.argtypes = [wintypes.DWORD]
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    k32.SetStdHandle.restype = wintypes.BOOL
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE

    std_out = 0xFFFFFFF5  # STD_OUTPUT_HANDLE (-11)
    std_err = 0xFFFFFFF4  # STD_ERROR_HANDLE (-12)
    invalid_handle = ctypes.c_void_p(-1).value
    generic_write = 0x40000000
    share_rw = 0x00000001 | 0x00000002
    open_existing = 3

    with _DLL_LOAD_LOCK:
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass
        if _DLL_NUL_HANDLE is None:
            nul = k32.CreateFileW('NUL', generic_write, share_rw, None, open_existing, 0, None)
            if nul and nul != invalid_handle:
                _DLL_NUL_HANDLE = int(nul)
        if _DLL_NUL_HANDLE is None:
            return ctypes.CDLL(str(dll_path))

        orig_out = k32.GetStdHandle(std_out)
        orig_err = k32.GetStdHandle(std_err)
        k32.SetStdHandle(std_out, wintypes.HANDLE(_DLL_NUL_HANDLE))
        k32.SetStdHandle(std_err, wintypes.HANDLE(_DLL_NUL_HANDLE))
        try:
            return ctypes.CDLL(str(dll_path))
        finally:
            k32.SetStdHandle(std_out, orig_out)
            k32.SetStdHandle(std_err, orig_err)


class MuMuClient:
    """MuMu Nx / MuMu 12 原生 IPC 连接句柄（单实例显存直采 + 后台触控）。"""

    default_hook_latency = 0.040

    def __init__(
        self,
        install_dir: str | Path,
        instance_index: int = 0,
        cap_fps: int = 30,
        vision_width: int = 800,
        coords: dict | None = None,
    ):
        if os.name != 'nt':
            raise RuntimeError('MuMu IPC 仅支持 Windows 平台')
        self.install_dir = Path(install_dir)
        self.instance_index = int(instance_index)
        self.cap_fps = max(10, min(120, int(cap_fps)))
        self.vision_width = max(640, int(vision_width))
        self._coords = coords or {}

        self._dll = None
        self._cid = 0
        self._did = 0
        self._has_finger = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._callbacks: list[Callable[[np.ndarray, float], None]] = []
        self._cb_lock = threading.Lock()

        self.alive = False
        self.phys_resolution: tuple[int, int] = (0, 0)
        self.resolution: tuple[int, int] = (0, 0)
        self.capture_ms: float = 0.0
        self.fps: float = 0.0
        self.touch: TouchController | None = None
        self.dll_path: Path | None = None

    def connect(self) -> None:
        """建立 MuMu IPC 连接并探测分辨率，随后启动后台显存直采线程。"""
        discovered = discover_mumu_install_dir(self.install_dir)
        if discovered is None:
            raise RuntimeError(
                f'未找到 MuMu 模拟器安装目录（当前配置: {self.install_dir}）。'
                '请先打开 MuMu 模拟器，或在命令行中手动指定安装目录。'
            )
        self.install_dir = discovered.install_dir
        dll_path, mgr_path = discovered.dll_path, discovered.manager_path
        self.dll_path = dll_path

        # 若实例列表明确显示目标实例未启动，给出清晰提示
        instances = query_mumu_instances(mgr_path)
        if instances:
            running = [it for it in instances if it.get('is_android_started')]
            if not running:
                raise RuntimeError('未检测到运行中的 MuMu 模拟器实例，请先启动 MuMu 并进入三国杀钓鱼界面')
            running_ids = {int(it.get('index', -1)) for it in running}
            if self.instance_index not in running_ids and len(running) == 1:
                self.instance_index = int(running[0].get('index', self.instance_index))

        dll = _load_mumu_dll(dll_path, suppress_native_output=True)
        dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        dll.nemu_connect.restype = ctypes.c_int
        dll.nemu_disconnect.argtypes = [ctypes.c_int]
        dll.nemu_capture_display.argtypes = [
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_void_p,
        ]
        dll.nemu_capture_display.restype = ctypes.c_int

        self._has_finger = hasattr(dll, 'nemu_input_event_finger_touch_down')
        if self._has_finger:
            dll.nemu_input_event_finger_touch_down.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
            ]
            dll.nemu_input_event_finger_touch_up.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        if hasattr(dll, 'nemu_input_event_touch_down'):
            dll.nemu_input_event_touch_down.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
            ]
            dll.nemu_input_event_touch_up.argtypes = [ctypes.c_int, ctypes.c_int]

        # 按 MuMu Nx / 旧版 MuMu 12 兼容顺序尝试连接路径
        connect_paths = [str(self.install_dir), str(dll_path.parent.parent)]
        cid = 0
        for candidate in connect_paths:
            cid = int(dll.nemu_connect(candidate, self.instance_index))
            if cid > 0:
                break
        if cid <= 0:
            raise RuntimeError(
                f'nemu_connect 失败（实例 #{self.instance_index}）。请确认 MuMu 模拟器已完全启动且运行权限一致。'
            )

        w, h = ctypes.c_int(0), ctypes.c_int(0)
        ret = int(dll.nemu_capture_display(cid, self._did, 0, ctypes.byref(w), ctypes.byref(h), None))
        if ret != 0 or w.value <= 0 or h.value <= 0:
            dll.nemu_disconnect(cid)
            raise RuntimeError(f'nemu_capture_display 探测画面失败 (ret={ret}, size={w.value}x{h.value})')

        self._dll = dll
        self._cid = cid
        self.phys_resolution = (int(w.value), int(h.value))
        self.resolution = self._compute_vision_resolution(self.phys_resolution)
        self.alive = True
        self.touch = TouchController(
            down_fn=self._ipc_touch_down,
            up_fn=self._ipc_touch_up,
            vision_res_fn=lambda: self.resolution,
            phys_res_fn=lambda: self.phys_resolution,
            coords=self._coords,
        )

        self._running = True
        self._thread = threading.Thread(target=self._capture_loop, name='mumu-ipc-cap', daemon=True)
        self._thread.start()

    def _compute_vision_resolution(self, phys: tuple[int, int]) -> tuple[int, int]:
        pw, ph = phys
        if pw > self.vision_width + 160:
            vh = max(1, int(round(ph * self.vision_width / float(pw))))
            return (self.vision_width, vh)
        return (pw, ph)

    def _ipc_touch_down(self, px: int, py: int, touch_id: int) -> None:
        if self._dll is None or self._cid <= 0:
            return
        if self._has_finger:
            self._dll.nemu_input_event_finger_touch_down(self._cid, self._did, int(touch_id), int(px), int(py))
        else:
            self._dll.nemu_input_event_touch_down(self._cid, self._did, int(px), int(py))

    def _ipc_touch_up(self, touch_id: int) -> None:
        if self._dll is None or self._cid <= 0:
            return
        if self._has_finger:
            self._dll.nemu_input_event_finger_touch_up(self._cid, self._did, int(touch_id))
        else:
            self._dll.nemu_input_event_touch_up(self._cid, self._did)

    def _capture_loop(self) -> None:
        interval = 1.0 / self.cap_fps
        w = ctypes.c_int(self.phys_resolution[0])
        h = ctypes.c_int(self.phys_resolution[1])
        buf_size = max(4, w.value * h.value * 4)
        buf = (ctypes.c_ubyte * buf_size)()
        next_t = time.perf_counter()
        fps_t0 = next_t
        fps_frames = 0
        fail_streak = 0

        while self._running:
            t0 = time.perf_counter()
            ret = int(
                self._dll.nemu_capture_display(
                    self._cid, self._did, buf_size, ctypes.byref(w), ctypes.byref(h), buf
                )
            )
            if ret == 0 and w.value > 0 and h.value > 0:
                fail_streak = 0
                need = w.value * h.value * 4
                if need != buf_size:
                    buf_size = need
                    buf = (ctypes.c_ubyte * buf_size)()
                    continue
                self.phys_resolution = (int(w.value), int(h.value))
                arr = np.frombuffer(buf, dtype=np.uint8).reshape((h.value, w.value, 4))
                # MuMu 渲染显存为倒置 RGBA，需要上下翻转并转 OpenCV BGR
                bgr = cv2.cvtColor(np.flipud(arr), cv2.COLOR_RGBA2BGR)
                target_res = self._compute_vision_resolution(self.phys_resolution)
                if (bgr.shape[1], bgr.shape[0]) != target_res:
                    bgr = cv2.resize(bgr, target_res, interpolation=cv2.INTER_AREA)
                self.resolution = (bgr.shape[1], bgr.shape[0])

                cap_t = time.perf_counter()
                dt_ms = (cap_t - t0) * 1000.0
                self.capture_ms = dt_ms if self.capture_ms == 0.0 else (0.8 * self.capture_ms + 0.2 * dt_ms)
                fps_frames += 1
                if cap_t - fps_t0 >= 1.0:
                    self.fps = fps_frames / (cap_t - fps_t0)
                    fps_t0 = cap_t
                    fps_frames = 0

                with self._cb_lock:
                    cbs = list(self._callbacks)
                for cb in cbs:
                    try:
                        cb(bgr, cap_t)
                    except Exception:
                        pass
            else:
                fail_streak += 1
                if fail_streak >= 40:
                    self.alive = False

            next_t += interval
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0.001:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()

    def bind_callback(self, callback: Callable[[np.ndarray, float], None]) -> None:
        with self._cb_lock:
            if callback not in self._callbacks:
                self._callbacks.append(callback)

    def unbind_callback(self, callback: Callable[[np.ndarray, float], None]) -> None:
        with self._cb_lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def close(self) -> None:
        self._running = False
        self.alive = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._dll is not None and self._cid > 0:
            try:
                self._dll.nemu_disconnect(self._cid)
            except Exception:
                pass
            self._cid = 0
