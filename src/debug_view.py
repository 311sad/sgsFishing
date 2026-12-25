# -*- coding: utf-8 -*-
"""OpenCV 实时调试画窗与一键诊断抓图工具。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from src.vision.common import cv_imwrite

WINDOW_TITLE = 'sgsFishing Debug  [Space:Start/Pause | F9:Hide | F10:Shot | Esc:Quit]'


def annotate_frame(
    frame: np.ndarray,
    snap: dict[str, Any],
    *,
    is_running: bool,
    phase_text: str,
    ceiling: float,
    fps: float,
    capture_ms: float,
    stats_line: str,
) -> np.ndarray:
    """在画面副本上叠加全部视觉检测框、红心指针与状态 HUD。"""
    canvas = frame.copy()
    h, w = canvas.shape[:2]

    # 1. 张力条框 + 游戏爆发竖针（红）+ 程序控线上限（绿）
    t_tl, t_br = snap.get('tension_box') or (None, None)
    if t_tl and t_br:
        cv2.rectangle(canvas, t_tl, t_br, (255, 160, 0), 2)
        marker = snap.get('marker')
        if marker is not None:
            mx = int(t_tl[0] + marker * (t_br[0] - t_tl[0]))
            cv2.line(canvas, (mx, t_tl[1] - 3), (mx, t_br[1] + 3), (0, 0, 255), 2)
        if 0.0 < ceiling <= 1.0:
            cx = int(t_tl[0] + ceiling * (t_br[0] - t_tl[0]))
            cv2.line(canvas, (cx, t_tl[1] - 4), (cx, t_br[1] + 4), (60, 235, 90), 2)

    # 2. 爆发条框
    b_tl, b_br = snap.get('burst_box') or (None, None)
    if b_tl and b_br:
        cv2.rectangle(canvas, b_tl, b_br, (220, 220, 0), 1)

    # 3. 斩杀 QTE 识别区
    q_tl, q_br = snap.get('qte_box') or (None, None)
    if q_tl and q_br:
        q_color = (255, 0, 255) if snap.get('in_kill') else (120, 80, 140)
        cv2.rectangle(canvas, q_tl, q_br, q_color, 2 if snap.get('in_kill') else 1)
        q_res = snap.get('kill_res') or []
        if q_res:
            cv2.putText(
                canvas,
                'QTE: ' + ' '.join(q_res),
                (q_tl[0], max(24, q_tl[1] - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 100, 255),
                2,
            )

    # 4. 摆竿图标区
    swing_box = snap.get('swing_box')
    if swing_box is not None:
        s_tl, s_br = swing_box
        s_color = (0, 255, 255) if snap.get('is_swing') else (100, 150, 150)
        cv2.rectangle(canvas, s_tl, s_br, s_color, 2 if snap.get('is_swing') else 1)

    # 5. 提竿红心量条与指针
    hz = snap.get('hook_zones') or ()
    hx = snap.get('hook_x')
    hp = snap.get('hook_pointer')
    if hx and len(hz) >= 2:
        x0, x1 = hx
        (t0, t1), (b0, b1) = hz[0], hz[1]
        cv2.rectangle(canvas, (x0, t0), (x1, b1), (0, 220, 0), 1)
        cv2.rectangle(canvas, (x0, t1), (x1, b0), (0, 60, 255), 2)
        bullseye = int(round(0.5 * (t1 + b0)))
        cv2.line(canvas, (max(0, x0 - 12), bullseye), (min(w - 1, x1 + 12), bullseye), (255, 255, 255), 1)
        if hp is not None:
            py = int(round(hp))
            cv2.line(canvas, (max(0, x0 - 16), py), (min(w - 1, x1 + 16), py), (0, 255, 255), 2)

    # 6. 顶部紧凑半透明状态栏（纯英文/数字避免 OpenCV 默认字体中文乱码）
    overlay = canvas.copy()
    cv2.rectangle(overlay, (0, 0), (w, 30), (20, 20, 24), -1)
    cv2.rectangle(overlay, (0, h - 22), (w, h), (20, 20, 24), -1)
    cv2.addWeighted(overlay, 0.72, canvas, 0.28, 0, canvas)

    state_tag = 'RUN' if is_running else 'PAUSE'
    state_color = (80, 240, 120) if is_running else (0, 190, 255)
    top_text = (
        f'[{state_tag}] {phase_text} | '
        f'T:{snap.get("force", 0.0):.2f}/{ceiling:.2f} B:{snap.get("burst", 0.0):.2f} | '
        f'{fps:.0f}fps ({capture_ms:.1f}ms)'
    )
    cv2.putText(canvas, top_text, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.50, state_color, 1, cv2.LINE_AA)

    bot_text = f'[Space] Start/Pause  [F9] Hide  [F10] Shot  [Esc] Quit  |  {stats_line}'
    cv2.putText(canvas, bot_text, (8, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.43, (215, 215, 215), 1, cv2.LINE_AA)
    return canvas


class DebugView:
    """主线程驱动的 OpenCV 实时调试画窗。"""

    def __init__(self, shot_dir: str | Path = 'debug_shots'):
        self.visible = False
        self.shot_dir = Path(shot_dir)

    def toggle(self) -> bool:
        if self.visible:
            self.close()
        else:
            self.open()
        return self.visible

    def open(self) -> None:
        if not self.visible:
            cv2.namedWindow(WINDOW_TITLE, cv2.WINDOW_NORMAL)
            self.visible = True

    def close(self) -> None:
        if self.visible:
            try:
                cv2.destroyWindow(WINDOW_TITLE)
            except Exception:
                pass
            self.visible = False

    def render(
        self,
        snap: dict[str, Any],
        *,
        is_running: bool,
        phase_key: str,
        ceiling: float,
        fps: float,
        capture_ms: float,
        stats_ascii: str,
    ) -> int:
        """刷新画窗并返回 waitKeyEx 按键码（窗口关闭时返回 -1）。"""
        if not self.visible:
            return -1
        frame = snap.get('frame')
        if frame is not None:
            annotated = annotate_frame(
                frame,
                snap,
                is_running=is_running,
                phase_text=phase_key,
                ceiling=ceiling,
                fps=fps,
                capture_ms=capture_ms,
                stats_line=stats_ascii,
            )
            cv2.imshow(WINDOW_TITLE, annotated)
        key = int(cv2.waitKeyEx(1))
        # 检测用户是否手动点了右上角 X 关闭窗口
        try:
            if cv2.getWindowProperty(WINDOW_TITLE, cv2.WND_PROP_VISIBLE) < 1:
                self.visible = False
        except Exception:
            self.visible = False
        return key

    def save_shot(
        self,
        snap: dict[str, Any],
        *,
        is_running: bool,
        phase_key: str,
        ceiling: float,
        fps: float,
        capture_ms: float,
        stats_ascii: str,
    ) -> tuple[Path, Path] | None:
        frame = snap.get('frame')
        if frame is None:
            return None
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
        raw_path = self.shot_dir / f'shot_{stamp}_raw.png'
        dbg_path = self.shot_dir / f'shot_{stamp}_debug.png'
        annotated = annotate_frame(
            frame,
            snap,
            is_running=is_running,
            phase_text=phase_key,
            ceiling=ceiling,
            fps=fps,
            capture_ms=capture_ms,
            stats_line=stats_ascii,
        )
        cv_imwrite(raw_path, frame)
        cv_imwrite(dbg_path, annotated)
        return raw_path, dbg_path
