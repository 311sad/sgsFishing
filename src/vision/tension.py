# -*- coding: utf-8 -*-
"""在线自学习张力控制器与跨竿上限调节器。

物理模型：dx/dt = -d * x + g * sum(delta(t - t_i - L))
- 实时统计未落地在途点击，防止高区超调断线；
- 支持开局低张力快速蓄力（fast_ramp）与满爆发临时抬上限；
- 仅在明确上鱼/断线时按 AdaptiveCeiling 跨竿微调上限并持久化。
"""
from __future__ import annotations

import collections
import time

G_MIN, G_MAX = 0.002, 0.20
D_MIN, D_MAX = 0.0, 0.60
L_MIN, L_MAX = 0.06, 0.55
DISTURB_HOLD = 0.5


class TensionController:
    CALIB_CLICKS = 4
    CALIB_GAP = 0.06
    CALIB_TIMEOUT = 0.55

    def __init__(self, ceiling: float = 0.84, min_interval: float = 0.018):
        self.min_interval = float(min_interval)
        self.fast_ramp = True
        self.g = 0.020
        self.d = 0.18
        self.L = 0.14        # MuMu IPC 显存直采链路更短，先验略低于 scrcpy
        self.L_mean = 0.12
        self._sync_g_hi()
        self.n_gain = 0
        self.n_decay = 0
        self.n_lat = 0
        self.reset(ceiling)

    def _sync_g_hi(self) -> None:
        self.g_hi = min(max(1.18 * self.g, self.g + 0.004, 0.010), G_MAX)

    def load_model(self, adaptive: dict[str, float]) -> None:
        for key in ('g', 'd', 'L', 'L_mean'):
            if key in adaptive:
                setattr(self, key, float(adaptive[key]))
        self.g = min(max(float(self.g), G_MIN), G_MAX)
        self.d = min(max(float(self.d), D_MIN), D_MAX)
        self.L = min(max(float(self.L), L_MIN), L_MAX)
        self.L_mean = min(max(float(self.L_mean), L_MIN), L_MAX)
        self._sync_g_hi()
        if 'g' in adaptive:
            self.n_gain = max(self.n_gain, 1)
        if 'L' in adaptive:
            self.n_lat = max(self.n_lat, 1)

    def reset(self, ceiling: float) -> None:
        self.ceiling = float(ceiling)
        self.frames: collections.deque[tuple[float, float]] = collections.deque(maxlen=110)
        self.clicks: collections.deque[float] = collections.deque(maxlen=400)
        self.held = 0.0
        self.last_click = -1e9
        self.first_click: float | None = None
        self.first_force: float | None = None
        self.min_force: float | None = None
        self.calib_done = self.n_gain > 0 and self.n_lat > 0
        self.t_start = time.perf_counter()
        self.max_force = 0.0
        self.disturb_t = -1e9
        self.was_above = False
        self.overshoots = 0
        self.n_clicks = 0
        self.ramp_done = False
        self.ramp_lag = 0.0
        self.ramp_response = False

    def _learn_gain(self, sample: float, weight: float) -> None:
        sample = min(max(float(sample), G_MIN), G_MAX)
        a = 0.30 * weight
        self.g = float((1.0 - a) * self.g + a * sample)
        self._sync_g_hi()
        self.n_gain += 1

    def _learn_decay(self, rate: float) -> None:
        rate = min(max(float(rate), D_MIN), D_MAX)
        self.d = float(0.80 * self.d + 0.20 * rate)
        self.n_decay += 1

    def _learn_latency(self, sample: float) -> None:
        sample = min(max(float(sample), L_MIN), L_MAX)
        if self.n_lat == 0:
            self.L = sample
            self.L_mean = sample
        else:
            self.L = float((0.5 * self.L + 0.5 * sample) if sample > self.L else (0.8 * self.L + 0.2 * sample))
            self.L_mean = float(0.6 * self.L_mean + 0.4 * sample)
        self.L = min(max(self.L, L_MIN), L_MAX)
        self.L_mean = min(max(self.L_mean, L_MIN), L_MAX)
        self.n_lat += 1

    def _clicks_in(self, t0: float, t1: float) -> int:
        return sum(1 for c in self.clicks if t0 < c <= t1)

    def _learn_decay_window(self) -> None:
        if len(self.frames) < 12:
            return
        t2, f2 = self.frames[-1]
        if t2 < self.disturb_t + DISTURB_HOLD:
            return
        cutoff = max(t2 - 1.5, self.disturb_t + DISTURB_HOLD)
        win = [fr for fr in self.frames if fr[0] >= cutoff]
        if len(win) < 10:
            return
        t1 = f1 = None
        idx1 = 0
        for i, (ti, fi) in enumerate(win[:-6]):
            if t2 - ti < 0.50:
                break
            if self._clicks_in(ti - self.L, t2 - self.L) == 0:
                t1, f1, idx1 = ti, fi, i
                break
        if t1 is None or f1 is None or f1 < 0.15 or f2 >= f1 - 0.015:
            return
        dt = t2 - t1
        sub = win[idx1:]
        avg_f = sum(fr[1] for fr in sub) / len(sub)
        if avg_f > 0.12:
            self._learn_decay(((f1 - f2) / dt) / avg_f)

    def _regress(self) -> None:
        if len(self.frames) < 15:
            return
        t2, f2 = self.frames[-1]
        cutoff = max(t2 - 2.2, self.disturb_t + DISTURB_HOLD)
        win = [fr for fr in self.frames if fr[0] >= cutoff]
        if len(win) < 12:
            return
        t1, f1 = win[0]
        dt = t2 - t1
        if dt < 0.90:
            return
        n = self._clicks_in(t1 - self.L, t2 - self.L)
        if n < 3 and not (n >= 1 and dt >= 1.4 and f2 > f1 + 0.03):
            return
        avg_f = sum(fr[1] for fr in win) / len(win)
        gain = (f2 - f1 + self.d * avg_f * dt) / n
        if gain > 0.001:
            self._learn_gain(gain, 0.35 if n >= 6 else 0.25)

    def on_frame(self, t: float, force: float) -> None:
        force = float(force)
        if self.frames and force >= 0.99 and self.frames[-1][1] < 0.90:
            self.disturb_t = t
            return
        self.frames.append((t, force))

        if (
            self.fast_ramp
            and not self.ramp_response
            and self.first_click is not None
            and self.first_force is not None
            and self.first_force < 0.45
            and self.calib_done
        ):
            if self.min_force is None or force < self.min_force:
                self.min_force = force
            if self.min_force < self.first_force - 0.015:
                self.ramp_lag = 0.0
                self.ramp_done = True
                self.ramp_response = True
            else:
                lag = t - self.first_click
                if lag > self.L + 0.055:
                    self.ramp_lag = min(L_MAX, lag)
                    self.ramp_done = True
                if force >= self.min_force + 0.008 or lag >= L_MAX:
                    self.ramp_response = True

        if force >= min(0.62, self.ceiling - 0.14):
            self.ramp_done = True
        if force > self.max_force:
            self.max_force = force

        if not self.calib_done and self.first_click is not None and self.first_force is not None:
            if self.min_force is None or force < self.min_force:
                self.min_force = force
            dt0 = t - self.first_click
            if force >= self.min_force + 0.008:
                if self.min_force >= self.first_force - 0.003 and dt0 <= 0.65:
                    self._learn_latency(dt0)
                n_landed = max(1, self._clicks_in(self.first_click - 1e-6, t - self.L + 0.03))
                est_g = (force - self.min_force) / n_landed
                self.g = min(max(float(est_g), G_MIN), G_MAX)
                self._sync_g_hi()
                self.n_gain += 1
                self.calib_done = True
            elif dt0 > self.CALIB_TIMEOUT:
                self.calib_done = True

        if len(self.frames) >= 2:
            (t1, f1), (t2, f2) = self.frames[-2], self.frames[-1]
            dt = t2 - t1
            if 0 < dt <= 0.4:
                n = self._clicks_in(t1 - self.L, t2 - self.L)
                if n == 0 and abs(f2 - f1) > 0.08:
                    self.disturb_t = t2
                elif f2 - f1 < -0.10:
                    self.disturb_t = t2

        above = force > min(self.ceiling + 0.03, 0.94)
        if above and not self.was_above:
            self.overshoots += 1
            if t >= self.disturb_t + DISTURB_HOLD and self._clicks_in(t - 0.5, t) >= 2:
                l_cap = min(L_MAX, max(0.28, self.L_mean * 1.45))
                self.L = min(self.L + 0.02, l_cap)
                self.g_hi = min(self.g_hi * 1.08, max(self.g * 1.50, 0.035))
        self.was_above = above
        self._learn_decay_window()
        self._regress()

    def predict(self, now: float) -> float:
        if not self.frames:
            return self.ceiling + 1.0
        t_f, x = self.frames[-1]
        age = max(0.0, now - t_f)
        if age > 0.45:
            return self.ceiling + 1.0
        eff_l = max(self.L, self.ramp_lag)
        pending = self._clicks_in(t_f - (eff_l + 0.02), now)
        horizon = age + (0.70 * eff_l if pending > 0 else 0.0)
        return max(0.0, x - self.d * x * horizon) + self.g_hi * pending

    def allow(self, now: float, eff_ceiling: float | None = None) -> bool:
        if not self.frames:
            return False
        target_ceil = float(self.ceiling if eff_ceiling is None else eff_ceiling)
        if now - self.frames[-1][0] > 0.45:
            return False
        if not self.calib_done:
            if self.first_click is not None and self.n_clicks >= self.CALIB_CLICKS:
                return False
            if now - self.last_click < self.CALIB_GAP:
                return False
            if self.frames[-1][1] + 0.12 > target_ceil:
                return False
            return True

        pred = self.predict(now)
        if pred + self.g_hi > target_ceil:
            return False

        err = max(0.0, target_ceil - pred)
        hold_rate = (self.d * target_ceil) / max(self.g, 0.005)
        rate = 92.0 * err + hold_rate
        gap = max(self.min_interval, min(0.11, 1.0 / max(rate, 2.5)))

        if (
            self.fast_ramp
            and not self.ramp_done
            and self.n_gain
            and self.n_lat
            and self.g <= 0.045
            and self.L <= 0.28
            and (now - self.frames[0][0]) < 2.2
            and (now - self.frames[-1][0]) <= 0.085
            and (now - self.disturb_t) > DISTURB_HOLD
            and not self.overshoots
        ):
            reserve = max(0.10, 4.0 * self.g_hi)
            if pred + self.g_hi < target_ceil - reserve:
                period = 0.024 + max(0.0, pred - 0.42) * 0.085
                gap = min(gap, max(0.012, max(self.min_interval, period) - self.held))

        return (now - self.last_click) >= gap

    def on_click(self, now: float, pressed_at: float | None = None) -> None:
        self.held = max(0.0, now - pressed_at) if pressed_at is not None else 0.0
        self.clicks.append(now)
        self.last_click = now
        self.n_clicks += 1
        if self.first_click is None and self.frames:
            self.first_click = now
            self.first_force = self.frames[-1][1]
            self.min_force = self.first_force

    def model(self) -> dict[str, float]:
        return {
            'g': round(float(self.g), 4),
            'd': round(float(self.d), 4),
            'L': round(float(self.L), 3),
            'L_mean': round(float(self.L_mean), 3),
        }


