# -*- coding: utf-8 -*-
"""sgsFishing 离线单元测试套件（不依赖开启模拟器，全面校验核心算法与视觉管线）。"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from src.config import DEFAULT_COORDS, load_adaptive, load_config, save_adaptive, save_config
from src.debug_view import annotate_frame
from src.hotkey import HotkeyPoller
from src.mumu import Direction, TouchController, discover_mumu_install_dir, locate_mumu_sdk, resolve_mumu_root
from src.runner import is_force_frozen
from src.vision.common import ASSETS_DIR, cv_imread
from src.vision.hook import HookTracker, estimate_stop_y, read_gauge_detail
from src.vision.qte import FishingStateDetector, QteDetector, find_tension_marker, read_bar_fill
from src.vision.result import ResultDetector
from src.vision.tension import AdaptiveCeiling, TensionController


def _make_hook_frame(pointer_y: int | None, wings_only: bool = False) -> np.ndarray:
    """合成一张 800x448 含提竿量条（灰轨 + 绿区 + 红心 + 金指针）的 BGR 测试帧。"""
    frame = np.full((448, 800, 3), (45, 55, 40), dtype=np.uint8)
    x0, x1 = 260, 272  # 轨道宽 13px（在 [0.12w, 0.52w] 搜索域内）

    def fill_hsv(y_a: int, y_b: int, xa: int, xb: int, h: int, s: int, v: int) -> None:
        hsv = np.zeros((y_b - y_a, xb - xa, 3), dtype=np.uint8)
        hsv[..., 0] = h
        hsv[..., 1] = s
        hsv[..., 2] = v
        frame[y_a:y_b, xa:xb] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    # 灰色主轨道（H=20, S=40, V=150）
    fill_hsv(100, 340, x0, x1 + 1, 20, 40, 150)
    # 上绿区（170~200）、中间红心（201~226）、下绿区（227~255）
    fill_hsv(170, 201, x0, x1 + 1, 65, 190, 200)
    fill_hsv(201, 227, x0, x1 + 1, 5, 210, 215)
    fill_hsv(227, 256, x0, x1 + 1, 65, 190, 200)

    if pointer_y is not None:
        py0, py1 = pointer_y - 2, pointer_y + 3
        if not wings_only:
            fill_hsv(py0, py1, x0, x1 + 1, 22, 180, 235)
        else:
            # 仅两侧金翼亮起，模拟中央被红心覆盖
            fill_hsv(py0, py1, x0 - 7, x0, 22, 170, 235)
            fill_hsv(py0, py1, x1 + 1, x1 + 8, 22, 170, 235)
    return frame


def test_config_and_adaptive_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / 'config.yaml'
    cfg_file.write_text(
        "mumu:\n  install_dir: 'C:\\Program Files\\Netease\\MuMu'\n  cap_fps: 60\n"
        "fishing:\n  tension_ceiling: 0.84\n  hook_offset_ms: -10\n",
        encoding='utf-8',
    )
    adp_file = tmp_path / 'adaptive_state.yaml'
    save_adaptive({'ceiling': 0.86, 'g': 0.021, 'd': 0.17, 'L': 0.13, 'hook_lat': 0.042, 'hook_rev': 2.0}, adp_file)
    cfg = load_config(cfg_file, adp_file)
    assert cfg.mumu.cap_fps == 60
    assert cfg.fishing.tension_ceiling == 0.84
    assert cfg.fishing.hook_offset_ms == -10.0
    assert cfg.adaptive['ceiling'] == 0.86
    assert load_adaptive(adp_file)['hook_lat'] == 0.042


def test_locate_mumu_sdk_supports_nx15_and_local(tmp_path: Path) -> None:
    # 模拟 Android 15 路径探测
    fake_dll = tmp_path / 'nx_device' / '15.0' / 'shell' / 'sdk' / 'external_renderer_ipc.dll'
    fake_dll.parent.mkdir(parents=True)
    fake_dll.write_bytes(b'stub')
    dll, mgr = locate_mumu_sdk(tmp_path)
    assert dll == fake_dll
    assert mgr is None

    # 模拟从嵌套 MuMuNxDevice.exe 回溯到同时含 nx_main/MuMuManager.exe 的根目录
    fake_exe = tmp_path / 'nx_device' / '15.0' / 'shell' / 'MuMuNxDevice.exe'
    fake_exe.write_bytes(b'exe')
    fake_main_dll = tmp_path / 'nx_main' / 'sdk' / 'external_renderer_ipc.dll'
    fake_main_dll.parent.mkdir(parents=True)
    fake_main_dll.write_bytes(b'dll')
    fake_mgr = tmp_path / 'nx_main' / 'MuMuManager.exe'
    fake_mgr.write_bytes(b'mgr')

    resolved = resolve_mumu_root(f'"{fake_exe}"')
    assert resolved is not None
    root, r_dll, r_mgr = resolved
    assert root == tmp_path
    assert r_dll == fake_main_dll
    assert r_mgr == fake_mgr

    # 显式有效目录应被 discover_mumu_install_dir 直接识别
    disc = discover_mumu_install_dir(tmp_path)
    assert disc is not None
    assert disc.install_dir == tmp_path
    assert disc.source == '配置文件指定'


def test_save_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / 'config.yaml'
    cfg = load_config(cfg_file, tmp_path / 'adaptive_state.yaml')
    cfg.mumu.install_dir = 'auto'
    cfg.fishing.max_casts = 25
    cfg.fishing.tension_ceiling = 0.91
    cfg.fishing.auto_switch_bait = False
    cfg.hotkey.global_mode = True
    save_config(cfg, cfg_file)

    reloaded = load_config(cfg_file, tmp_path / 'adaptive_state.yaml')
    assert reloaded.mumu.install_dir == 'auto'
    assert reloaded.fishing.max_casts == 25
    assert abs(reloaded.fishing.tension_ceiling - 0.91) < 1e-6
    assert reloaded.fishing.auto_switch_bait is False
    assert reloaded.hotkey.global_mode is True


def test_touch_controller_scales_coordinates_and_qte() -> None:
    events: list[tuple[str, int, int]] = []

    def down(x: int, y: int, tid: int) -> None:
        events.append(('down', x, y))

    def up(tid: int) -> None:
        events.append(('up', tid, 0))

    ctrl = TouchController(
        down_fn=down,
        up_fn=up,
        vision_res_fn=lambda: (800, 450),
        phys_res_fn=lambda: (1600, 900),
        coords=DEFAULT_COORDS,
        default_jitter=0,
    )
    ctrl.click_pixel(400, 225, hold_sec=0.0)
    assert events[0] == ('down', 800, 450)
    assert events[1][0] == 'up'

    events.clear()
    ctrl.drag_rel([0.5, 0.5], Direction.UP, distance_px=100, step_length=25, step_delay=0.0)
    downs = [e for e in events if e[0] == 'down']
    assert len(downs) >= 5
    assert downs[-1][2] < downs[0][2]  # 向上滑动 y 减小

    events.clear()
    ctrl.tap_qte_sequence(['up', 'feng', 'dian'], hold_sec=0.0, gap_sec=0.0)
    assert len([e for e in events if e[0] == 'down']) == 3


def test_hook_gauge_detection_core_and_wings() -> None:
    # 1) 中央核心指针
    frm_core = _make_hook_frame(pointer_y=145, wings_only=False)
    ptr, zones, x_span = read_gauge_detail(frm_core)
    assert ptr is not None and abs(ptr - 145.0) <= 3.0
    assert len(zones) == 2
    assert x_span is not None and 258 <= x_span[0] <= 262

    # 2) 红心区域仅两侧金翼可见
    frm_wing = _make_hook_frame(pointer_y=214, wings_only=True)
    ptr_w, zones_w, _ = read_gauge_detail(frm_wing)
    assert ptr_w is not None and abs(ptr_w - 214.0) <= 3.0
    assert len(zones_w) == 2


def test_hook_tracker_prediction_and_stop_estimation() -> None:
    tracker = HookTracker(latency=0.040)
    zones = [(170, 200), (226, 255)]  # 红心 200~226，中心 213.0
    speed = 250.0  # px/s 下行
    t0 = 10.0
    # 连续喂入 4 帧，指针从 120 向下移动
    for i in range(4):
        t = t0 + i * 0.033
        y = 120.0 + speed * (t - t0)
        dec = tracker.feed(t, y, zones, height=448)
        assert dec == ''

    assert tracker.fire_at is not None
    expected_fire = t0 + (213.0 - 120.0) / speed - 0.040
    assert abs(tracker.fire_at - expected_fire) < 0.015
    assert tracker.due(tracker.fire_at - 0.005) == ''
    assert tracker.due(tracker.fire_at + 0.001) == 'perfect'

    # 检验末段停稳落点提取（忽略中途短暂两帧重复）
    samples = [
        (10.30, 190.0),
        (10.33, 200.0),
        (10.36, 200.0),  # 中途偶发重复帧
        (10.39, 212.5),
        (10.42, 213.0),
        (10.45, 212.8),
    ]
    y_stop = estimate_stop_y(samples, click_t=10.32, speed=250.0, height=448)
    assert y_stop is not None and abs(y_stop - 212.8) <= 0.5


def test_tension_controller_and_adaptive_ceiling() -> None:
    ctl = TensionController(ceiling=0.84)
    ctl.load_model({'g': 0.020, 'd': 0.18, 'L': 0.12, 'L_mean': 0.10})
    ctl.reset(0.84)

    t = 100.0
    ctl.on_frame(t, 0.30)
    assert ctl.allow(t + 0.02) is True
    ctl.on_click(t + 0.02, pressed_at=t + 0.01)

    # 高张力贴近上限时必须阻止点击防断线
    ctl.on_frame(t + 0.10, 0.83)
    assert ctl.allow(t + 0.11) is False

    # 画面停更超过 0.45s 时禁止盲点
    assert ctl.allow(t + 0.70) is False

    tuner = AdaptiveCeiling(nominal=0.86, ceiling=0.82)
    c1, _ = tuner.on_result(caught=True, max_force=0.83, overshoots=0)
    assert abs(c1 - 0.85) < 1e-6
    c2, _ = tuner.on_result(caught=False, max_force=0.94, overshoots=3)
    assert abs(c2 - 0.78) < 1e-6

    # 高区间（>=0.88）精细 +0.01 探顶、触边保持与断线锁边界
    hi = AdaptiveCeiling(nominal=0.94, ceiling=0.90)
    h1, _ = hi.on_result(caught=True, max_force=0.915, overshoots=0)
    assert abs(h1 - 0.91) < 1e-6
    h2, _ = hi.on_result(caught=True, max_force=0.94, overshoots=0)  # 超过 0.935 边缘，保持不变
    assert abs(h2 - 0.91) < 1e-6
    h3, _ = hi.on_result(caught=True, max_force=0.925, overshoots=0)
    assert abs(h3 - 0.92) < 1e-6
    h4, _ = hi.on_result(caught=False, max_force=0.955, overshoots=1)
    assert abs(h4 - 0.89) < 1e-6
    assert hi.break_cap is not None and abs(hi.break_cap - 0.91) < 1e-6
    # 锁边界后最高回探到 0.91 不再重蹈 0.92 断线
    for _ in range(5):
        hi.on_result(caught=True, max_force=hi.ceiling + 0.01, overshoots=0)
    assert abs(hi.ceiling - 0.91) < 1e-6


def test_is_force_frozen_distinguishes_burst_cutscene_from_active_fight() -> None:
    # 爆发演出期间张力定格（允许 ±1px 约 0.003 的轻微抖动）
    frozen = [(10.0 + i * 0.033, 0.88 + (0.003 if i % 3 == 0 else 0.0)) for i in range(14)]
    assert is_force_frozen(frozen, now=10.44) is True

    # 正常遛鱼期间张力有衰减与点击锯齿波动（> 0.02），不应误判冻结
    active = [(10.0 + i * 0.033, 0.88 - 0.004 * (i % 6) + (0.03 if i % 6 == 0 else 0.0)) for i in range(14)]
    assert is_force_frozen(active, now=10.44) is False

    # 采样时长不足 0.30s 时保持保守返回 False
    short = [(10.30 + i * 0.033, 0.88) for i in range(6)]
    assert is_force_frozen(short, now=10.48) is False


def test_bar_fill_and_marker_detection() -> None:
    frame = np.full((450, 800, 3), (40, 40, 40), dtype=np.uint8)
    # 在张力条区域绘制 60% 亮填充，并在 80% 处绘制暗竖针 + 右侧亮边
    tl, br = (248, 27), (556, 60)
    width = br[0] - tl[0]
    fill_end = tl[0] + int(width * 0.60)
    frame[tl[1]:br[1], tl[0]:fill_end] = (60, 230, 230)  # 高亮度 V=230
    frame[tl[1]:br[1], fill_end:br[0]] = (95, 95, 95)    # 未填充低亮轨道 V=95

    fill = read_bar_fill(frame, tl, br)
    assert abs(fill - 0.60) < 0.03

    # 竖针：x 处 V<125，右侧亮边 V>130
    mx = tl[0] + int(width * 0.80)
    frame[tl[1]:br[1], mx] = (80, 80, 80)
    frame[tl[1]:br[1], mx + 1:mx + 5] = (180, 180, 180)
    marker = find_tension_marker(frame, tl, br)
    assert marker is not None and abs(marker - 0.80) < 0.03


def test_qte_sequence_recognition_on_bright_and_dark_frames() -> None:
    qte = QteDetector(width=800, conf=0.65)
    tl, br = (130, 50), (670, 130)
    seq = ['up', 'feng', 'left', 'dian', 'right']

    for bg_val in (180, 22):  # 同时测试亮色背景与暗色鱼塘背景
        frame = np.full((450, 800, 3), bg_val, dtype=np.uint8)
        for idx, name in enumerate(seq):
            tpl = qte.gray_tpls[name]
            th, tw = tpl.shape[:2]
            x = tl[0] + 25 + idx * (tw + 35)
            y = tl[1] + 20
            frame[y:y + th, x:x + tw] = cv2.cvtColor(tpl, cv2.COLOR_GRAY2BGR)
        assert qte.detect_active(frame, tl, br) is True
        recognized = qte.match_sequence(frame, tl, br)
        assert recognized == seq


def test_result_and_state_detectors_on_synthetic_frames() -> None:
    res_det = ResultDetector(800, 448)
    state_det = FishingStateDetector(800, 448)

    # 1) 待抛竿按钮识别
    cast_frame = np.full((448, 800, 3), 50, dtype=np.uint8)
    cast_tpl = res_det.templates['cast_btn']
    th, tw = cast_tpl.shape[:2]
    cast_frame[340:340 + th, 620:620 + tw] = cast_tpl
    pt = res_det.cast_ready(cast_frame)
    assert pt is not None and abs(pt[0] - (620 + tw // 2)) <= 2

    # 2) 上鱼结算识别
    caught_frame = np.full((448, 800, 3), 30, dtype=np.uint8)
    again_tpl = res_det.templates['again']
    price_tpl = res_det.templates['price']
    caught_frame[350:350 + again_tpl.shape[0], 540:540 + again_tpl.shape[1]] = again_tpl
    caught_frame[260:260 + price_tpl.shape[0], 300:300 + price_tpl.shape[1]] = price_tpl
    outcome, center = res_det.detect(caught_frame)
    assert outcome == 'caught' and center is not None

    # 3) 断线结算识别
    broke_frame = np.full((448, 800, 3), 30, dtype=np.uint8)
    broke_tpl = res_det.templates['broke']
    broke_frame[350:350 + again_tpl.shape[0], 560:560 + again_tpl.shape[1]] = again_tpl
    broke_frame[120:120 + broke_tpl.shape[0], 310:310 + broke_tpl.shape[1]] = broke_tpl
    outcome_b, _ = res_det.detect(broke_frame)
    assert outcome_b == 'broke'

    # 4) 缺饵弹窗与多「使用」按钮排序
    bait_frame = np.full((448, 800, 3), 40, dtype=np.uint8)
    be_tpl = res_det.templates['bait_empty']
    bu_tpl = res_det.templates['bait_use']
    bait_frame[80:80 + be_tpl.shape[0], 220:220 + be_tpl.shape[1]] = be_tpl
    bait_frame[240:240 + bu_tpl.shape[0], 500:500 + bu_tpl.shape[1]] = bu_tpl
    bait_frame[170:170 + bu_tpl.shape[0], 500:500 + bu_tpl.shape[1]] = bu_tpl
    assert res_det.bait_empty(bait_frame) is True
    btns = res_det.bait_use_buttons(bait_frame)
    assert len(btns) == 2 and btns[0][1] < btns[1][1]

    # 5) 左上角沙漏识别（且排除中间位置干扰）
    fight_frame = np.full((448, 800, 3), 25, dtype=np.uint8)
    fh, fw = state_det.finish_tpl.shape[:2]
    fight_frame[30:30 + fh, 280:280 + fw] = state_det.finish_tpl  # 中间区域不应触发
    assert state_det.is_fighting(fight_frame) is False
    fight_frame[25:25 + fh, 30:30 + fw] = state_det.finish_tpl    # 左上角触发
    assert state_det.is_fighting(fight_frame) is True


def test_debug_annotate_and_hotkey_decoding() -> None:
    frame = _make_hook_frame(pointer_y=210, wings_only=False)
    snap = {
        'frame': frame,
        'force': 0.78,
        'burst': 0.92,
        'marker': 0.80,
        'in_fight': True,
        'in_kill': True,
        'kill_res': ['up', 'feng'],
        'is_swing': True,
        'swing_box': ((100, 300), (180, 330)),
        'tension_box': ((248, 27), (556, 60)),
        'burst_box': ((232, 63), (568, 75)),
        'qte_box': ((130, 50), (670, 130)),
        'hook_pointer': 210.0,
        'hook_zones': ((170, 200), (226, 255)),
        'hook_x': (260, 272),
    }
    out = annotate_frame(
        frame,
        snap,
        is_running=True,
        phase_text='fight',
        ceiling=0.85,
        fps=30.0,
        capture_ms=1.4,
        stats_line='Cast:3 Ok:2 Brk:0 Red:2/3',
    )
    assert out.shape == frame.shape

    hk = HotkeyPoller(global_mode=False)
    assert hk.decode_cv_key(32) == 'toggle'
    assert hk.decode_cv_key(32) is None  # 去抖生效
    assert hk.decode_cv_key(ord('m')) == 'menu'
    assert hk.decode_cv_key(0x780000) == 'debug'
    assert hk.decode_cv_key(0x790000) == 'shot'
    assert hk.decode_cv_key(27) == 'quit'

    # 普通模式关闭调试快捷键后，不应触发 debug / shot，但保留 toggle / menu / quit
    hk_user = HotkeyPoller(global_mode=False, allow_debug=False)
    assert hk_user.decode_cv_key(0x780000) is None
    assert hk_user.decode_cv_key(0x790000) is None
    assert hk_user.decode_cv_key(ord('d')) is None
    assert hk_user.decode_cv_key(ord('m')) == 'menu'
    assert hk_user.decode_cv_key(32) == 'toggle'
    assert hk_user.decode_cv_key(27) == 'quit'
