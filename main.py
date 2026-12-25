# -*- coding: utf-8 -*-
"""三国杀「阿超钓鱼」MuMu Nx 专版极简 CLI 入口。"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from src.config import DEFAULT_ADAPTIVE_PATH, DEFAULT_CONFIG_PATH, AppConfig, load_config, save_adaptive
from src.debug_view import DebugView
from src.hotkey import HotkeyPoller
from src.mumu import MuMuClient, WindowsHighResTimer, locate_mumu_sdk, query_mumu_instances
from src.runner import FishingRunner, SessionStats
from src.vision.analyzer import FrameAnalyzer
from src.vision.common import ASSETS_DIR, cv_imread
from src.vision.qte import QTE_FILES
from src.vision.result import TEMPLATE_FILES


def ts_log(msg: str) -> None:
    now = datetime.now().strftime('%H:%M:%S')
    print(f'[{now}] {msg}', flush=True)


def run_selfcheck(cfg: AppConfig) -> int:
    """离线+本机环境自检（检查模板资产、MuMu SDK 与运行中实例）。"""
    print('=== sgsFishing 环境自检 ===')
    expected = sorted({f for _, f in QTE_FILES} | set(TEMPLATE_FILES.values()) | {'finish.png', 'swing.png'})
    missing = []
    for name in expected:
        p = ASSETS_DIR / name
        if not p.is_file():
            missing.append(name)
        else:
            cv_imread(p)
    if missing:
        print(f'[FAIL] 缺少模板文件: {missing}')
        return 1
    print(f'[OK] 视觉模板完整（共 {len(expected)} 张）')

    dll_path, mgr_path = locate_mumu_sdk(cfg.mumu.install_dir)
    if dll_path is None:
        print(f'[FAIL] 未找到 external_renderer_ipc.dll（安装目录: {cfg.mumu.install_dir}）')
        return 1
    print(f'[OK] MuMu IPC DLL: {dll_path}')
    print(f'[OK] MuMuManager : {mgr_path or "未找到（将直接按索引连接）"}')

    instances = query_mumu_instances(mgr_path)
    if not instances:
        print('[INFO] 当前未查询到运行中的 MuMu 实例（若尚未打开模拟器属正常）')
    else:
        for it in instances:
            idx = it.get('index', '?')
            name = it.get('name', '')
            started = it.get('is_android_started', False)
            port = it.get('adb_port', '-')
            print(f'[INFO] 实例 #{idx} ({name}) | 运行中={started} | adb_port={port}')
    print('=== 自检完成 ===')
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='三国杀「阿超钓鱼」MuMu Nx 专版极简控制台')
    p.add_argument('--config', default=str(DEFAULT_CONFIG_PATH), help='配置文件路径（默认 config.yaml）')
    p.add_argument('--debug', action='store_true', help='启动时自动打开 OpenCV 实时调试画窗')
    p.add_argument('--autostart', action='store_true', help='连接 MuMu 后无需按空格直接开钓')
    p.add_argument('--max-casts', type=int, default=None, help='覆盖最大钓鱼竿数（0 表示不限）')
    p.add_argument('--global-hotkey', action='store_true', help='开启系统级全局热键（切窗也可按空格启停）')
    p.add_argument('--check', action='store_true', help='仅做模板与本机 MuMu 环境自检并退出')
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg = load_config(args.config, DEFAULT_ADAPTIVE_PATH)
    if args.debug:
        cfg.debug.show_window = True
    if args.max_casts is not None:
        cfg.fishing.max_casts = max(0, int(args.max_casts))
    if args.global_hotkey:
        cfg.hotkey.global_mode = True

    if args.check:
        return run_selfcheck(cfg)

    ts_log('正在连接 MuMu Nx 原生 IPC ...')
    client = MuMuClient(
        install_dir=cfg.mumu.install_dir,
        instance_index=cfg.mumu.instance_index,
        cap_fps=cfg.mumu.cap_fps,
        vision_width=cfg.mumu.vision_width,
        coords=cfg.coords,
    )

    try:
        client.connect()
    except Exception as exc:
        ts_log(f'连接失败：{exc}')
        return 1

    analyzer = FrameAnalyzer(cfg.coords, qte_conf=cfg.fishing.qte_conf)
    analyzer.init_for_resolution(*client.resolution)
    client.bind_callback(analyzer.update_frame)
    analyzer.start()

    # 等待首帧到达
    t0 = time.perf_counter()
    while analyzer.latest_frame() is None and (time.perf_counter() - t0) < 3.0:
        time.sleep(0.02)

    ts_log(
        f'已连接 MuMu 实例 #{client.instance_index} | '
        f'物理 {client.phys_resolution[0]}x{client.phys_resolution[1]} -> '
        f'识别 {client.resolution[0]}x{client.resolution[1]} | 目标 {client.cap_fps}fps'
    )
    mode_tip = '全局生效' if cfg.hotkey.global_mode else '控制台/调试窗聚焦生效（防切窗打字误触）'
    print('------------------------------------------------------------------')
    print(f'快捷键（{mode_tip}）：')
    print('  [空格 Space] 开始 / 暂停自动钓鱼')
    print('  [F9  或  D] 开关 OpenCV 实时调试画窗')
    print('  [F10 或  S] 抓拍诊断画面到 debug_shots/')
    print('  [Esc 或  Q] 安全退出（或 Ctrl+C）')
    print('------------------------------------------------------------------', flush=True)

    stats = SessionStats()
    debug_view = DebugView(shot_dir=cfg.debug.shot_dir)
    if cfg.debug.show_window:
        debug_view.open()
    hotkeys = HotkeyPoller(global_mode=cfg.hotkey.global_mode)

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
            ts_log('▶ 开始自动钓鱼（再按 [空格] 暂停）')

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
                if debug_view.visible:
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
                    elif act == 'debug':
                        shown = debug_view.toggle()
                        ts_log('已打开调试画窗' if shown else '已关闭调试画窗')
                    elif act == 'shot':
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
                if not debug_view.visible:
                    time.sleep(0.025)
    except KeyboardInterrupt:
        ts_log('收到 Ctrl+C，正在安全退出...')
    finally:
        if is_fishing_running():
            stop_fishing()
        debug_view.close()
        client.unbind_callback(analyzer.update_frame)
        analyzer.stop()
        client.close()
        ts_log(f'已安全断开 MuMu IPC。本次战绩：{stats.summary_line()}')

    return 0


if __name__ == '__main__':
    sys.exit(main())
