# -*- coding: utf-8 -*-
"""提竿红心识别与 2ms 级预测开火模块。

算法核心（参考 MIT 开源 sgs-pro-fisher 实机验证模型）：
1. 宽域 [0.12w, 0.52w] 自动定位竖向量条，收紧绿区色域杜绝青绿池水误触发；
2. 金色指针支持「中央核心 + 两侧金翼」双通道定位，穿透红/绿底色遮挡；
3. HookTracker 支持 2 帧起速、折返识别、单帧跳点抑制与起动静止帧剔除，
   计算精确未来开火时刻 fire_at，由外层 1ms 定时器准点触发红心完美刺鱼（-20% 体力）；
4. estimate_stop_y 被动读取提竿后指针停稳落点，实现多竿红心延迟自动闭环微调。
"""
from __future__ import annotations

from statistics import median
from typing import Any

import cv2
import numpy as np

SEARCH_X0, SEARCH_X1 = 0.12, 0.52
SEARCH_Y0, SEARCH_Y1 = 0.18, 0.85


def _runs(rows: list[int], gap: int = 2, min_len: int = 4) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start = prev = None
    for r in rows:
        if start is None:
            start = prev = r
            continue
        if r - prev > gap:
            if prev - start + 1 >= min_len:
                out.append((start, prev))
            start = r
        prev = r
    if start is not None and prev - start + 1 >= min_len:
        out.append((start, prev))
    return out


