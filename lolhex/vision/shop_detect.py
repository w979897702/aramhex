"""商店标题栏小范围检测，使用已有识别线程和物理像素坐标。"""
from __future__ import annotations

from functools import cache

import numpy as np

from . import capture, window
from .window import Rect


def shop_region(rect):
    # 以客户区高度为基准截取居中商店的标题带，包含上下移动余量。
    width = min(rect.width, round(rect.height * 1.22))
    return Rect(rect.left + (rect.width - width) // 2, rect.top + round(rect.height * .085),
                width, round(rect.height * .16))


def covered(roi, masks):
    area = 0
    for r in masks:
        w = max(0, min(roi.right, r.right) - max(roi.left, r.left))
        h = max(0, min(roi.bottom, r.bottom) - max(roi.top, r.top))
        area += w * h
    return area > roi.width * roi.height * .25


@cache
def _cross_templates():
    import cv2
    templates = []
    for size in (10, 14, 18):
        cross = np.zeros((size, size), np.uint8)
        cv2.line(cross, (0, 0), (size-1, size-1), 1, 1 if size == 10 else 2)
        cv2.line(cross, (size-1, 0), (0, size-1), 1, 1 if size == 10 else 2)
        templates.append(cross)
    return tuple(templates)


def anchors(image, *, close_masked=False, already_open=False):
    """深色页签栏上的金色文字与同一高度的关闭叉，两个条件都需要满足。"""
    import cv2
    if image is None or image.size == 0 or image.ndim != 3 or image.shape[2] != 3:
        return None
    frame = cv2.resize(image, (976, 128), interpolation=cv2.INTER_AREA)
    if frame.max() < 12:
        return None
    b, g, r = cv2.split(frame.astype(np.int16))
    dark = (b >= r) & (g < 85) & (r < 80) & (b < 110)
    gold = (r > 135) & (g > 105) & (r >= g) & (g > b + 12)
    bright = ((r > 145) & (g > 115) & (b > 60)).astype(np.uint8)
    def has_tabs(center):
        band = slice(max(0, center - 22), min(128, center + 22))
        if dark[band, 200:710].mean() < .60:
            return False
        tabs = gold[band, 75:565]
        return sum(np.count_nonzero(group) >= 14 for group in np.array_split(tabs, 5, axis=1)) >= 2

    # 允许不同界面缩放，按模板相似度寻找右上角叉形。
    for cross in _cross_templates():
        size = len(cross)
        scores = cv2.matchTemplate(bright[:, 735:], cross, cv2.TM_CCOEFF_NORMED)
        _, score, _, (_, y) = cv2.minMaxLoc(scores)
        if score < .60:
            continue
        if has_tabs(y + size // 2):
            return True
    # 右侧详情展开后可能刚好挡住关闭叉。页签仍在时不因自己的遮罩来回开关。
    if close_masked and any(has_tabs(y) for y in range(8, 128, 16)):
        return True if already_open else None
    return False


class ShopDetector:
    def __init__(self):
        self.open = False
        self._count = 0
        self._due = 0.
        self._target = None
        self._unknown_since = None

    def _observe_scan(self, detected, now):
        if detected is not None:
            self._unknown_since = None
        elif self._unknown_since is None:
            self._unknown_since = now
        elif now - self._unknown_since >= 4:
            self.open = False
        return self.observe(detected)

    def observe(self, detected):
        if detected is None or bool(detected) == self.open:
            self._count = 0
        else:
            self._count += 1
            if self._count >= 2:
                self.open = bool(detected)
                self._count = 0
        return self.open

    def scan(self, rect, now, *, enabled, offer=False):
        if not enabled:
            self.__init__()
            return False
        if offer:
            return self._observe_scan(None, now)
        if now < self._due:
            return self.open
        self._due = now + .6
        if self._target != rect:
            self._target = rect
            self._count = 0
        roi = shop_region(rect)
        masks = window.drawn_rects()
        # grab 已按物理坐标涂黑浮窗。优先检查页签区是否仍然可见。
        tabs = Rect(roi.left, roi.top, int(roi.width * .6), roi.height)
        if covered(tabs, masks):
            return self._observe_scan(None, now)
        try:
            right = any(r.right > roi.left + roi.width * .75 and r.left < roi.right
                        and r.bottom > roi.top and r.top < roi.bottom for r in masks)
            detected = anchors(capture.grab(roi), close_masked=right, already_open=self.open)
        except Exception:
            detected = None
        return self._observe_scan(detected, now)
