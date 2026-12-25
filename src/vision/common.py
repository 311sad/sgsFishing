# -*- coding: utf-8 -*-
"""视觉公用工具：中文路径图片读写、资产路径解析与相对坐标映射。"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from src.config import APP_ROOT, ASSETS_ROOT

ASSETS_DIR = ASSETS_ROOT if ASSETS_ROOT.is_dir() else (APP_ROOT / 'assets')


def asset_path(name: str) -> Path:
    return ASSETS_DIR / name


def cv_imread(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f'模板文件不存在: {p}')
    data = np.fromfile(str(p), dtype=np.uint8)
    img = cv2.imdecode(data, flags)
    if img is None:
        raise ValueError(f'无法解码图片文件: {p}')
    return img


def cv_imwrite(path: str | Path, image: np.ndarray, ext: str | None = None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    suffix = ext or p.suffix or '.png'
    params = [cv2.IMWRITE_JPEG_QUALITY, 94] if suffix.lower() in ('.jpg', '.jpeg') else []
    ok, encoded = cv2.imencode(suffix, image, params)
    if not ok:
        raise RuntimeError(f'编码图片失败: {p}')
    p.write_bytes(encoded.tobytes())
    return p


class CoordMapper:
    """将 0~1 相对坐标换算为当前视觉分辨率像素坐标。"""

    def __init__(self, width: int, height: int):
        self.width = int(width)
        self.height = int(height)

    def to_px(self, rx: float, ry: float) -> tuple[int, int]:
        return int(round(rx * self.width)), int(round(ry * self.height))
