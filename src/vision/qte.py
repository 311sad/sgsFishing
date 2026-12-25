# -*- coding: utf-8 -*-
"""遛鱼视觉检测（张力条/爆发条/沙漏/摆竿）与 8 键 QTE 斩杀识别。

QTE 识别采用三层渐进抗干扰方案：
1. 霍夫圆定位 + 逐圆 8 模板匹配；
2. 8 模板多峰 NMS 直扫（免霍夫圆，且按行聚类剔除孤立噪点）；
3. 梯度轮廓增强（Sobel 梯度幅值模板匹配），抵抗暗色鱼塘背景与金色光环高亮变色。
"""
from __future__ import annotations

import cv2
import numpy as np

from src.vision.common import asset_path, cv_imread

QTE_FILES: tuple[tuple[str, str], ...] = (
    ('up', 'u.png'),
    ('down', 'd.png'),
    ('left', 'l.png'),
    ('right', 'r.png'),
    ('feng', 'feng.png'),
    ('huo', 'huo.png'),
    ('lei', 'lei.png'),
    ('dian', 'dian.png'),
)

FILL_V = 195


def _grad_mag(gray: np.ndarray) -> np.ndarray:
    """计算归一化梯度幅值图（只看轮廓形状，弱化底色和光环亮度变化）。"""
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    m = float(mag.max())
    if m > 1e-5:
        mag = (mag / m) * 255.0
    return mag.astype(np.uint8)


def read_bar_fill(frame: np.ndarray, tl: tuple[int, int], br: tuple[int, int]) -> float:
    """读取水平进度条（张力条 / 爆发条）填充比例 0~1。"""
    roi = frame[tl[1]:br[1], tl[0]:br[0]]
    if roi.size == 0:
        return 0.0
    val = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 2] if roi.ndim == 3 else roi
    h = val.shape[0]
    band = val[int(h * 0.25):max(int(h * 0.25) + 1, int(h * 0.80))]
    lit = (band >= FILL_V).mean(axis=0) >= 0.5
    idx = np.where(lit)[0]
    return float(idx.max() + 1) / float(val.shape[1]) if len(idx) else 0.0


def find_tension_marker(frame: np.ndarray, tl: tuple[int, int], br: tuple[int, int]) -> float | None:
    """检测张力条上的爆发竖针位置（0~1），未检出返回 None。"""
    roi = frame[tl[1]:br[1], tl[0]:br[0]]
    if roi.size == 0 or roi.ndim != 3:
        return None
    col = np.median(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 2], axis=0)
    for x in range(2, len(col) - 4):
        if col[x] < 125 and (col[x + 1] - col[x]) > 40 and col[x + 2] > 130 and col[x + 3] > 130:
            return float(x + 2) / float(len(col))
    return None


