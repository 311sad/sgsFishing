# -*- coding: utf-8 -*-
"""结算框、待抛竿按钮与缺饵弹窗识别模块。"""
from __future__ import annotations

from pathlib import Path
from time import time_ns

import cv2
import numpy as np

from src.vision.common import asset_path, cv_imread, cv_imwrite

BASE_W, BASE_H = 800, 448

TEMPLATE_FILES: dict[str, str] = {
    'again': 'again.png',
    'price': 'result_price.png',
    'broke': 'result_broke.png',
    'missed': 'result_missed.png',
    'bait_empty': 'bait_empty.png',
    'bait_use': 'bait_use.png',
    'cast_btn': 'cast_btn.png',
}


class ResultDetector:
    AGAIN_THRESHOLD = 0.70
    TITLE_THRESHOLD = 0.65
    PRICE_THRESHOLD = 0.56
    BAIT_THRESHOLD = 0.70
    CAST_THRESHOLD = 0.72

    def __init__(self, width: int, height: int):
        self.width = int(width)
        self.height = int(height)
        self.templates: dict[str, np.ndarray] = {}
        self.gray_templates: dict[str, np.ndarray] = {}
        for key, fname in TEMPLATE_FILES.items():
            img = cv_imread(asset_path(fname))
            h, w = img.shape[:2]
            size = (max(1, round(w * self.width / BASE_W)), max(1, round(h * self.height / BASE_H)))
            resized = cv2.resize(img, size, interpolation=cv2.INTER_LINEAR)
            self.templates[key] = resized
            self.gray_templates[key] = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)

    def _match(self, frame: np.ndarray, key: str) -> tuple[float, tuple[int, int]]:
        res = cv2.matchTemplate(frame, self.templates[key], cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        return float(score), (int(loc[0]), int(loc[1]))

    def _match_gray(self, frame: np.ndarray, key: str) -> tuple[float, tuple[int, int]]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        res = cv2.matchTemplate(gray, self.gray_templates[key], cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        return float(score), (int(loc[0]), int(loc[1]))

    def detect(self, frame: np.ndarray | None) -> tuple[str | None, tuple[int, int] | None]:
        """返回 (outcome, 「再钓一次」中心坐标)；无结算框返回 (None, None)。

        outcome: 'caught' / 'broke' / 'missed' / 'ended'
        """
        if frame is None or frame.shape[0] < self.templates['again'].shape[0]:
            return None, None
        score, loc = self._match(frame, 'again')
        if score < self.AGAIN_THRESHOLD:
            return None, None

        th, tw = self.templates['again'].shape[:2]
        center = (loc[0] + tw // 2, loc[1] + th // 2)

        broke = self._match(frame, 'broke')[0]
        missed = self._match(frame, 'missed')[0]
        if max(broke, missed) >= self.TITLE_THRESHOLD:
            return ('broke' if broke >= missed else 'missed'), center

        price = max(self._match(frame, 'price')[0], self._match_gray(frame, 'price')[0])
        if price >= self.PRICE_THRESHOLD:
            return 'caught', center

        if score >= 0.82 and center[0] < frame.shape[1] * 0.725 and max(broke, missed) < 0.60:
            return 'caught', center

        return 'ended', center

    def diagnose(self, frame: np.ndarray | None, save: bool = False, shot_dir: str | Path = 'debug_shots') -> str:
        if frame is None:
            return '无可用画面'
        fh, fw = frame.shape[:2]
        keys = ('again', 'price', 'broke', 'missed')
        if any(fh < self.templates[k].shape[0] or fw < self.templates[k].shape[1] for k in keys):
            return f'画面尺寸异常 {fw}x{fh}'
        scores = {k: self._match(frame, k)[0] for k in keys}
        scores['gray_price'] = self._match_gray(frame, 'price')[0]
        report = ' '.join(f'{k}={v:.3f}' for k, v in scores.items())
        if save:
            root = Path(shot_dir)
            out = root / f'unknown_{time_ns()}.jpg'
            cv_imwrite(out, frame, ext='.jpg')
            for old in sorted(root.glob('unknown_*.jpg'))[:-20]:
                old.unlink(missing_ok=True)
            report += f' 已存图 {out}'
        return report

    def cast_ready(self, frame: np.ndarray | None) -> tuple[int, int] | None:
        """检测右下角「抛竿」按钮，命中时返回圆形按钮正中心坐标 (cx, cy)。"""
        if frame is None:
            return None
        h, w = frame.shape[:2]
        tpl = self.templates['cast_btn']
        th, tw = tpl.shape[:2]
        x0, x1 = int(w * 0.68), int(w * 0.99)
        y0, y1 = int(h * 0.58), int(h * 0.99)
        if (x1 - x0) < tw or (y1 - y0) < th:
            return None
        roi = frame[y0:y1, x0:x1]
        res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if float(score) < self.CAST_THRESHOLD:
            return None
        cx = x0 + int(loc[0]) + tw // 2
        cy = max(0, y0 + int(loc[1]) + th // 2 - int(round(0.06 * h)))
        return (cx, cy)

    def bait_empty(self, frame: np.ndarray | None) -> bool:
        if frame is None:
            return False
        return self._match(frame, 'bait_empty')[0] >= self.BAIT_THRESHOLD

    def bait_use_buttons(self, frame: np.ndarray | None) -> list[tuple[int, int]]:
        if frame is None:
            return []
        tpl = self.templates['bait_use']
        res = cv2.matchTemplate(frame, tpl, cv2.TM_CCOEFF_NORMED)
        th, tw = tpl.shape[:2]
        candidates = np.argwhere(res >= self.BAIT_THRESHOLD).tolist()
        candidates.sort(key=lambda p: -float(res[p[0], p[1]]))
        buttons: list[tuple[int, int]] = []
        for y, x in candidates:
            if all(abs(x - bx) > tw // 2 or abs(y - by) > th // 2 for bx, by in buttons):
                buttons.append((int(x), int(y)))
        buttons.sort(key=lambda p: p[1])
        return [(x + tw // 2, y + th // 2) for x, y in buttons]
