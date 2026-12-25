# -*- coding: utf-8 -*-
"""事件驱动的后台逐帧视觉分析器。"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from src.vision.common import CoordMapper
from src.vision.hook import read_gauge_detail
from src.vision.qte import FishingStateDetector, QteDetector, find_tension_marker, read_bar_fill


@dataclass(frozen=True)
class HookSample:
    version: int
    frame_time: float
    pointer: float | None
    zones: tuple[tuple[int, int], ...]
    x_span: tuple[int, int] | None


class FrameAnalyzer:
    """后台逐帧识别线程：事件唤醒零轮询抖动 + 按阶段按需计算降 CPU。"""

    def __init__(self, coords: dict[str, Any], qte_conf: float = 0.65):
        self.coords = coords
        self.qte_conf = float(qte_conf)

        self.region: tuple[int, int] | None = None
        self.mapper: CoordMapper | None = None
        self.state_det: FishingStateDetector | None = None
        self.qte_det: QteDetector | None = None

        self.tension_tl: tuple[int, int] | None = None
        self.tension_br: tuple[int, int] | None = None
        self.burst_tl: tuple[int, int] | None = None
        self.burst_br: tuple[int, int] | None = None
        self.qte_tl: tuple[int, int] | None = None
        self.qte_br: tuple[int, int] | None = None

        self._initialized = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._frame_event = threading.Event()
        self._image_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._image: np.ndarray | None = None
        self.frame_version: int = 0
        self.capture_time: float = 0.0
        self.frame_time: float = 0.0
        self.processed_version: int = 0

        self.kill_watch: bool = False
        self.marker: float | None = None
        self.is_swing: bool = False
        self._last_fish_seen: float = 0.0

        self._start_fish: bool = False
        self._start_kill: bool = False
        self._force: float = 0.0
        self._burst: float = 0.0
        self._kill_res: list[str] | None = None
        self._hook_sample = HookSample(0, 0.0, None, (), None)

    @property
    def force(self) -> float:
        with self._state_lock:
            return self._force

    @property
    def burst(self) -> float:
        with self._state_lock:
            return self._burst

    @property
    def start_fish(self) -> bool:
        with self._state_lock:
            return self._start_fish

    @property
    def start_kill(self) -> bool:
        with self._state_lock:
            return self._start_kill

    @property
    def kill_res(self) -> list[str] | None:
        with self._state_lock:
            return list(self._kill_res) if self._kill_res else None

    @property
    def hook_sample(self) -> HookSample:
        return self._hook_sample

    @property
    def swing_rel(self) -> list[float]:
        if self.state_det is not None and self.state_det.swing_rel is not None:
            return list(self.state_det.swing_rel)
        return list(self.coords.get('swing_fallback', [0.16, 0.78]))

    def latest_frame(self) -> np.ndarray | None:
        with self._image_lock:
            return self._image

    def init_for_resolution(self, width: int, height: int) -> None:
        if self._initialized and self.region == (width, height):
            return
        self.region = (int(width), int(height))
        self.mapper = CoordMapper(width, height)
        self.tension_tl = self.mapper.to_px(*self.coords['tension_tl'])
        self.tension_br = self.mapper.to_px(*self.coords['tension_br'])
        self.burst_tl = self.mapper.to_px(*self.coords['burst_tl'])
        self.burst_br = self.mapper.to_px(*self.coords['burst_br'])
        self.qte_tl = self.mapper.to_px(*self.coords['qte_tl'])
        self.qte_br = self.mapper.to_px(*self.coords['qte_br'])
        self.state_det = FishingStateDetector(width, height)
        self.qte_det = QteDetector(width, conf=self.qte_conf)
        self._initialized = True

    def update_frame(self, frame: np.ndarray | None, cap_t: float | None = None) -> None:
        if frame is None:
            return
        now = time.perf_counter() if cap_t is None else float(cap_t)
        h, w = frame.shape[:2]
        with self._image_lock:
            if not self._initialized or self.region != (w, h):
                self.init_for_resolution(w, h)
            self._image = frame
            self.capture_time = now
            self.frame_version += 1
        self._frame_event.set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name='frame-analyzer', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._frame_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _loop(self) -> None:
        count = 0
        last_ver = -1
        while self._running:
            with self._image_lock:
                frame = self._image
                ver = self.frame_version
                cap_t = self.capture_time
            if frame is None or ver == last_ver or not self._initialized:
                self._frame_event.wait(timeout=0.05)
                self._frame_event.clear()
                continue
            last_ver = ver
            count += 1
            try:
                self._process_one(frame, ver, cap_t, count)
            except Exception:
                pass
            if count >= 60:
                count = 0

    def _process_one(self, frame: np.ndarray, ver: int, cap_t: float, count: int) -> None:
        assert self.state_det is not None
        assert self.qte_det is not None
        assert self.tension_tl is not None and self.tension_br is not None
        assert self.burst_tl is not None and self.burst_br is not None
        assert self.qte_tl is not None and self.qte_br is not None

        if count % 2 == 1 or self.kill_watch:
            in_fight = self.state_det.is_fighting(frame)
            now_f = time.perf_counter()
            if in_fight:
                self._last_fish_seen = now_f
            # 沙漏刚消失后保留 6 秒窗口持续监听斩杀界面，防漏检 QTE
            check_kill = (
                in_fight
                or self._start_fish
                or self._start_kill
                or self.kill_watch
                or (now_f - self._last_fish_seen) < 6.0
            )
            in_kill = self.qte_det.detect_active(frame, self.qte_tl, self.qte_br) if check_kill else False
            with self._state_lock:
                self._start_fish = in_fight
                if in_kill and not self._start_kill:
                    self._kill_res = None
                self._start_kill = in_kill

        gray: np.ndarray | None = None
        ptr: float | None = None
        zones: list[tuple[int, int]] = []
        x_span: tuple[int, int] | None = None

        if self._start_fish:
            if self.marker is None:
                self.marker = find_tension_marker(frame, self.tension_tl, self.tension_br)
            force = read_bar_fill(frame, self.tension_tl, self.tension_br)
            burst = read_bar_fill(frame, self.burst_tl, self.burst_br)
            with self._state_lock:
                self._force = force
                self._burst = burst
            if self.state_det.swing_box is None:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                self.state_det.locate_swing(gray)
            elif count % 5 == 0:
                self.is_swing = self.state_det.is_swing_lit(frame)
                if self.is_swing:
                    with self._state_lock:
                        self._start_fish = True
        else:
            ptr, zones, x_span = read_gauge_detail(frame)

        if self._start_kill:
            if gray is None:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            seq = self.qte_det.match_sequence(gray, self.qte_tl, self.qte_br)
            with self._state_lock:
                self._kill_res = seq

        ft = cap_t if cap_t > 0 else time.perf_counter()
        self.frame_time = ft
        self._hook_sample = HookSample(ver, ft, ptr, tuple(zones), x_span)
        self.processed_version = ver

    def debug_snapshot(self) -> dict[str, Any]:
        """供 OpenCV 调试画窗读取的线程安全叠加数据。"""
        with self._image_lock:
            frame = None if self._image is None else self._image.copy()
        with self._state_lock:
            force = self._force
            burst = self._burst
            in_fight = self._start_fish
            in_kill = self._start_kill
            kill_res = list(self._kill_res) if self._kill_res else []
        hs = self._hook_sample
        return {
            'frame': frame,
            'force': force,
            'burst': burst,
            'marker': self.marker,
            'in_fight': in_fight,
            'in_kill': in_kill,
            'kill_res': kill_res,
            'is_swing': self.is_swing,
            'swing_box': self.state_det.swing_box if self.state_det else None,
            'tension_box': (self.tension_tl, self.tension_br),
            'burst_box': (self.burst_tl, self.burst_br),
            'qte_box': (self.qte_tl, self.qte_br),
            'hook_pointer': hs.pointer,
            'hook_zones': hs.zones,
            'hook_x': hs.x_span,
        }
