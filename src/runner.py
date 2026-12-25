# -*- coding: utf-8 -*-
"""阿超钓鱼全流程状态机：抛竿 → 完美红心提竿 → 预测张力控线/摆竿/爆发 → 8键QTE斩杀 → 结算/换饵。"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Callable

from src.config import AppConfig
from src.mumu import Direction, TouchController
from src.vision.analyzer import FrameAnalyzer
from src.vision.hook import HookTracker, estimate_stop_y
from src.vision.result import ResultDetector
from src.vision.tension import AdaptiveCeiling, TensionController


def is_force_frozen(
    frames: Any,
    now: float,
    *,
    window: float = 0.45,
    min_span: float = 0.30,
    min_samples: int = 6,
    eps: float = 0.008,
) -> bool:
    """判断近期张力条是否处于冻结状态（爆发演出期间张力定格、不再衰减或跳动）。"""
    recent = [(tf, f) for tf, f in frames if (now - tf) <= window]
    if len(recent) < min_samples:
        return False
    if (recent[-1][0] - recent[0][0]) < min_span:
        return False
    vals = [f for _, f in recent]
    return (max(vals) - min(vals)) <= eps


class PreciseTimer:
    """短等待（<=20ms）走 time.sleep 保持 Windows 1ms 高精度并释放 GIL；长等待走 Event 秒级响应停止。"""

    def __init__(self):
        self._ev = threading.Event()

    def wait(self, timeout: float | None = None) -> bool:
        if timeout is None or timeout > 0.02:
            return self._ev.wait(timeout)
        if self._ev.is_set():
            return True
        if timeout > 0:
            time.sleep(timeout)
        return self._ev.is_set()

    def set(self) -> None:
        self._ev.set()

    def clear(self) -> None:
        self._ev.clear()

    def is_set(self) -> bool:
        return self._ev.is_set()


@dataclass
class SessionStats:
    casts: int = 0
    caught: int = 0
    broke: int = 0
    missed: int = 0
    ended: int = 0
    hook_red: int = 0
    hook_early: int = 0
    hook_late: int = 0
    started_at: float = field(default_factory=time.perf_counter)

    @property
    def fish_per_hour(self) -> float:
        elapsed = max(1.0, time.perf_counter() - self.started_at)
        return self.caught * 3600.0 / elapsed

    @property
    def hook_total_measured(self) -> int:
        return self.hook_red + self.hook_early + self.hook_late

    def summary_line(self) -> str:
        hook_part = (
            f'红心 {self.hook_red}/{self.hook_total_measured}'
            if self.hook_total_measured > 0
            else '红心 --'
        )
        return (
            f'竿:{self.casts} 上鱼:{self.caught} 断线:{self.broke} '
            f'脱钩:{self.missed} | {hook_part} | {self.fish_per_hour:.1f}/h'
        )


class FishingRunner:
    """单轮连续自动钓鱼控制器，支持随时安全暂停/停止。"""

    MAX_FIGHT = 120.0
    DEFAULT_HOOK_LATENCY = 0.040

    def __init__(
        self,
        config: AppConfig,
        touch: TouchController,
        analyzer: FrameAnalyzer,
        stream_alive_fn: Callable[[], bool],
        resolution: tuple[int, int],
        log: Callable[[str], None] = print,
        on_adaptive_update: Callable[[dict[str, float]], None] | None = None,
        stats: SessionStats | None = None,
        default_hook_latency: float = DEFAULT_HOOK_LATENCY,
    ):
        self.cfg = config
        self.touch = touch
        self.analyzer = analyzer
        self._stream_alive_fn = stream_alive_fn
        self.resolution = resolution
        self.log = log
        self._verbose = bool(config.debug.show_window)
        self.on_adaptive_update = on_adaptive_update
        self.stats = stats if stats is not None else SessionStats()

        self.timer = PreciseTimer()
        self.running = True
        self.phase: tuple[str, str] = ('idle', '待机')
        self.drag_distance = max(40, resolution[0] // 10)
        self.results = ResultDetector(*resolution)

        fcfg = config.fishing
        adaptive = config.adaptive or {}
        self.auto = bool(fcfg.auto_tune)
        self.tuner = AdaptiveCeiling(fcfg.tension_ceiling, adaptive.get('ceiling') if self.auto else None)
        if not self.auto:
            self.tuner.ceiling = self.tuner.nominal
        self.ctl = TensionController(ceiling=self.tuner.ceiling)
        self.ctl.fast_ramp = bool(fcfg.fast_ramp)
        if adaptive:
            self.ctl.load_model(adaptive)

        base_lat = float(default_hook_latency)
        if self.auto and adaptive.get('hook_rev') == 2 and 'hook_lat' in adaptive:
            base_lat = max(0.015, min(0.28, float(adaptive['hook_lat'])))
        self.hook_base_latency = base_lat
        self.hook_latency = self._effective_hook_latency()
        self._hook_history: list[float] = []
        self._last_hook_ctx: dict[str, Any] | None = None
        self._hook_stats: dict[str, Any] = {}
        self._unknown_frame = None
        self._fight_high_min: float | None = None

    def _effective_hook_latency(self) -> float:
        offset_s = float(self.cfg.fishing.hook_offset_ms) / 1000.0
        return max(0.010, min(0.35, self.hook_base_latency + offset_s))

    def stop(self) -> None:
        self.running = False
        self.timer.set()

    def _set_phase(self, key: str, text: str) -> None:
        self.phase = (key, text)

    def _frame(self):
        return self.analyzer.latest_frame()

    def _stream_dead(self) -> bool:
        if not self._stream_alive_fn():
            return True
        ft = self.analyzer.frame_time
        return ft > 0 and (time.perf_counter() - ft) > 12.0

    # ---------- 主循环 ----------
    def run(self) -> str:
        """返回结束原因：'stopped' / 'max_casts' / 'no_fish' / 'no_bait' / 'disconnected'"""
        fcfg = self.cfg.fishing
        no_fish_rounds = 0

        while self.running:
            if self._stream_dead():
                self.log('模拟器显存流已断开或长时间停更，已自动停止')
                return 'disconnected'
            if fcfg.max_casts > 0 and self.stats.casts >= fcfg.max_casts:
                self.log(f'已达到目标竿数 {fcfg.max_casts}，自动停止')
                return 'max_casts'

            self.stats.casts += 1
            self._hook_stats = {}
            self._last_hook_ctx = None
            self._unknown_frame = None
            self._fight_high_min = None
            self.ctl.reset(self.tuner.ceiling)
            self.analyzer.marker = None
            self._set_phase('prepare', f'第{self.stats.casts}竿 准备')
            self.log(f'—— 第 {self.stats.casts} 竿（上限 {self.tuner.ceiling:.2f}，提竿提前量 {self.hook_latency * 1000:.0f}ms）——')

            self._start_round()
            how = self._cast_and_hook()
            if how == 'no_bait' and fcfg.auto_switch_bait:
                buttons = self.results.bait_use_buttons(self._frame())
                if buttons:
                    self.touch.click_pixel(*buttons[0])
                    self.log('鱼饵用完，已自动切换至列表首个鱼饵')
                    self.timer.wait(1.5)
                    how = self._cast_and_hook()
            if how in ('no_bait', 'disconnected', 'stopped') or not self.running:
                return how if how in ('no_bait', 'disconnected') else 'stopped'
            if how == 'stale_timeout':
                self.timer.wait(1.0)
                continue

            self.log(f'提竿：{how}')
            started = self._wait_fight_start()
            if not self.running:
                return 'stopped'
            if self._stream_dead():
                return 'disconnected'

            if not started:
                outcome = self._peek_result()
                if outcome == 'missed':
                    self.log('提竿未中，鱼脱钩了')
                    no_fish_rounds = 0
                    self._finish_cast('missed', None)
                    self.timer.wait(fcfg.cast_wait)
                    continue
                no_fish_rounds += 1
                self.log(f'未检测到上钩（连续 {no_fish_rounds} 次）')
                if no_fish_rounds > 1:
                    return 'no_fish'
                self.timer.wait(2.0)
                continue

            no_fish_rounds = 0
            total_duration = 0.0
            outcome: str | None = None

            # 多阶段大鱼接管：遛鱼 → 斩杀 → 若沙漏重现或延迟斩杀则无缝续接
            for stage in range(4):
                if stage == 0 or self.analyzer.start_fish or not self.analyzer.start_kill:
                    total_duration += self._fight()
                    if not self.running:
                        return 'stopped'
                    if self._stream_dead():
                        self.log('遛鱼途中显存流断开，已安全停止')
                        return 'disconnected'
                self._kill_sequence()
                if not self.running:
                    return 'stopped'
                if self._stream_dead():
                    self.log('斩杀途中显存流断开，已安全停止')
                    return 'disconnected'
                if self.analyzer.start_fish:
                    self.log('检测到鱼仍在挣扎，无缝续接遛鱼')
                    continue
                outcome = self._wait_result()
                if not self.running:
                    return 'stopped'
                if self._stream_dead():
                    return 'disconnected'
                if outcome is None and self.analyzer.start_fish:
                    self.log('等待结算期间重回遛鱼，无缝续接')
                    continue
                if outcome is None and self.analyzer.start_kill:
                    self.log('等待结算期间触发延迟斩杀，立即接管')
                    continue
                break

            if outcome in (None, 'ended'):
                frm = self._unknown_frame if self._unknown_frame is not None else self._frame()
                self.log('结算诊断：' + self.results.diagnose(frm, fcfg.save_unknown, self.cfg.debug.shot_dir))

            self._finish_cast(outcome, round(total_duration, 1))
            label = {'caught': '上鱼！', 'broke': '鱼线断了', 'ended': '本竿结束', None: '未识别到结算框'}.get(
                outcome, str(outcome)
            )
            hi_min = f'，高区最低 {self._fight_high_min:.2f}' if self._fight_high_min is not None else ''
            self.log(
                f'{label}（峰值 {self.ctl.max_force:.2f}{hi_min}，点收线 {self.ctl.n_clicks} 次，耗时 {total_duration:.1f}s）'
                f' | {self.stats.summary_line()}'
            )

            wait_gap = min(0.4, fcfg.cast_wait) if outcome is not None else fcfg.cast_wait
            self.timer.wait(wait_gap)

        return 'stopped'

    # ---------- 各阶段实现 ----------
    def _wait_cast_ready(self, max_wait: float = 2.2, settle_after_seen: float = 0.45, fallback_wait: float = 1.5) -> bool:
        t0 = time.perf_counter()
        while self.running:
            if self.analyzer.start_fish or self.analyzer.start_kill:
                return True
            if self.results.cast_ready(self._frame()) is not None:
                self.timer.wait(settle_after_seen)
                return True
            if (time.perf_counter() - t0) >= max_wait:
                break
            self.timer.wait(0.06)
        rem = fallback_wait - (time.perf_counter() - t0)
        if rem > 0 and self.running:
            self.timer.wait(rem)
        return False

    def _start_round(self) -> None:
        if self.analyzer.start_fish or self.analyzer.start_kill:
            return
        frm = self._frame()
        if self.results.cast_ready(frm) is not None:
            self.timer.wait(0.15)
            return
        _, center = self.results.detect(frm)
        if center is not None:
            self.touch.click_pixel(*center)
            t0 = time.perf_counter()
            reclicked = False
            while self.running and (time.perf_counter() - t0) < 2.2:
                cur = self._frame()
                if self.results.cast_ready(cur) is not None:
                    self.timer.wait(0.45)
                    return
                _, cur_again = self.results.detect(cur)
                if cur_again is None:
                    break
                if not reclicked and (time.perf_counter() - t0) >= 1.0:
                    reclicked = True
                    self.touch.click_pixel(*cur_again)
                self.timer.wait(0.08)
            self._wait_cast_ready(max_wait=2.0, settle_after_seen=0.45, fallback_wait=1.35)
        else:
            self.touch.click_rel(self.cfg.coords['cast'])
            self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.8)

    def _do_cast(self, label: str = '上滑抛竿', extra_dist: int = 0) -> None:
        self._set_phase('cast', label)
        self.log(label)
        frm = self._frame()
        cast_pt = self.results.cast_ready(frm)
        if cast_pt is not None and frm is not None:
            h, w = frm.shape[:2]
            start_rel = [cast_pt[0] / float(w), cast_pt[1] / float(h)]
        else:
            start_rel = self.cfg.coords['cast']
        dist = max(self.drag_distance, int(self.resolution[1] * 0.24)) + int(extra_dist)
        self.touch.drag_rel(start_rel, Direction.UP, dist, step_length=8, step_delay=0.010)
        self.timer.wait(0.22)

    def _cast_and_hook(self) -> str:
        if self.analyzer.start_fish:
            return 'already'
        _, again_c = self.results.detect(self._frame())
        if again_c is not None:
            self.touch.click_pixel(*again_c)
            self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.4)

        self._do_cast('上滑抛竿')
        t_cast = time.perf_counter()
        self._set_phase('wait_bite', '等待咬钩')
        self.hook_latency = self._effective_hook_latency()
        self._last_hook_ctx = None
        tracker = HookTracker(latency=self.hook_latency)

        gauge_checked = False
        height = self.resolution[1]
        last_ver = -1
        last_check = 0.0
        recast_count = 0
        stale_again_retried = False
        stale_skips = 0
        timeout = max(float(self.cfg.fishing.hook_fallback_timeout), 6.0)

        while self.running:
            if self.analyzer.start_fish:
                return 'already'

            hs = self.analyzer.hook_sample
            decision = ''
            if hs.version != last_ver:
                last_ver = hs.version
                if hs.zones and not gauge_checked:
                    frm = self._frame()
                    if self.results.cast_ready(frm) is not None or self.results.detect(frm)[0] is not None:
                        tracker.reset()
                        continue
                    gauge_checked = True
                decision = tracker.feed(hs.frame_time, hs.pointer, hs.zones, height)

            now = time.perf_counter()
            if not decision:
                decision = tracker.due(now)
            if (
                not decision
                and hs.zones
                and tracker.gauge_first_t is not None
                and (now - tracker.gauge_first_t) > 1.4
                and tracker.last_speed is None
                and hs.pointer is None
                and tracker.missing >= 8
            ):
                decision = 'gauge_timer'

            if decision:
                snap = tracker.snapshot()
                aiming = snap is not None and decision in ('perfect', 'top', 'bottom')
                if aiming and (now - snap['t_frame']) > 0.16:
                    stale_skips += 1
                    if self._stream_dead():
                        return 'disconnected'
                    if (now - t_cast) > timeout:
                        return 'stale_timeout'
                    self.timer.wait(0.002)
                    continue

                recent = gauge_checked and bool(hs.zones) and aiming
                cur_frm = self._frame()
                if not recent and (
                    self.results.cast_ready(cur_frm) is not None or self.results.detect(cur_frm)[0] is not None
                ):
                    tracker.reset()
                    gauge_checked = False
                else:
                    if not self.running:
                        return 'stopped'
                    if self._stream_dead():
                        return 'disconnected'
                    if self.analyzer.start_fish:
                        return 'already'
                    self._set_phase('hook', '提竿')
                    click_t = time.perf_counter()
                    age = click_t - (snap['t_frame'] if aiming else hs.frame_time)
                    if age > 0.16:
                        stale_skips += 1
                        if (click_t - t_cast) > timeout:
                            return 'stale_timeout'
                        self.timer.wait(0.002)
                        continue
                    self.touch.click_rel(self.cfg.coords['reel'])
                    if self._verbose:
                        self.log(f'提竿诊断 帧龄 {age * 1000:.0f}ms，跳过旧帧 {stale_skips} 次 | {tracker.summary(click_t)}')
                    if aiming and snap is not None:
                        y_actual = snap['pointer'] + snap['speed'] * (age + self.hook_latency)
                        decision = 'top' if y_actual < snap['bull0'] else 'bottom' if y_actual > snap['bull1'] else 'perfect'
                        self._hook_stats['predicted'] = decision == 'perfect'
                        self._last_hook_ctx = {
                            'decision': decision,
                            'click_t': click_t,
                            'latency': self.hook_latency,
                            'height': height,
                            **snap,
                        }
                    return {
                        'perfect': '预测命中红心，等待落点',
                        'top': '预测在红心上方',
                        'bottom': '预测在红心下方',
                        'gauge_timer': '指针持续不可见，计时补提',
                        'gone': '错过窗口补点',
                        'late': '接近超时补点',
                    }[decision]

            if (now - last_check) > 0.35 and not (gauge_checked and (now - hs.frame_time) < 0.2 and hs.zones):
                last_check = now
                frm = self._frame()
                if self.results.bait_empty(frm):
                    self.log('当前鱼饵数量不足')
                    return 'no_bait'
                if recast_count < 2 and (now - t_cast) >= 0.9:
                    if self.results.cast_ready(frm) is not None:
                        recast_count += 1
                        self.log(f'检测到抛竿未触发，自动补抛（第 {recast_count} 次）')
                        self._do_cast('重新抛竿', extra_dist=20 * recast_count)
                        t_cast = time.perf_counter()
                        tracker.reset()
                        gauge_checked = False
                        self._set_phase('wait_bite', '等待咬钩')
                        continue
                if not stale_again_retried and (now - t_cast) >= 1.0:
                    _, stale_again = self.results.detect(frm)
                    if stale_again is not None:
                        stale_again_retried = True
                        self.log('检测到延迟弹出的结算框，点击再钓并重新抛竿')
                        self.touch.click_pixel(*stale_again)
                        self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.4)
                        self._do_cast('重新抛竿')
                        t_cast = time.perf_counter()
                        tracker.reset()
                        gauge_checked = False
                        self._set_phase('wait_bite', '等待咬钩')
                        continue

            if (now - t_cast) > timeout:
                if self._stream_dead():
                    return 'disconnected'
                if hs.frame_time > 0 and (time.perf_counter() - hs.frame_time) > 3.0:
                    return 'stale_timeout'
                self.touch.click_rel(self.cfg.coords['reel'])
                if self._verbose:
                    self.log('提竿超时兜底 | ' + tracker.summary(now))
                return '超时兜底提竿'

            wait = 0.002
            if tracker.fire_at is not None:
                wait = min(wait, max(0.0, tracker.fire_at - time.perf_counter()))
            self.timer.wait(wait)

        return 'stopped'

    def _calibrate_hook(self, samples: list[tuple[float, float]]) -> None:
        ctx = self._last_hook_ctx
        self._last_hook_ctx = None
        if not ctx or ctx.get('decision') not in ('perfect', 'top', 'bottom'):
            return
        speed = float(ctx['speed'])
        height = int(ctx['height'])
        scale = max(0.5, height / 448.0)
        if abs(speed) < 60.0 * scale:
            return
        y_stop = estimate_stop_y(samples, float(ctx['click_t']), speed, height)
        if y_stop is None:
            return
        bull0, bull1, bullseye = float(ctx['bull0']), float(ctx['bull1']), float(ctx['bullseye'])
        sign = 1.0 if speed > 0 else -1.0
        err_px = (y_stop - bullseye) * sign
        err_ms = (err_px / abs(speed)) * 1000.0
        in_red = bull0 <= y_stop <= bull1

        if in_red:
            self.stats.hook_red += 1
            self.log(f'实测落点：命中红心（偏差 {err_px:+.1f}px / {err_ms:+.0f}ms）')
        elif err_px > 0:
            self.stats.hook_late += 1
            self.log(f'实测落点：偏晚过头 {err_px:+.1f}px（{err_ms:+.0f}ms）')
        else:
            self.stats.hook_early += 1
            self.log(f'实测落点：偏早未到 {err_px:+.1f}px（{err_ms:+.0f}ms）')

        if not self.auto or abs(err_ms) > 100.0:
            return
        frame_age = float(ctx['click_t']) - float(ctx['t_frame'])
        measured = (y_stop - float(ctx['pointer'])) / speed - frame_age
        if not (0.0 <= frame_age <= 0.14) or not (0.015 <= measured <= 0.28):
            return
        self._hook_history = (self._hook_history + [measured])[-5:]
        if len(self._hook_history) < 3:
            return
        old = self.hook_base_latency
        delta = float(median(self._hook_history)) - old
        if abs(delta) < 0.005:
            return
        self.hook_base_latency = old + max(-0.008, min(0.008, 0.30 * delta))
        self.hook_latency = self._effective_hook_latency()
        self.log(f'红心多竿闭环校准：{old * 1000:.0f}ms -> {self.hook_base_latency * 1000:.0f}ms')

    def _wait_fight_start(self, timeout: float = 5.0) -> bool:
        start = time.perf_counter()
        samples: list[tuple[float, float]] = []
        last_ver = -1
        calibrated = False
        next_check = start + 0.25

        while self.running:
            now = time.perf_counter()
            if not calibrated and self._last_hook_ctx is not None:
                hs = self.analyzer.hook_sample
                if hs.version != last_ver:
                    last_ver = hs.version
                    if hs.pointer is not None and hs.frame_time <= float(self._last_hook_ctx['click_t']) + 0.65:
                        samples.append((hs.frame_time, hs.pointer))
                if (now - float(self._last_hook_ctx['click_t'])) > 0.65:
                    self._calibrate_hook(samples)
                    calibrated = True

            if self.analyzer.start_fish:
                if not calibrated and samples:
                    self._calibrate_hook(samples)
                return True

            if now >= next_check and (calibrated or self._last_hook_ctx is None):
                next_check = now + 0.10
                if self.results.detect(self._frame())[0] is not None:
                    if not calibrated and samples:
                        self._calibrate_hook(samples)
                    self.timer.wait(0.25)
                    return False

            if (now - start) > timeout:
                if not calibrated and samples:
                    self._calibrate_hook(samples)
                return False

            self.timer.wait(0.005)
        return False

    def _fight(self) -> float:
        fcfg = self.cfg.fishing
        self.ctl.reset(self.tuner.ceiling)
        self._set_phase('fight', '遛鱼控线')
        start = last_swing = time.perf_counter()
        ramp_logged = False
        last_burst = -1e9
        burst_armed = True
        burst_cutscene_seen = False
        burst_full_since: float | None = None
        last_ver = -1
        ended_since: float | None = None
        reached_high = False

        while self.running:
            t = time.perf_counter()
            fighting = self.analyzer.start_fish

            if self.analyzer.processed_version != last_ver:
                last_ver = self.analyzer.processed_version
                if fighting:
                    force = self.analyzer.force
                    self.ctl.on_frame(self.analyzer.frame_time, force)
                    if 0.80 <= force < 0.99:
                        reached_high = True
                    if reached_high and 0.05 < force < 0.99:
                        if self._fight_high_min is None or force < self._fight_high_min:
                            self._fight_high_min = float(force)
                    if not ramp_logged and 0.60 <= force < 0.99:
                        ramp_logged = True
                        if self._verbose:
                            self.log(f'蓄力至 60% 用时 {t - start:.2f}s（点击 {self.ctl.n_clicks} 次）')

            if fighting:
                ended_since = None
                burst = self.analyzer.burst
                force = self.analyzer.force
                if burst < 0.85:
                    burst_armed = True
                    burst_cutscene_seen = False
                if burst >= 0.985:
                    if burst_full_since is None:
                        burst_full_since = t
                else:
                    burst_full_since = None

                elapsed_burst = t - last_burst
                force_frozen = (not burst_armed) and elapsed_burst >= 0.55 and is_force_frozen(self.ctl.frames, t)
                if force_frozen:
                    burst_cutscene_seen = True

                burst_force = (
                    min(float(fcfg.burst_force), self.analyzer.marker - 0.02)
                    if self.analyzer.marker
                    else float(fcfg.burst_force)
                )
                eff_ceiling = None
                if burst >= 0.85:
                    eff_ceiling = min(0.94, max(self.ctl.ceiling, burst_force + 0.08))

                burst_ready_hold = burst_full_since is not None and (t - burst_full_since) >= 0.25
                retry_burst = (
                    not burst_armed
                    and (
                        elapsed_burst > 4.8
                        or (not burst_cutscene_seen and elapsed_burst > 1.05 and not force_frozen)
                    )
                )
                can_burst = (burst_armed and elapsed_burst > 1.2) or retry_burst
                should_burst = burst_ready_hold and burst_force <= force < 0.99 and can_burst

                if should_burst:
                    gap_since_click = t - self.ctl.last_click
                    if gap_since_click < 0.030:
                        self.timer.wait(0.030 - gap_since_click)
                    burst_armed = False
                    burst_cutscene_seen = False
                    burst_full_since = None
                    last_burst = time.perf_counter()
                    burst_dist = max(self.drag_distance, int(self.resolution[1] * 0.30))
                    self.touch.drag_rel(
                        self.cfg.coords['reel'], Direction.UP, burst_dist, step_length=16, step_delay=0.008
                    )
                    self.ctl.disturb_t = time.perf_counter()
                    if self._verbose:
                        self.log(
                            f'触发爆发！(burst={burst:.2f}, force={force:.2f}, marker={self.analyzer.marker or 0.0:.2f})'
                        )
                    else:
                        self.log('触发爆发收线！')
                    self.timer.wait(0.06)
                else:
                    if self.ctl.allow(t, eff_ceiling=eff_ceiling):
                        self.touch.click_rel(self.cfg.coords['reel'], hold_sec=0.012)
                        self.ctl.on_click(time.perf_counter(), pressed_at=t)

                    if self.analyzer.is_swing and (t - last_swing) > 1.0:
                        self.analyzer.is_swing = False
                        last_swing = t
                        swing_pt = self.analyzer.swing_rel
                        self.touch.drag_rel(swing_pt, Direction.LEFT, self.drag_distance, step_length=8, step_delay=0.008)
                        self.touch.drag_rel(swing_pt, Direction.RIGHT, self.drag_distance, step_length=8, step_delay=0.008)
                        self.ctl.disturb_t = time.perf_counter()
            else:
                if ended_since is None:
                    ended_since = t
                elif (t - ended_since) > 1.2 or self.analyzer.start_kill or self._peek_result() is not None:
                    return t - start

            if (t - start) > self.MAX_FIGHT or self._stream_dead():
                if not self._stream_dead():
                    self.log('遛鱼超时')
                return t - start

            self.timer.wait(0.003)

        return time.perf_counter() - start

    def _kill_sequence(self) -> bool:
        self.analyzer.kill_watch = True
        try:
            start = time.perf_counter()
            while self.running and not self.analyzer.start_kill and not self.analyzer.start_fish:
                if self.results.detect(self._frame())[0] is not None or (time.perf_counter() - start) > 2.8:
                    return False
                self.timer.wait(0.02)
            if not self.running or not self.analyzer.start_kill:
                return False

            self._set_phase('kill', 'QTE斩杀')
            self.timer.wait(0.15)
            wait_res_start = time.perf_counter()
            last_res: list[str] | None = None
            last_ver = -1
            stable_hits = 0
            sent_version: int | None = None

            while self.analyzer.start_kill and self.running:
                if self._stream_dead():
                    return False
                ver = self.analyzer.processed_version
                if ver == sent_version:
                    self.timer.wait(0.015)
                    continue
                res = self.analyzer.kill_res
                if res:
                    if ver != last_ver:
                        last_ver = ver
                        if res == last_res:
                            stable_hits += 1
                        else:
                            last_res = list(res)
                            stable_hits = 1
                    if stable_hits >= 2 or (time.perf_counter() - wait_res_start) > 0.65:
                        self.log(f"斩杀序列：{' '.join(res)}")
                        sent_version = ver
                        self.touch.tap_qte_sequence(res)
                        last_res = None
                        stable_hits = 0
                        wait_res_start = time.perf_counter()
                        t_after = time.perf_counter()
                        while self.running and (time.perf_counter() - t_after) < 1.3:
                            if self._peek_result() is not None or self.analyzer.start_fish or not self.analyzer.start_kill:
                                break
                            self.timer.wait(0.05)
                        if not self.analyzer.start_kill or self._peek_result() is not None:
                            break
                        continue
                elif (time.perf_counter() - wait_res_start) > 3.0:
                    break
                self.timer.wait(0.015)

            if self._peek_result() is None and not self.analyzer.start_fish:
                self.timer.wait(0.25)
            return True
        finally:
            self.analyzer.kill_watch = False

    def _peek_result(self) -> str | None:
        return self.results.detect(self._frame())[0]

    def _wait_result(self, timeout: float = 9.0) -> str | None:
        self._set_phase('result', '等待结算')
        start = time.perf_counter()
        nudge_times = (2.8, 5.2, 7.4)
        nudge_idx = 0
        uncertain_since: float | None = None
        last_frm = None

        while self.running:
            if self._stream_dead():
                return None
            frm = self._frame()
            if frm is not None and frm is not last_frm:
                last_frm = frm
                outcome = self.results.detect(frm)[0]
                if outcome in ('caught', 'broke', 'missed'):
                    return outcome
                if outcome == 'ended' and uncertain_since is None:
                    uncertain_since = time.perf_counter()
                    self._unknown_frame = frm

            now = time.perf_counter()
            if uncertain_since is not None:
                if (now - uncertain_since) >= 0.45:
                    return 'ended'
                self.timer.wait(0.045)
                continue

            if self.analyzer.start_fish:
                return None
            elapsed = now - start
            if self.analyzer.start_kill:
                if elapsed >= min(timeout, 0.8):
                    return None
                self.timer.wait(0.05)
                continue

            if nudge_idx < len(nudge_times) and elapsed >= nudge_times[nudge_idx]:
                nudge_idx += 1
                self.touch.click_rel([0.50, 0.90], hold_sec=0.02)

            if elapsed > timeout:
                return None
            self.timer.wait(0.05)

        return None

    def _finish_cast(self, outcome: str | None, duration: float | None) -> None:
        if outcome == 'caught':
            self.stats.caught += 1
        elif outcome == 'broke':
            self.stats.broke += 1
        elif outcome == 'missed':
            self.stats.missed += 1
        elif outcome == 'ended':
            self.stats.ended += 1

        fought = outcome in ('caught', 'broke') and duration is not None
        if self.auto and fought:
            self.tuner.ceiling, why = self.tuner.on_result(
                outcome == 'caught', self.ctl.max_force, self.ctl.overshoots
            )
            self.log(why)

        adaptive = {
            'ceiling': round(self.tuner.ceiling, 3),
            'hook_lat': round(self.hook_base_latency, 4),
            'hook_rev': 2.0,
            **self.ctl.model(),
        }
        self.cfg.adaptive = adaptive
        if self.on_adaptive_update is not None:
            self.on_adaptive_update(adaptive)