def read_gauge_detail(
    frame: np.ndarray | None,
) -> tuple[float | None, list[tuple[int, int]], tuple[int, int] | None]:
    """定位提竿量条与指针。

    返回: (pointer_y 或 None, [(上绿顶, 上绿底), (下绿顶, 下绿底)], (x0, x1) 或 None)。
    """
    if frame is None or frame.ndim != 3:
        return None, [], None

    orig_h, orig_w = frame.shape[:2]
    scale = 1.0
    work = frame
    if orig_w > 960:
        scale = 800.0 / orig_w
        work = cv2.resize(frame, (800, max(1, int(round(orig_h * scale)))), interpolation=cv2.INTER_AREA)

    h, w = work.shape[:2]
    sx0, sx1 = int(round(w * SEARCH_X0)), int(round(w * SEARCH_X1))
    sy0, sy1 = int(round(h * SEARCH_Y0)), int(round(h * SEARCH_Y1))
    roi = work[sy0:sy1, sx0:sx1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]

    green = (hue >= 50) & (hue <= 90) & (sat >= 65) & (val >= 105)
    red = ((hue <= 14) | (hue >= 168)) & (sat >= 80) & (val >= 105)
    gray = (hue >= 6) & (hue <= 42) & (sat >= 8) & (sat <= 95) & (val >= 95) & (val <= 215)

    gh = sy1 - sy0
    min_g = max(4, int(0.026 * h))
    min_r = max(3, int(0.015 * h))
    col_g = green.sum(axis=0)
    col_r = red.sum(axis=0)
    col_body = (gray | green | red).mean(axis=0)

    min_w = max(3, int(0.006 * w))
    max_w = max(14, int(0.045 * w))
    cand_cols = np.where((col_g >= min_g) & (col_r >= min_r) & (col_body >= 0.42))[0]
    if len(cand_cols) < min_w:
        return None, [], None

    best = None
    vgap = max(2, int(0.006 * h))
    for c0, c1 in _runs(cand_cols.tolist(), gap=2, min_len=min_w):
        cw = c1 - c0 + 1
        if cw > max_w:
            continue
        sub_r = red[:, c0:c1 + 1].mean(axis=1) >= 0.42
        sub_g = green[:, c0:c1 + 1].mean(axis=1) >= 0.42
        r_runs = _runs(np.where(sub_r)[0].tolist(), gap=vgap, min_len=max(3, int(0.015 * h)))
        g_runs = [
            g for g in _runs(np.where(sub_g)[0].tolist(), gap=vgap, min_len=max(3, int(0.013 * h)))
            if (g[1] - g[0] + 1) <= int(0.18 * h)
        ]
        if not r_runs or not g_runs:
            continue
        r_best = max(r_runs, key=lambda x: x[1] - x[0])
        r0, r1 = r_best
        if r1 - r0 + 1 > int(0.24 * h):
            continue
        adj_g = [g for g in g_runs if abs(g[1] - r0) <= int(0.04 * h) or abs(g[0] - r1) <= int(0.04 * h)]
        if not adj_g:
            continue
        top_c = min(r0, min(g[0] for g in adj_g))
        bot_c = max(r1, max(g[1] for g in adj_g))
        if (bot_c - top_c + 1) > int(0.42 * h):
            continue
        above_gray = float(gray[:max(1, top_c), c0:c1 + 1].mean()) if top_c > int(0.06 * h) else 0.0
        below_gray = float(gray[min(gh - 1, bot_c + 1):, c0:c1 + 1].mean()) if gh - bot_c > int(0.06 * h) else 0.0
        if max(above_gray, below_gray) < 0.25 or (above_gray + below_gray) < 0.38:
            continue
        score = float(col_body[c0:c1 + 1].mean()) * cw
        if best is None or score > best[0]:
            best = (score, c0, c1, adj_g, r_best)

    if best is None:
        return None, [], None

    _, c0, c1, adj_g, (r0, r1) = best
    top_gs = [g for g in adj_g if g[1] <= r0 + int(0.03 * h)]
    bot_gs = [g for g in adj_g if g[0] >= r1 - int(0.03 * h)]
    t0 = sy0 + (min(g[0] for g in top_gs) if top_gs else r0)
    t1 = sy0 + (max(g[1] for g in top_gs) if top_gs else r0)
    b0 = sy0 + (min(g[0] for g in bot_gs) if bot_gs else r1)
    b1 = sy0 + (max(g[1] for g in bot_gs) if bot_gs else r1)

    cw = c1 - c0 + 1
    p_hue = hue[:, c0:c1 + 1]
    p_sat = sat[:, c0:c1 + 1]
    p_val = val[:, c0:c1 + 1]

    # 通道 1：轨道中央金黄核心
    core = (p_hue >= 12) & (p_hue <= 34) & (p_sat >= 70) & (p_val >= 180)
    need = max(2, cw * 0.45)
    prows = np.where(core.sum(axis=1) >= need)[0]
    pointer: float | None = None
    max_span = max(7, int(0.030 * h))
    pruns = [
        r for r in _runs(prows.tolist(), gap=1, min_len=2)
        if 0 < r[0] and r[1] < gh - 1 and (r[1] - r[0]) <= max_span
    ]
    if pruns:
        pr = max(pruns, key=lambda r: float(p_val[r[0]:r[1] + 1].mean()))
        pointer = (sy0 + 0.5 * (pr[0] + pr[1])) / scale

    # 通道 2：轨道两侧金翼（即使中央被红/绿区覆盖仍可独立定位）
    wing = max(2, round(cw * 0.50))
    if pointer is None and c0 >= wing and c1 + wing < hue.shape[1]:
        wings = (slice(c0 - wing, c0), slice(c1 + 1, c1 + 1 + wing))
        gold = (hue >= 9) & (hue <= 38) & (sat >= 48) & (val >= 140)
        both = np.minimum(*(gold[:, sl].mean(axis=1) for sl in wings))
        light = np.minimum(*(val[:, sl].mean(axis=1) for sl in wings))
        pad = max(3, round(h * 0.016))
        peak = light - np.maximum(np.roll(light, pad), np.roll(light, -pad))
        rows = np.where((both >= 0.55) & (peak >= 27))[0]
        runs = [
            (i, j) for i, j in _runs(rows.tolist(), gap=1, min_len=2)
            if i >= pad and j < gh - pad and (j - i) <= max_span
        ]
        if runs:
            i, j = max(runs, key=lambda ij: float(peak[ij[0]:ij[1] + 1].mean()))
            pointer = (sy0 + (i + j) * 0.5) / scale

    inv = 1.0 / scale
    zones = [
        (int(round(t0 * inv)), int(round(t1 * inv))),
        (int(round(b0 * inv)), int(round(b1 * inv))),
    ]
    x_span = (int(round((sx0 + c0) * inv)), int(round((sx0 + c1) * inv)))
    return pointer, zones, x_span