class AdaptiveCeiling:
    """跨竿微调张力上限，支持 0.88 以上精细 +0.01 探顶并在断线后锁定安全边界。"""

    FLOOR = 0.65
    START = 0.84
    FINE_FROM = 0.88
    MAX_CEILING = 0.94
    PEAK_HOLD_LIMIT = 0.935

    def __init__(self, nominal: float, ceiling: float | None = None):
        self.nominal = min(max(self.FLOOR + 0.05, float(nominal)), self.MAX_CEILING)
        init_c = self.START if ceiling is None else float(ceiling)
        self.ceiling = min(max(init_c, self.FLOOR), self.nominal)
        self.break_cap: float | None = None

    def _effective_cap(self) -> float:
        return self.nominal if self.break_cap is None else min(self.nominal, self.break_cap)

    def on_result(self, caught: bool, max_force: float, overshoots: int) -> tuple[float, str]:
        old = self.ceiling
        cap = self._effective_cap()
        if caught:
            if self.ceiling >= self.FINE_FROM - 1e-9:
                step = 0.01
                safe_peak = min(self.ceiling + 0.025, self.PEAK_HOLD_LIMIT)
                high_why = '上鱼但张力已贴近断线边缘，上限保持不变'
            else:
                step = 0.03
                safe_peak = self.ceiling + 0.03
                high_why = '上鱼但张力曾冲高，上限保持不变'

            if max_force <= safe_peak:
                self.ceiling = round(min(cap, self.ceiling + step), 3)
                why = '上鱼顺利，已达当前上限' if abs(self.ceiling - old) <= 1e-9 else f'上鱼顺利，张力上限 +{step:.2f}'
            else:
                why = high_why
        elif max_force >= 0.92 or overshoots >= 3:
            if old > self.FINE_FROM + 1e-9:
                drop = 0.03
                new_cap = round(max(self.FLOOR, old - 0.01), 3)
                self.break_cap = new_cap if self.break_cap is None else min(self.break_cap, new_cap)
                why = f'张力过大断线，张力上限 -{drop:.2f}（锁定安全上限 {self.break_cap:.2f}）'
            else:
                drop = 0.07
                why = '张力过大断线，张力上限 -0.07'
            self.ceiling = round(max(self.FLOOR, self.ceiling - drop), 3)
        elif max_force < self.ceiling - 0.15:
            self.ceiling = round(min(cap, self.ceiling + 0.03), 3)
            why = '未上鱼且张力偏低，张力上限 +0.03'
        else:
            self.ceiling = round(max(self.FLOOR, self.ceiling - 0.04), 3)
            why = '未上鱼，张力上限 -0.04 求稳'
        if abs(old - self.ceiling) > 1e-9:
            return self.ceiling, f'{why}：{old:.2f} -> {self.ceiling:.2f}'
        return self.ceiling, why
