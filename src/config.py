# -*- coding: utf-8 -*-
"""配置与跨竿自学习状态加载/原子持久化。"""
from __future__ import annotations

import copy
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

IS_FROZEN = bool(getattr(sys, 'frozen', False))
BUNDLE_ROOT = (
    Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent)).resolve()
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
APP_ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent.parent
PROJECT_ROOT = APP_ROOT
ASSETS_ROOT = BUNDLE_ROOT / 'assets'

DEFAULT_CONFIG_PATH = APP_ROOT / 'config.yaml'
DEFAULT_EXAMPLE_CONFIG_PATH = (
    APP_ROOT / 'config.example.yaml'
    if (APP_ROOT / 'config.example.yaml').is_file()
    else BUNDLE_ROOT / 'config.example.yaml'
)
DEFAULT_ADAPTIVE_PATH = APP_ROOT / 'adaptive_state.yaml'

DEFAULT_COORDS: dict[str, Any] = {
    'cast': [0.8083, 0.8375],
    'reel': [0.8483, 0.8075],
    'tension_tl': [0.3100, 0.0600],
    'tension_br': [0.6950, 0.1330],
    'burst_tl': [0.2900, 0.1400],
    'burst_br': [0.7100, 0.1667],
    'qte_tl': [0.1625, 0.1111],
    'qte_br': [0.8375, 0.2889],
    'swing_fallback': [0.1600, 0.7800],
    'qte_keys': {
        'up': [0.1854, 0.6111],
        'down': [0.1854, 0.8479],
        'left': [0.1124, 0.7347],
        'right': [0.2584, 0.7347],
        'feng': [0.8090, 0.6121],
        'huo': [0.7416, 0.7347],
        'lei': [0.8090, 0.8479],
        'dian': [0.8764, 0.7347],
    },
}


@dataclass
class MuMuConfig:
    install_dir: str = 'auto'
    instance_index: int = 0
    cap_fps: int = 30
    vision_width: int = 800


@dataclass
class FishingConfig:
    max_casts: int = 0
    auto_tune: bool = True
    tension_ceiling: float = 0.93
    burst_force: float = 0.80
    fast_ramp: bool = True
    hook_offset_ms: float = 0.0
    hook_fallback_timeout: float = 12.0
    cast_wait: float = 1.0
    auto_switch_bait: bool = True
    qte_conf: float = 0.65
    save_unknown: bool = False


@dataclass
class HotkeyConfig:
    global_mode: bool = False


@dataclass
class DebugConfig:
    show_window: bool = False
    shot_dir: str = 'debug_shots'


@dataclass
class AppConfig:
    mumu: MuMuConfig = field(default_factory=MuMuConfig)
    fishing: FishingConfig = field(default_factory=FishingConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    debug: DebugConfig = field(default_factory=DebugConfig)
    coords: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_COORDS))
    adaptive: dict[str, float] = field(default_factory=dict)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _merge_coords(raw: dict[str, Any] | None) -> dict[str, Any]:
    coords = copy.deepcopy(DEFAULT_COORDS)
    if not isinstance(raw, dict):
        return coords
    for k, v in raw.items():
        if k == 'qte_keys' and isinstance(v, dict):
            for qk, qv in v.items():
                if qk in coords['qte_keys'] and isinstance(qv, (list, tuple)) and len(qv) == 2:
                    coords['qte_keys'][qk] = [float(qv[0]), float(qv[1])]
        elif k in coords and isinstance(v, (list, tuple)) and len(v) == 2:
            coords[k] = [float(v[0]), float(v[1])]
    return coords


def load_adaptive(path: Path | str = DEFAULT_ADAPTIVE_PATH) -> dict[str, float]:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding='utf-8')) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    valid = ('ceiling', 'g', 'd', 'L', 'L_mean', 'hook_lat', 'hook_rev')
    out: dict[str, float] = {}
    for k in valid:
        if k in data:
            try:
                out[k] = float(data[k])
            except (TypeError, ValueError):
                pass
    return out


def save_adaptive(adaptive: dict[str, float], path: Path | str = DEFAULT_ADAPTIVE_PATH) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            'w', dir=str(p.parent), encoding='utf-8', delete=False, suffix='.tmp'
        ) as fh:
            tmp_name = fh.name
            yaml.safe_dump(dict(adaptive), fh, allow_unicode=True, sort_keys=False)
        os.replace(tmp_name, p)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return p