class FishingStateDetector:
    """沙漏（遛鱼态）与摆竿黄标检测。"""

    def __init__(self, width: int, height: int):
        self.width = int(width)
        self.height = int(height)
        self.fish_size = (max(8, self.width // 20), max(8, self.width // 20))
        self.swing_size = (max(12, self.width // 10), max(8, self.height // 15))
        self.finish_tpl = cv2.resize(cv_imread(asset_path('finish.png')), self.fish_size, interpolation=cv2.INTER_LINEAR)
        self.swing_tpl = cv2.resize(
            cv2.cvtColor(cv_imread(asset_path('swing.png')), cv2.COLOR_BGR2GRAY),
            self.swing_size,
            interpolation=cv2.INTER_LINEAR,
        )
        self.swing_box: tuple[tuple[int, int], tuple[int, int]] | None = None
        self.swing_rel: list[float] | None = None

    def is_fighting(self, frame: np.ndarray) -> bool:
        """仅在左上角搜索沙漏图标，天然排除画面中间偏左的提竿量条沙漏。"""
        h, w = frame.shape[:2]
        roi = frame[:max(self.fish_size[1] + 2, int(h * 0.30)), :max(self.fish_size[0] + 2, int(w * 0.26))]
        if roi.shape[0] < self.finish_tpl.shape[0] or roi.shape[1] < self.finish_tpl.shape[1]:
            return False
        res = cv2.matchTemplate(roi, self.finish_tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        return bool(score > 0.75 and loc[0] < w * 0.22)

    def locate_swing(self, gray: np.ndarray) -> bool:
        if self.swing_box is not None:
            return True
        if gray.shape[0] < self.swing_tpl.shape[0] or gray.shape[1] < self.swing_tpl.shape[1]:
            return False
        res = cv2.matchTemplate(gray, self.swing_tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score > 0.75:
            x0, y0 = int(loc[0]), int(loc[1])
            x1, y1 = x0 + self.swing_size[0], y0 + self.swing_size[1]
            self.swing_box = ((x0, y0), (x1, y1))
            self.swing_rel = [
                round((x0 + self.swing_size[0] // 2) / float(self.width), 4),
                round((y0 + self.swing_size[1] // 2) / float(self.height), 4),
            ]
            return True
        return False

    def is_swing_lit(self, frame: np.ndarray, gray: np.ndarray | None = None) -> bool:
        if self.swing_box is None:
            return False
        (x0, y0), (x1, y1) = self.swing_box
        g = gray if gray is not None else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        res = cv2.matchTemplate(g, self.swing_tpl, cv2.TM_CCOEFF_NORMED)
        if float(res.max()) <= 0.75:
            return False
        roi = frame[y0:y1, x0:x1]
        if roi.size == 0:
            return False
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (15, 70, 110), (35, 255, 255))
        return (cv2.countNonZero(mask) / float(mask.size)) > 0.10


class QteDetector:
    """斩杀界面的 8 键序列识别器（上下左右 + 风火雷电）。"""

    def __init__(self, width: int, conf: float = 0.65):
        self.btn_size = (max(12, int(width) // 20), max(12, int(width) // 20))
        self.conf = float(conf)
        self.gray_tpls: dict[str, np.ndarray] = {}
        self.grad_tpls: dict[str, np.ndarray] = {}
        for name, fname in QTE_FILES:
            raw = cv_imread(asset_path(fname), cv2.IMREAD_GRAYSCALE)
            resized = cv2.resize(raw, self.btn_size, interpolation=cv2.INTER_LINEAR)
            self.gray_tpls[name] = resized
            self.grad_tpls[name] = _grad_mag(resized)

    def detect_active(self, frame: np.ndarray, tl: tuple[int, int], br: tuple[int, int]) -> bool:
        """检查斩杀区是否存在任意 8 键按钮，避免单模板 u.png 漏检。"""
        h, w = frame.shape[:2]
        x0, y0 = max(0, tl[0] - 8), max(0, tl[1] - 8)
        x1, y1 = min(w, br[0] + 8), min(h, br[1] + 8)
        roi = frame[y0:y1, x0:x1]
        if roi.size == 0:
            return False
        roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        for tpl in self.gray_tpls.values():
            if roi_gray.shape[0] < tpl.shape[0] or roi_gray.shape[1] < tpl.shape[1]:
                continue
            if float(cv2.matchTemplate(roi_gray, tpl, cv2.TM_CCOEFF_NORMED).max()) >= 0.68:
                return True
        return False

    @staticmethod
    def _crop_square(gray: np.ndarray, cx: int, cy: int, size: int) -> np.ndarray:
        half = size // 2
        x1 = max(0, cx - half)
        y1 = max(0, cy - half)
        x2 = min(gray.shape[1], cx + half)
        y2 = min(gray.shape[0], cy + half)
        return gray[y1:y2, x1:x2]

    def _match_circles(self, roi_gray: np.ndarray, circles: np.ndarray) -> list[str]:
        coords = sorted(np.uint16(np.around(circles)).tolist(), key=lambda c: c[0])
        out: list[str] = []
        for cx, cy, r in coords:
            cropped = self._crop_square(roi_gray, int(cx), int(cy), round(int(r) * 3))
            scores: dict[str, float] = {}
            for name, tpl in self.gray_tpls.items():
                if cropped.shape[0] < tpl.shape[0] or cropped.shape[1] < tpl.shape[1]:
                    continue
                score = float(cv2.matchTemplate(cropped, tpl, cv2.TM_CCOEFF_NORMED).max())
                if score > self.conf:
                    scores[name] = score
            if scores:
                out.append(max(scores, key=scores.get))
        return out

    def _nms_scan(
        self,
        roi_img: np.ndarray,
        tpl_map: dict[str, np.ndarray],
        threshold: float,
    ) -> list[str]:
        hits: list[tuple[float, int, int, str]] = []
        btn_w = max(12, self.btn_size[0])
        for name, tpl in tpl_map.items():
            if roi_img.shape[0] < tpl.shape[0] or roi_img.shape[1] < tpl.shape[1]:
                continue
            res = cv2.matchTemplate(roi_img, tpl, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= threshold)
            for y, x in zip(ys.tolist(), xs.tolist()):
                hits.append((float(res[y, x]), x + tpl.shape[1] // 2, y + tpl.shape[0] // 2, name))
        if not hits:
            return []
        hits.sort(key=lambda item: -item[0])
        kept: list[tuple[float, int, int, str]] = []
        min_dx = max(18, int(btn_w * 0.65))
        for score, cx, cy, name in hits:
            if all(abs(cx - kx) >= min_dx for _, kx, _, _ in kept):
                kept.append((score, cx, cy, name))

        # 若检出多个按钮，按同一水平行（y 偏差 <= 0.75 * btn_w）过滤背景孤立误报
        if len(kept) >= 3:
            ys_sorted = sorted(k[2] for k in kept)
            y_med = ys_sorted[len(ys_sorted) // 2]
            row_kept = [k for k in kept if abs(k[2] - y_med) <= int(btn_w * 0.75)]
            if len(row_kept) >= 2:
                kept = row_kept

        kept.sort(key=lambda item: item[1])
        return [name for _, _, _, name in kept]

    def match_sequence(self, frame: np.ndarray, tl: tuple[int, int], br: tuple[int, int]) -> list[str] | None:
        """返回从左到右的 QTE 按键列表（如 ['up', 'feng', 'right']），识别失败返回 None。"""
        roi = frame[tl[1]:br[1], tl[0]:br[0]]
        if roi.size == 0:
            return None
        roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi

        # 路径 1：霍夫圆定位 + 模板匹配
        _, thresh = cv2.threshold(roi_gray, 100, 255, cv2.THRESH_BINARY)
        min_r = max(6, round(self.btn_size[1] / 2 - 5))
        max_r = round(self.btn_size[1] / 2 + 5)
        circles = cv2.HoughCircles(
            thresh,
            cv2.HOUGH_GRADIENT,
            1,
            max(20, int(self.btn_size[0] * 0.9)),
            param1=50,
            param2=20,
            minRadius=min_r,
            maxRadius=max_r,
        )
        if circles is not None:
            matched = self._match_circles(roi_gray, circles[0])
            if len(matched) == circles.shape[1] and len(matched) >= 2:
                return matched

        # 路径 2：8 模板灰度 NMS 直扫
        direct = self._nms_scan(roi_gray, self.gray_tpls, threshold=max(0.58, self.conf - 0.05))
        if len(direct) >= 2:
            return direct

        # 路径 3：梯度轮廓 NMS 兜底（抗暗图与金色光环过曝变色）
        roi_grad = _grad_mag(roi_gray)
        grad_res = self._nms_scan(roi_grad, self.grad_tpls, threshold=max(0.45, self.conf - 0.16))
        if len(grad_res) >= 2:
            return grad_res

        return None
