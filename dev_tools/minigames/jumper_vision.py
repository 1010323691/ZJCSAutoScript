"""
跳跃闯关（史莱姆大冒险）的画面识别，输入是 360x640 的 BGR 帧。

背景随高度换（森林、树冠、蓝天白云、星空），识别都要在这几种背景上成立：
- 砖块：固定的深蓝色（普通）和棕色（碎裂砖，能踩一次），按颜色找扁长连通块。
- 角色：用身体内部（28x24，不带背景）做模板匹配，再核对体色；被屏幕左右边缘切掉一半时用半张模板。
  只按颜色找会在白云背景上丢失，只按模板分数会卡在树叶上。
- 怪物：黄绿 / 米色连通块，且轮廓线密、有深色描边（树叶是平滑的，没有深色）。
"""
import cv2
import numpy as np

from dev_tools.minigames.common import ASSETS


def platforms(frame):
    """[(种类, 中心x, 顶部y, 宽)]"""
    result = []
    for kind, low, high in (('normal', (60, 34, 16), (90, 60, 42)), ('brown', (45, 88, 105), (80, 122, 145))):
        mask = cv2.inRange(frame, np.array(low), np.array(high))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 15), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if w >= 30 and 5 <= h <= 18 and area > w * h * 0.5:
                result.append((kind, x + w / 2, y, w))
    return sorted(result, key=lambda p: p[2])


class SlimeFinder:
    """返回角色 (中心x, 底部y)，找不到返回 None。优先在上一帧位置附近找"""

    def __init__(self):
        self.templates = [cv2.imread(str(ASSETS / f'slime_{i}.png')) for i in range(3)]
        self.last = None

    @staticmethod
    def _body(image, x, y, w, h):
        c = image[y:y + h, x:x + w].astype(np.int16)
        return float(((c[:, :, 0] > 200) & (c[:, :, 0] - c[:, :, 2] > 15) & (c[:, :, 2] > 115)).mean())

    def _match(self, image, offset_x, offset_y):
        best = None
        for t in self.templates:
            if image.shape[0] < t.shape[0] or image.shape[1] < t.shape[1]:
                continue
            _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(image, t, cv2.TM_CCOEFF_NORMED))
            if self._body(image, loc[0], loc[1], t.shape[1], t.shape[0]) < 0.6:
                score -= 0.3
            if best is None or score > best[0]:
                best = (float(score), loc[0] + 14 + offset_x, loc[1] + t.shape[0] + 4 + offset_y)
        return best

    def _edge(self, frame):
        """被屏幕边缘切掉一半的角色（停在边缘时另一半不会出现在对面）"""
        x, y = self.last
        if 60 <= x <= 300:
            return None
        y0, y1 = max(0, int(y) - 110), min(frame.shape[0], int(y) + 70)
        best = None
        for t in self.templates:
            for half, x0, x1, offset in ((t[:, :12], 324, 360, 14), (t[:, -12:], 0, 36, -2)):
                image = frame[y0:y1, x0:x1]
                if image.shape[0] < half.shape[0]:
                    continue
                _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(image, half, cv2.TM_CCOEFF_NORMED))
                if self._body(image, loc[0], loc[1], 12, half.shape[0]) < 0.6:
                    score -= 0.3
                cx = loc[0] + x0 + offset
                if (cx > 335 or cx < 25) and (best is None or score > best[0]):
                    best = (float(score), min(360, max(0, cx)), loc[1] + half.shape[0] + 4 + y0)
        return best

    def __call__(self, frame):
        padded = cv2.copyMakeBorder(frame, 0, 0, 12, 12, cv2.BORDER_REPLICATE)
        local = None
        if self.last:
            x, y = self.last
            x0, x1 = max(0, int(x) + 12 - 60), min(padded.shape[1], int(x) + 12 + 60)
            y0, y1 = max(0, int(y) - 100), min(padded.shape[0], int(y) + 60)
            local = self._match(padded[y0:y1, x0:x1], x0 - 12, y0)
            if local and local[0] >= 0.74:
                self.last = local[1:]
                return self.last
        full = self._match(padded, -12, 0)
        best = max((b for b in (local, full) if b), key=lambda b: b[0])
        if self.last and best[0] < 0.76:
            edge = self._edge(frame)
            if edge and edge[0] >= 0.72 and edge[0] > best[0] - 0.02:
                self.last = edge[1:]
                return self.last
            # 分数不高又离上一帧很远，多半是背景
            dx = abs((best[1] - self.last[0] + 180) % 360 - 180)
            if dx > 110 or abs(best[2] - self.last[1]) > 150:
                return None
        if best[0] >= 0.64:
            self.last = best[1:]
            return self.last
        return None


def monsters(frame, found_platforms, slime=None):
    """[(中心x, 中心y, 宽, 高)]"""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hue, sat, val = (hsv[:, :, i].astype(int) for i in range(3))
    mask = ((hue >= 15) & (hue <= 55) & (sat >= 40) & (val >= 90)).astype(np.uint8)
    for _, x, y, w in found_platforms:
        mask[max(0, y - 4):y + 18, max(0, int(x - w / 2) - 4):int(x + w / 2) + 5] = 0
    if slime:
        x, y = int(slime[0]), int(slime[1])
        mask[max(0, y - 42):y + 6, max(0, x - 26):x + 27] = 0
    # 分数牌和两个方向按钮
    mask[:90, :150] = 0
    mask[520:600, 30:140] = 0
    mask[520:600, 225:330] = 0
    grown = cv2.dilate(mask, np.ones((7, 7), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(grown)
    result = []
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        count = int(mask[y:y + h, x:x + w][labels[y:y + h, x:x + w] == i].sum())
        at_edge = x <= 3 or x + w >= 357 or y <= 3
        if not ((22 <= w <= 110 and 20 <= h <= 90 and count >= 110)
                or (at_edge and w >= 12 and h >= 14 and count >= 45)):
            continue
        roi = frame[y:y + h, x:x + w]
        edges = float((cv2.Canny(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), 80, 180) > 0).mean())
        dark = (roi.max(axis=2) < 75).astype(np.uint8)
        for _, px, py, pw in found_platforms:
            dark[max(0, py - 4 - y):max(0, py + 18 - y),
                 max(0, int(px - pw / 2) - 4 - x):max(0, int(px + pw / 2) + 5 - x)] = 0
        if edges >= 0.17 and float(dark.mean()) >= 0.015:
            result.append((x + w / 2, y + h / 2, w, h))
    return result