class HookTracker:
    """跟踪量条指针并预测红心正中开火时刻。"""

    def __init__(self, latency: float = 0.045):
        self.latency = float(latency)
        self.reset()

    def reset(self) -> None:
        self.zone_history: list[tuple[int, int, int, int]] = []
        self.observations: list[tuple[float, float | None]] = []
        self.rejected: tuple[float, float] | None = None
        self.track: list[tuple[float, float]] = []
        self.seen = False
        self.gauge_first_t: float | None = None
        self.fixed_zones: list[tuple[float, float]] | None = None
        self.missing = 0
        self.last_speed: float | None = None
        self.fire_at: float | None = None
        self.fire_reason = ''
        self.last_snap: dict[str, float] | None = None

    def summary(self, now: float) -> str:
        if not self.observations:
            return '未见量条'
        points = [(t, p) for t, p in self.observations if p is not None]
        start = self.gauge_first_t or now
        red = f'{self.fixed_zones[0][1]:.0f}~{self.fixed_zones[1][0]:.0f}' if self.fixed_zones else '未定'
        traj = ','.join(f'{(t - start) * 1000:.0f}/{p:.1f}' for t, p in points[-10:])
        spd = f'{self.last_speed:+.0f}px/s' if self.last_speed is not None else '未定'
        return (
            f'指针 {len(points)}/{len(self.observations)} 帧，速度 {spd}，'
            f'红区 {red}，耗时 {(now - start) * 1000:.0f}ms，轨迹 {traj or "无"}'
        )

    def snapshot(self) -> dict[str, float] | None:
        return dict(self.last_snap) if self.last_snap else None

    def due(self, now: float) -> str:
        if self.fire_at is not None and now >= self.fire_at:
            reason = self.fire_reason or 'perfect'
            self.fire_at = None
            return reason
        return ''

    def _estimate_speed(self, scale: float) -> float | None:
        n = len(self.track)
        if n < 2:
            return 250.0 * scale if self.last_speed is None else self.last_speed
        if n >= 3:
            dy_prev = self.track[-2][1] - self.track[-3][1]
            dy_last = self.track[-1][1] - self.track[-2][1]
            if dy_prev * dy_last < 0 and abs(dy_last) >= 3.0 * scale:
                self.last_speed = self.fire_at = None
                self.track = self.track[-2:]
        window = self.track
        min_dt = 0.065 if window[-1][0] - window[0][0] >= 0.09 else 0.025
        slopes = [
            (y1 - y0) / (t1 - t0)
            for i, (t0, y0) in enumerate(window)
            for t1, y1 in window[i + 1:]
            if t1 - t0 >= min_dt and abs(y1 - y0) >= 2.5 * scale
        ]
        if slopes:
            spd = float(median(slopes))
            if 70.0 * scale <= abs(spd) <= 660.0 * scale:
                if self.last_speed is not None and self.last_speed * spd > 0:
                    spd = 0.35 * self.last_speed + 0.65 * spd
                self.last_speed = spd
        return self.last_speed

    def feed(
        self,
        t_frame: float,
        pointer: float | None,
        zones: list[tuple[int, int]] | tuple[tuple[int, int], ...],
        height: int,
    ) -> str:
        if zones or self.gauge_first_t is not None:
            self.observations.append((t_frame, pointer))
            self.observations = self.observations[-48:]
        if zones and self.gauge_first_t is None:
            self.gauge_first_t = t_frame

        scale = height / 448.0
        if zones and len(zones) >= 2:
            (a, b), (c, d) = zones[:2]
            if a <= b < c <= d and (a < b or c < d) and 4 * scale <= c - b <= 0.22 * height:
                if self.fixed_zones is None:
                    self.fixed_zones = [(float(a), float(b)), (float(c), float(d))]
                if a < b and c < d and (pointer is None or pointer < a - 8 * scale or pointer > d + 8 * scale):
                    self.zone_history = (self.zone_history + [(a, b, c, d)])[-5:]
                    p, q, r, u = (float(median(col)) for col in zip(*self.zone_history))
                    self.fixed_zones = [(p, q), (r, u)]

        if pointer is None:
            if self.seen:
                self.missing += 1
                if self.last_speed is None and zones:
                    return ''
                if self.missing >= (5 if zones else 3):
                    self.fire_at = None
                    return 'gone'
                return ''
            if self.gauge_first_t is not None and zones and (t_frame - self.gauge_first_t) >= 1.10:
                return 'gauge_timer'
            return ''

        self.seen = True
        self.missing = 0
        use_zones = self.fixed_zones
        if not use_zones:
            return ''

        if self.track:
            dt = t_frame - self.track[-1][0]
            if dt <= 0:
                return ''
            if dt > 0.25:
                self.track.clear()
                self.last_speed = self.fire_at = None
            elif abs(pointer - self.track[-1][1]) > scale * (720.0 * dt + 7.0):
                prev = self.rejected
                self.rejected = (t_frame, pointer)
                if not prev or not (0 < t_frame - prev[0] < 0.14) or abs(pointer - prev[1]) > scale * (
                    720.0 * (t_frame - prev[0]) + 7.0
                ):
                    return ''
                self.track = [prev]
                self.last_speed = self.fire_at = self.last_snap = None
        self.rejected = None

        if self.last_speed is None and self.track and abs(pointer - self.track[-1][1]) < 0.75 * scale:
            if len(self.track) == 1:
                self.track.clear()
        self.track.append((t_frame, pointer))
        self.track = self.track[-8:]

        speed = self._estimate_speed(scale)
        if self.last_speed is None or speed is None:
            return ''
        if len(self.track) < 3 and (self.track[-1][0] - self.track[0][0]) < 0.055:
            return ''

        y_pred = pointer + speed * self.latency
        (top0, top1), (bot0, bot1) = use_zones[0], use_zones[1]
        band0, band1 = top0, bot1
        bull0, bull1 = top1, bot0
        bullseye = 0.5 * (bull0 + bull1)
        tol = min(4.0 * scale, max(2.0 * scale, 0.22 * (bull1 - bull0)))
        self.last_snap = {
            'bull0': float(bull0),
            'bull1': float(bull1),
            'bullseye': float(bullseye),
            'band0': float(band0),
            'band1': float(band1),
            'speed': float(speed),
            'pointer': float(pointer),
            't_frame': float(t_frame),
        }

        self.fire_at = None
        if len(self.track) >= 2 and self.last_speed is not None:
            eta = (bullseye - pointer) / speed - self.latency
            if 0.002 < eta <= 0.45:
                self.fire_at = t_frame + eta
                self.fire_reason = 'perfect'
                return ''

        if speed > 0:
            if bullseye - tol <= y_pred <= band1 - 2:
                self.fire_at = None
                if bull0 <= y_pred <= bull1:
                    return 'perfect'
                return 'top' if y_pred < bull0 else 'bottom'
            if self.gauge_first_t is not None and (t_frame - self.gauge_first_t) > 3.5 and y_pred > band1:
                self.fire_at = None
                return 'late'
        else:
            if band0 + 2 <= y_pred <= bullseye + tol:
                self.fire_at = None
                if bull0 <= y_pred <= bull1:
                    return 'perfect'
                return 'top' if y_pred < bull0 else 'bottom'
            if self.gauge_first_t is not None and (t_frame - self.gauge_first_t) > 3.5 and y_pred < band0:
                self.fire_at = None
                return 'late'
        return ''


def estimate_stop_y(
    samples: list[tuple[float, float]],
    click_t: float,
    speed: float,
    height: int,
) -> float | None:
    """从点击后的 (t_frame, pointer_y) 序列中提取末段停稳落点。"""
    if not samples or abs(speed) < 1e-3:
        return None
    scale = max(0.5, float(height) / 448.0)
    post = [(float(t), float(y)) for t, y in samples if t >= click_t + 0.025]
    if len(post) < 2:
        return None
    cluster = [post[-1][1]]
    end = post[-1][0]
    begin = end
    for t, y in reversed(post[:-1]):
        if not (0 < begin - t <= 0.16) or abs(y - cluster[0]) > 2.2 * scale:
            break
        cluster.append(y)
        begin = t
    if (end - begin) >= 0.018 and (max(cluster) - min(cluster)) <= 2.8 * scale:
        return float(median(cluster))
    return None