def load_config(
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    adaptive_path: Path | str = DEFAULT_ADAPTIVE_PATH,
) -> AppConfig:
    p = Path(config_path)
    if not p.is_file() and p.resolve() == DEFAULT_CONFIG_PATH.resolve() and DEFAULT_EXAMPLE_CONFIG_PATH.is_file():
        p = DEFAULT_EXAMPLE_CONFIG_PATH
    raw: dict[str, Any] = {}
    if p.is_file():
        loaded = yaml.safe_load(p.read_text(encoding='utf-8'))
        if isinstance(loaded, dict):
            raw = loaded

    m_raw = raw.get('mumu') or {}
    f_raw = raw.get('fishing') or {}
    h_raw = raw.get('hotkey') or {}
    d_raw = raw.get('debug') or {}

    mumu = MuMuConfig(
        install_dir=str(m_raw.get('install_dir', MuMuConfig.install_dir)),
        instance_index=max(0, int(m_raw.get('instance_index', MuMuConfig.instance_index))),
        cap_fps=int(_clamp(m_raw.get('cap_fps', MuMuConfig.cap_fps), 10, 120)),
        vision_width=int(_clamp(m_raw.get('vision_width', MuMuConfig.vision_width), 640, 1920)),
    )
    fishing = FishingConfig(
        max_casts=max(0, int(f_raw.get('max_casts', FishingConfig.max_casts))),
        auto_tune=bool(f_raw.get('auto_tune', FishingConfig.auto_tune)),
        tension_ceiling=_clamp(f_raw.get('tension_ceiling', FishingConfig.tension_ceiling), 0.55, 0.94),
        burst_force=_clamp(f_raw.get('burst_force', FishingConfig.burst_force), 0.50, 0.95),
        fast_ramp=bool(f_raw.get('fast_ramp', FishingConfig.fast_ramp)),
        hook_offset_ms=_clamp(f_raw.get('hook_offset_ms', FishingConfig.hook_offset_ms), -150.0, 150.0),
        hook_fallback_timeout=_clamp(
            f_raw.get('hook_fallback_timeout', FishingConfig.hook_fallback_timeout), 3.0, 30.0
        ),
        cast_wait=_clamp(f_raw.get('cast_wait', FishingConfig.cast_wait), 0.2, 10.0),
        auto_switch_bait=bool(f_raw.get('auto_switch_bait', FishingConfig.auto_switch_bait)),
        qte_conf=_clamp(f_raw.get('qte_conf', FishingConfig.qte_conf), 0.45, 0.95),
        save_unknown=bool(f_raw.get('save_unknown', FishingConfig.save_unknown)),
    )
    hotkey = HotkeyConfig(global_mode=bool(h_raw.get('global_mode', HotkeyConfig.global_mode)))
    debug = DebugConfig(
        show_window=bool(d_raw.get('show_window', DebugConfig.show_window)),
        shot_dir=str(d_raw.get('shot_dir', DebugConfig.shot_dir)),
    )
    coords = _merge_coords(raw.get('coords'))
    adaptive = load_adaptive(adaptive_path)
    return AppConfig(
        mumu=mumu,
        fishing=fishing,
        hotkey=hotkey,
        debug=debug,
        coords=coords,
        adaptive=adaptive,
    )


def save_config(cfg: AppConfig, path: Path | str = DEFAULT_CONFIG_PATH) -> Path:
    """将当前配置原子写入 YAML 文件。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        'mumu': {
            'install_dir': str(cfg.mumu.install_dir or 'auto'),
            'instance_index': int(cfg.mumu.instance_index),
            'cap_fps': int(cfg.mumu.cap_fps),
            'vision_width': int(cfg.mumu.vision_width),
        },
        'fishing': {
            'max_casts': int(cfg.fishing.max_casts),
            'auto_tune': bool(cfg.fishing.auto_tune),
            'tension_ceiling': round(float(cfg.fishing.tension_ceiling), 4),
            'burst_force': round(float(cfg.fishing.burst_force), 4),
            'fast_ramp': bool(cfg.fishing.fast_ramp),
            'hook_offset_ms': round(float(cfg.fishing.hook_offset_ms), 2),
            'hook_fallback_timeout': round(float(cfg.fishing.hook_fallback_timeout), 2),
            'cast_wait': round(float(cfg.fishing.cast_wait), 2),
            'auto_switch_bait': bool(cfg.fishing.auto_switch_bait),
            'qte_conf': round(float(cfg.fishing.qte_conf), 3),
            'save_unknown': bool(cfg.fishing.save_unknown),
        },
        'hotkey': {
            'global_mode': bool(cfg.hotkey.global_mode),
        },
        'debug': {
            'show_window': bool(cfg.debug.show_window),
            'shot_dir': str(cfg.debug.shot_dir),
        },
        'coords': copy.deepcopy(cfg.coords),
    }
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            'w', dir=str(p.parent), encoding='utf-8', delete=False, suffix='.tmp'
        ) as fh:
            tmp_name = fh.name
            yaml.safe_dump(payload, fh, allow_unicode=True, sort_keys=False)
        os.replace(tmp_name, p)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return p
