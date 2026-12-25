# -*- coding: utf-8 -*-
"""三国杀「阿超钓鱼」MuMu 专版交互式命令行入口。"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

if os.name == 'nt':
    import msvcrt
else:
    msvcrt = None  # type: ignore[assignment]

from src.config import (
    DEFAULT_ADAPTIVE_PATH,
    DEFAULT_CONFIG_PATH,
    IS_FROZEN,
    AppConfig,
    load_config,
    save_adaptive,
    save_config,
)
from src.debug_view import DebugView
from src.hotkey import HotkeyPoller
from src.mumu import (
    MuMuClient,
    MuMuDiscoveryResult,
    WindowsHighResTimer,
    discover_mumu_install_dir,
    is_windows_admin,
    list_running_mumu_instances,
    resolve_mumu_root,
)
from src.runner import FishingRunner, SessionStats
from src.vision.analyzer import FrameAnalyzer
from src.vision.common import ASSETS_DIR, cv_imread
from src.vision.qte import QTE_FILES
from src.vision.result import TEMPLATE_FILES

APP_VERSION = 'v0.1.5'


def ts_log(msg: str) -> None:
    now = datetime.now().strftime('%H:%M:%S')
    print(f'[{now}] {msg}', flush=True)


def _setup_console() -> None:
    if os.name == 'nt':
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(f'三国杀阿超钓鱼助手 {APP_VERSION} (MuMu 专版)')
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


def _is_interactive_tty() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty())
    except Exception:
        return False


def _pause_if_needed(no_pause: bool = False) -> None:
    if no_pause or not IS_FROZEN or not _is_interactive_tty():
        return
    print('\n按任意键关闭窗口...', end='', flush=True)
    if msvcrt is not None:
        msvcrt.getch()
    else:
        try:
            input()
        except EOFError:
            pass


def _wait_with_keys(seconds: float) -> str | None:
    """等待指定秒数，期间响应控制台单键：'p' 手动路径 / 'q' 退出 / 'r' 立即重试。"""
    end_t = time.perf_counter() + max(0.1, seconds)
    while time.perf_counter() < end_t:
        if msvcrt is not None and msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ('\x00', '\xe0'):
                if msvcrt.kbhit():
                    msvcrt.getwch()
                continue
            if ch in ('p', 'P'):
                return 'p'
            if ch in ('q', 'Q', '\x1b'):
                return 'q'
            if ch in ('r', 'R', '\r', '\n'):
                return 'r'
        time.sleep(0.08)
    return None


def _prompt_manual_mumu_dir(cfg: AppConfig, config_path: Path) -> bool:
    """提示用户手动输入或拖入 MuMu 安装目录/快捷方式，成功则写入内存配置。"""
    print('\n请输入或直接拖入 MuMu 安装目录 / 桌面快捷方式后按回车（留空取消）：', flush=True)
    try:
        raw = input('> ').strip()
    except (EOFError, KeyboardInterrupt):
        return False
    if not raw:
        return False
    resolved = resolve_mumu_root(raw)
    if resolved is None:
        ts_log('该路径下未找到 MuMu 的 external_renderer_ipc.dll，请确认选择的是 MuMu 12 / MuMu Nx 安装目录。')
        return False
    root, _, _ = resolved
    cfg.mumu.install_dir = str(root)
    ts_log(f'已识别 MuMu 目录：{root}')
    try:
        ans = input('是否将该目录保存到 config.yaml？[Y/n] ').strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = 'n'
    if ans in ('', 'y', 'yes'):
        try:
            save_config(cfg, config_path)
            ts_log(f'已保存到 {config_path}')
        except Exception as exc:
            ts_log(f'保存配置失败：{exc}')
    return True


def _pick_running_instance(running: list[dict], preferred_index: int, interactive: bool) -> int | None:
    """单开自动选中；多开时在控制台列出实例让用户选择。"""
    if len(running) == 1:
        return int(running[0].get('index', preferred_index))
    running_sorted = sorted(running, key=lambda it: int(it.get('index', 0)))
    running_ids = [int(it.get('index', 0)) for it in running_sorted]
    default_idx = preferred_index if preferred_index in running_ids else running_ids[0]
    if not interactive:
        return default_idx

    print('\n检测到多个正在运行的 MuMu 实例，请选择要连接的目标：')
    for it in running_sorted:
        idx = int(it.get('index', 0))
        name = it.get('name', f'实例{idx}')
        ver = it.get('android_version', '?')
        port = it.get('adb_port', '-')
        mark = ' [默认]' if idx == default_idx else ''
        print(f'  [{idx}] {name} | Android {ver} | adb:{port}{mark}')
    while True:
        try:
            raw = input(f'请输入实例编号（直接回车选择 {default_idx}，输入 q 取消）：').strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if raw == '':
            return default_idx
        if raw == 'q':
            return None
        if raw.isdigit() and int(raw) in running_ids:
            return int(raw)
        print(f'无效编号，请输入 {running_ids} 中的数字。')


def connect_mumu_interactive(
    cfg: AppConfig,
    config_path: Path,
    interactive: bool = True,
    force_pick_instance: bool = False,
) -> tuple[MuMuClient, MuMuDiscoveryResult] | None:
    """自动发现并连接运行中的 MuMu；若尚未打开模拟器，则等待打开后自动匹配。"""
    last_wait_state: str | None = None
    while True:
        discovered = discover_mumu_install_dir(cfg.mumu.install_dir)
        if discovered is None:
            if not interactive:
                ts_log(f'未找到 MuMu 安装目录（当前配置：{cfg.mumu.install_dir}）')
                return None
            if last_wait_state != 'no_dir':
                last_wait_state = 'no_dir'
                print()
                ts_log('暂未检测到 MuMu 模拟器（尚未打开，或安装于非常规目录）。')
                print('  → 请直接打开 MuMu 模拟器，打开后程序会自动识别并连接')
                print('  → 按 [P] 手动输入/拖入 MuMu 安装目录  |  按 [Q] 退出', flush=True)
            key = _wait_with_keys(1.5)
            if key == 'q':
                return None
            if key == 'p':
                last_wait_state = None
                _prompt_manual_mumu_dir(cfg, config_path)
            continue

        all_inst, running = list_running_mumu_instances(discovered.manager_path)
        target_idx = cfg.mumu.instance_index
        if discovered.manager_path is not None and all_inst and not running:
            if not interactive:
                ts_log('已找到 MuMu 目录，但当前没有运行中的模拟器实例。')
                return None
            if last_wait_state != f'wait_boot:{discovered.install_dir}':
                last_wait_state = f'wait_boot:{discovered.install_dir}'
                print()
                ts_log(f'已定位 MuMu：{discovered.install_dir}（来源：{discovered.source}）')
                ts_log('等待你打开 MuMu 模拟器并启动完成后自动连接……')
                print('  → 打开 MuMu 并进入三国杀「阿超钓鱼」界面后将自动连上')
                print('  → 按 [P] 更换目录  |  按 [Q] 退出', flush=True)
            key = _wait_with_keys(1.5)
            if key == 'q':
                return None
            if key == 'p':
                last_wait_state = None
                _prompt_manual_mumu_dir(cfg, config_path)
            continue

        if running:
            if len(running) == 1 and not force_pick_instance:
                target_idx = int(running[0].get('index', cfg.mumu.instance_index))
                inst_name = running[0].get('name', f'实例#{target_idx}')
                ts_log(f'自动发现 MuMu：{discovered.install_dir}（来源：{discovered.source}）')
                ts_log(f'匹配运行中实例 #{target_idx}（{inst_name}），正在建立显存直连...')
            else:
                ts_log(f'自动发现 MuMu：{discovered.install_dir}（来源：{discovered.source}）')
                picked = _pick_running_instance(running, cfg.mumu.instance_index, interactive=interactive)
                if picked is None:
                    return None
                target_idx = picked
                force_pick_instance = False
        else:
            ts_log(f'自动发现 MuMu：{discovered.install_dir}（来源：{discovered.source}），尝试连接实例 #{target_idx}...')

        client = MuMuClient(
            install_dir=discovered.install_dir,
            instance_index=target_idx,
            cap_fps=cfg.mumu.cap_fps,
            vision_width=cfg.mumu.vision_width,
            coords=cfg.coords,
        )
        try:
            client.connect()
            cfg.mumu.instance_index = client.instance_index
            return client, discovered
        except Exception as exc:
            client.close()
            if not interactive:
                ts_log(f'连接失败：{exc}')
                return None
            err_msg = str(exc)
            if last_wait_state != f'err:{err_msg}':
                last_wait_state = f'err:{err_msg}'
                ts_log(f'暂未连上 MuMu：{err_msg}')
                if (not is_windows_admin()) and (discovered.access_denied_hint or 'nemu_connect' in err_msg):
                    print('  [提示] 若 MuMu 以管理员权限运行，请右键本程序选择「以管理员身份运行」。')
                print('  → 2 秒后自动重试（按 [Enter] 立即重试 | [P] 手动指定目录 | [Q] 退出）', flush=True)
            key = _wait_with_keys(2.0)
            if key == 'q':
                return None
            if key == 'p':
                last_wait_state = None
                _prompt_manual_mumu_dir(cfg, config_path)
            elif key == 'r':
                last_wait_state = None


def run_selfcheck(cfg: AppConfig) -> int:
    """离线+本机环境自检（检查模板资产、MuMu 自动发现与运行中实例）。"""
    print(f'=== sgsFishing {APP_VERSION} 环境自检 ===')
    expected = sorted({f for _, f in QTE_FILES} | set(TEMPLATE_FILES.values()) | {'finish.png', 'swing.png'})
    missing = []
    for name in expected:
        p = ASSETS_DIR / name
        if not p.is_file():
            missing.append(name)
        else:
            cv_imread(p)
    if missing:
        print(f'[FAIL] 缺少模板文件: {missing}（查找目录: {ASSETS_DIR}）')
        return 1
    print(f'[OK] 视觉模板完整（共 {len(expected)} 张）')

    discovered = discover_mumu_install_dir(cfg.mumu.install_dir)
    if discovered is None:
        print(f'[FAIL] 未自动发现 MuMu 模拟器（当前配置: {cfg.mumu.install_dir}）')
        print('       请先打开 MuMu 模拟器，或检查安装目录是否正确。')
        return 1
    print(f'[OK] MuMu 目录   : {discovered.install_dir}（来源：{discovered.source}）')
    print(f'[OK] MuMu IPC DLL: {discovered.dll_path}')
    print(f'[OK] MuMuManager : {discovered.manager_path or "未找到（将直接按索引连接）"}')

    all_inst, running = list_running_mumu_instances(discovered.manager_path)
    if not all_inst:
        print('[INFO] 当前未查询到运行中的 MuMu 实例（若尚未打开模拟器属正常）')
    else:
        for it in all_inst:
            idx = it.get('index', '?')
            name = it.get('name', '')
            started = it.get('is_android_started', False)
            port = it.get('adb_port', '-')
            print(f'[INFO] 实例 #{idx} ({name}) | 运行中={started} | adb_port={port}')
        print(f'[OK] 当前运行中实例数：{len(running)}')
    print('=== 自检完成 ===')
    return 0


def print_shortcut_banner(cfg: AppConfig, debug_enabled: bool) -> None:
    mode_tip = '全局生效（切窗也可按空格）' if cfg.hotkey.global_mode else '当前窗口聚焦生效（防切窗打字误触）'
    max_casts_tip = '不限' if cfg.fishing.max_casts <= 0 else f'{cfg.fishing.max_casts} 竿'
    bait_tip = '开' if cfg.fishing.auto_switch_bait else '关'
    print('------------------------------------------------------------------')
    print(
        f'当前参数：张力上限 {cfg.fishing.tension_ceiling:.2f} | '
        f'最大竿数 {max_casts_tip} | 自动换饵 {bait_tip}'
    )
    print(f'快捷操作（{mode_tip}）：')
    print('  [空格 Space] 开始 / 暂停自动钓鱼')
    print('  [M]          打开设置与切换模拟器菜单')
    print('  [Q 或 Esc]   安全退出并查看本轮战绩')
    if debug_enabled:
        print('  [开发调试]   [F9 / D] 开关调试画窗  |  [F10 / S] 抓拍诊断图')
    print('------------------------------------------------------------------', flush=True)


def run_settings_menu(
    cfg: AppConfig,
    config_path: Path,
    client_info: str,
) -> tuple[bool, bool]:
    """交互式设置菜单。返回 (need_reconnect, need_reload_hotkey)。"""
    need_reconnect = False
    need_reload_hotkey = False
    while True:
        max_casts_txt = '不限' if cfg.fishing.max_casts <= 0 else f'{cfg.fishing.max_casts} 竿'
        print('\n================ 设置与模拟器菜单 ================')
        print(f'  当前连接：{client_info}')
        print(f'  [1] 设置最大钓鱼竿数       （当前：{max_casts_txt}）')
        print(f'  [2] 调整最高张力上限       （当前：{cfg.fishing.tension_ceiling:.2f}，范围 0.55~0.94）')
        print(f'  [3] 切换鱼饵耗尽自动换饵   （当前：{"开启" if cfg.fishing.auto_switch_bait else "关闭"}）')
        print(f'  [4] 切换跨竿张力自动调参   （当前：{"开启" if cfg.fishing.auto_tune else "关闭"}）')
        print(f'  [5] 切换全局空格热键       （当前：{"开启" if cfg.hotkey.global_mode else "关闭"}）')
        print('  [6] 重新扫描 / 切换 MuMu 模拟器实例')
        print('  [7] 重置自学习参数（清除 adaptive_state.yaml）')
        print(f'  [8] 保存当前设置到 {config_path.name}')
        print('  [0] 返回钓鱼控制台')
        print('==================================================')
        try:
            choice = input('请输入选项编号并回车：').strip()
        except (EOFError, KeyboardInterrupt):
            break

        if choice in ('0', '', 'q', 'Q'):
            break
        elif choice == '1':
            raw = input('输入最大钓鱼竿数（0 表示不限）：').strip()
            if raw.isdigit():
                cfg.fishing.max_casts = max(0, int(raw))
                ts_log(f'已设置最大钓鱼竿数：{"不限" if cfg.fishing.max_casts == 0 else cfg.fishing.max_casts}')
            else:
                print('输入无效，请输入非负整数。')
        elif choice == '2':
            raw = input('输入最高张力上限（推荐 0.90~0.93，范围 0.55~0.94）：').strip()
            try:
                val = float(raw)
                if 0.55 <= val <= 0.94:
                    cfg.fishing.tension_ceiling = round(val, 2)
                    cfg.adaptive['ceiling'] = cfg.fishing.tension_ceiling
                    ts_log(f'已设置最高张力上限：{cfg.fishing.tension_ceiling:.2f}')
                else:
                    print('超出范围，请输入 0.55 到 0.94 之间的小数。')
            except ValueError:
                print('输入无效，请输入小数（如 0.92）。')
        elif choice == '3':
            cfg.fishing.auto_switch_bait = not cfg.fishing.auto_switch_bait
            ts_log(f'自动换鱼饵已{"开启" if cfg.fishing.auto_switch_bait else "关闭"}')
        elif choice == '4':
            cfg.fishing.auto_tune = not cfg.fishing.auto_tune
            ts_log(f'跨竿自动调参已{"开启" if cfg.fishing.auto_tune else "关闭"}')
        elif choice == '5':
            cfg.hotkey.global_mode = not cfg.hotkey.global_mode
            need_reload_hotkey = True
            ts_log(f'全局空格热键已{"开启" if cfg.hotkey.global_mode else "关闭"}')
        elif choice == '6':
            need_reconnect = True
            break
        elif choice == '7':
            cfg.adaptive.clear()
            if DEFAULT_ADAPTIVE_PATH.is_file():
                try:
                    DEFAULT_ADAPTIVE_PATH.unlink()
                except Exception as exc:
                    ts_log(f'删除自学习文件失败：{exc}')
            ts_log('已重置自学习参数，下次开钓将从当前配置重新学习。')
        elif choice == '8':
            try:
                saved = save_config(cfg, config_path)
                ts_log(f'当前配置已保存到：{saved}')
            except Exception as exc:
                ts_log(f'保存配置失败：{exc}')
        else:
            print('无效选项，请输入 0~8 之间的数字。')

    return need_reconnect, need_reload_hotkey


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=f'三国杀「阿超钓鱼」MuMu 专版控制台 ({APP_VERSION})')
    p.add_argument('--config', default=str(DEFAULT_CONFIG_PATH), help='配置文件路径（默认 config.yaml）')
    p.add_argument('--debug', action='store_true', help='开发者排障模式：启用 OpenCV 实时调试画窗与 F9/F10 快捷键')
    p.add_argument('--autostart', action='store_true', help='连接 MuMu 后无需按空格直接开钓')
    p.add_argument('--max-casts', type=int, default=None, help='覆盖最大钓鱼竿数（0 表示不限）')
    p.add_argument('--global-hotkey', action='store_true', help='开启系统级全局热键（切窗也可按空格启停）')
    p.add_argument('--check', action='store_true', help='仅做模板与本机 MuMu 自动发现自检并退出')
    p.add_argument('--no-pause', action='store_true', help='退出时不等待按键（用于脚本自动化调用）')
    return p


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    args = build_arg_parser().parse_args(argv)
    config_path = Path(args.config)
    cfg = load_config(config_path, DEFAULT_ADAPTIVE_PATH)
    if args.debug:
        cfg.debug.show_window = True
    if args.max_casts is not None:
        cfg.fishing.max_casts = max(0, int(args.max_casts))
    if args.global_hotkey:
        cfg.hotkey.global_mode = True

    if args.check:
        rc = run_selfcheck(cfg)
        _pause_if_needed(args.no_pause)
        return rc

    debug_enabled = bool(args.debug or cfg.debug.show_window)
    interactive = _is_interactive_tty()

    print(f'================ 三国杀「阿超钓鱼」MuMu 专版 {APP_VERSION} ================')
    print('使用前请打开 MuMu 模拟器并进入三国杀「阿超钓鱼」界面（支持后台/最小化挂机）。')
    ts_log('正在自动查找并连接 MuMu 模拟器...')

    conn = connect_mumu_interactive(cfg, config_path, interactive=interactive)
    if conn is None:
        ts_log('已取消连接并退出。')
        _pause_if_needed(args.no_pause)
        return 1
    client, _ = conn

    analyzer = FrameAnalyzer(cfg.coords, qte_conf=cfg.fishing.qte_conf)
    analyzer.init_for_resolution(*client.resolution)
    client.bind_callback(analyzer.update_frame)
    analyzer.start()

    def _wait_first_frame(timeout_s: float = 3.0) -> None:
        t0 = time.perf_counter()
        while analyzer.latest_frame() is None and (time.perf_counter() - t0) < timeout_s:
            time.sleep(0.02)

    _wait_first_frame()
    ts_log(
        f'已连接 MuMu 实例 #{client.instance_index} | '
        f'物理 {client.phys_resolution[0]}x{client.phys_resolution[1]} -> '
        f'识别 {client.resolution[0]}x{client.resolution[1]} | 目标 {client.cap_fps}fps'
    )
    print_shortcut_banner(cfg, debug_enabled=debug_enabled)

    stats = SessionStats()
    debug_view: DebugView | None = DebugView(shot_dir=cfg.debug.shot_dir) if debug_enabled else None
    if debug_view is not None and cfg.debug.show_window:
        debug_view.open()
    hotkeys = HotkeyPoller(global_mode=cfg.hotkey.global_mode, allow_debug=debug_enabled)

    runner_lock = threading.Lock()
    active_runner: FishingRunner | None = None
    runner_thread: threading.Thread | None = None

    def _save_adaptive(adaptive: dict[str, float]) -> None:
        try:
            save_adaptive(adaptive, DEFAULT_ADAPTIVE_PATH)
        except Exception as exc:
            ts_log(f'保存自学习参数失败：{exc}')

    def start_fishing() -> None:
        nonlocal active_runner, runner_thread
        with runner_lock:
            if runner_thread is not None and runner_thread.is_alive():
                return
            assert client.touch is not None
            runner = FishingRunner(
                config=cfg,
                touch=client.touch,
                analyzer=analyzer,
                stream_alive_fn=lambda: client.alive,
                resolution=client.resolution,
                log=ts_log,
                on_adaptive_update=_save_adaptive,
                stats=stats,
                default_hook_latency=client.default_hook_latency,
            )
            active_runner = runner

            def _worker() -> None:
                reason = runner.run()
                if reason not in ('stopped',):
                    ts_log(f'钓鱼已自动停止（原因：{reason}），按 [空格] 可重新开始')

            runner_thread = threading.Thread(target=_worker, name='fishing-runner', daemon=True)
            runner_thread.start()
            ts_log('▶ 开始自动钓鱼（再按 [空格] 暂停，按 [M] 进设置菜单）')

    def stop_fishing() -> None:
        nonlocal active_runner, runner_thread
        with runner_lock:
            r = active_runner
            th = runner_thread
        if r is not None:
            r.stop()
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        with runner_lock:
            active_runner = None
            runner_thread = None
        ts_log('⏸ 已暂停自动钓鱼（连接保持中，按 [空格] 继续）')

    def is_fishing_running() -> bool:
        with runner_lock:
            return runner_thread is not None and runner_thread.is_alive()

    if args.autostart:
        start_fishing()
    else:
        ts_log('当前处于待机状态：请切到三国杀阿超钓鱼界面，按 [空格] 开始钓鱼')

    try:
        with WindowsHighResTimer(1):
            while True:
                running_now = is_fishing_running()
                with runner_lock:
                    phase_key = active_runner.phase[0] if (active_runner and running_now) else 'paused'
                    ceiling = active_runner.tuner.ceiling if active_runner else cfg.fishing.tension_ceiling

                stats_ascii = (
                    f'Cast:{stats.casts} Ok:{stats.caught} Brk:{stats.broke} '
                    f'Red:{stats.hook_red}/{stats.hook_total_measured}'
                )
                cv_key = -1
                if debug_view is not None and debug_view.visible:
                    snap = analyzer.debug_snapshot()
                    cv_key = debug_view.render(
                        snap,
                        is_running=running_now,
                        phase_key=phase_key,
                        ceiling=ceiling,
                        fps=client.fps,
                        capture_ms=client.capture_ms,
                        stats_ascii=stats_ascii,
                    )

                actions = hotkeys.poll(cv_key=cv_key)
                should_quit = False
                for act in actions:
                    if act == 'toggle':
                        if is_fishing_running():
                            stop_fishing()
                        else:
                            start_fishing()
                    elif act == 'menu':
                        if is_fishing_running():
                            stop_fishing()
                        hotkeys.flush_console_input()
                        info_line = (
                            f'实例 #{client.instance_index} | '
                            f'物理 {client.phys_resolution[0]}x{client.phys_resolution[1]}'
                        )
                        need_reconnect, need_reload_hotkey = run_settings_menu(cfg, config_path, info_line)
                        if need_reload_hotkey:
                            hotkeys = HotkeyPoller(global_mode=cfg.hotkey.global_mode, allow_debug=debug_enabled)
                        if need_reconnect:
                            ts_log('正在断开旧连接并重新扫描 MuMu 实例...')
                            client.unbind_callback(analyzer.update_frame)
                            client.close()
                            new_conn = connect_mumu_interactive(
                                cfg, config_path, interactive=interactive, force_pick_instance=True
                            )
                            if new_conn is None:
                                should_quit = True
                                break
                            client, _ = new_conn
                            analyzer.init_for_resolution(*client.resolution)
                            client.bind_callback(analyzer.update_frame)
                            _wait_first_frame()
                            ts_log(
                                f'已切换至 MuMu 实例 #{client.instance_index} | '
                                f'物理 {client.phys_resolution[0]}x{client.phys_resolution[1]} -> '
                                f'识别 {client.resolution[0]}x{client.resolution[1]}'
                            )
                        hotkeys.flush_console_input()
                        print_shortcut_banner(cfg, debug_enabled=debug_enabled)
                        ts_log('已返回待机控制台，按 [空格] 开始钓鱼')
                    elif act == 'debug' and debug_view is not None:
                        shown = debug_view.toggle()
                        ts_log('已打开调试画窗' if shown else '已关闭调试画窗')
                    elif act == 'shot' and debug_view is not None:
                        snap = analyzer.debug_snapshot()
                        saved = debug_view.save_shot(
                            snap,
                            is_running=is_fishing_running(),
                            phase_key=phase_key,
                            ceiling=ceiling,
                            fps=client.fps,
                            capture_ms=client.capture_ms,
                            stats_ascii=stats_ascii,
                        )
                        if saved:
                            ts_log(f'已抓拍诊断画面：{saved[0]} & {saved[1]}')
                        else:
                            ts_log('抓拍失败：尚未收到模拟器画面')
                    elif act == 'quit':
                        should_quit = True
                        break

                if should_quit:
                    break
                if debug_view is None or not debug_view.visible:
                    time.sleep(0.025)
    except KeyboardInterrupt:
        ts_log('收到 Ctrl+C，正在安全退出...')
    finally:
        if is_fishing_running():
            stop_fishing()
        if debug_view is not None:
            debug_view.close()
        client.unbind_callback(analyzer.update_frame)
        analyzer.stop()
        client.close()
        ts_log(f'已安全断开 MuMu IPC。本次战绩：{stats.summary_line()}')

    _pause_if_needed(args.no_pause)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as _exc:
        print(f'\n[异常退出] {_exc}', flush=True)
        _pause_if_needed(False)
        sys.exit(1)
