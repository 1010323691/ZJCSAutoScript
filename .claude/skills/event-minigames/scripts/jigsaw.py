"""
拼图类小游戏（联动活动「照片修复」）：拖动交换碎片拼回原图。

原理：点放大镜截一张原图，切成同样的格子，当前每块碎片和原图各格做归一化相关匹配（拼对的块会变暗合并，
归一化匹配不受影响），每次把一块拖到它该去的位置。

用法：
    .venv/bin/python .claude/skills/event-minigames/scripts/jigsaw.py one        已经在拼图页：拼当前难度
    .venv/bin/python .claude/skills/event-minigames/scripts/jigsaw.py all [N]    在照片列表页：按红点依次拼，最多 N 张

不碰右上角的「跳过」按钮（消耗道具）。
"""
import sys
import time

import cv2
import numpy as np

from common import Device, find_image, find_text, log, ocr

# 拼图区域、按钮位置（720x1280，2026-12-10 实测）
X0, X1, Y0, Y1 = 94, 627, 157, 911
PREVIEW = (408, 112)       # 放大镜：显示 / 收起原图
DISMISS = (360, 975)       # 关「获得奖励」弹窗
BACK = (70, 1218)
GRIDS = ((6, 4), (4, 3), (3, 2))     # (行, 列)：困难、普通、简单


def grid_lines(image, axis):
    black = image[Y0:Y1, X0:X1].max(axis=2) < 40
    fraction = black.mean(axis=axis)
    index = [i for i in range(12, len(fraction) - 12) if fraction[i] > 0.9]
    groups = []
    for i in index:
        if not groups or i - groups[-1][-1] > 3:
            groups.append([i])
        else:
            groups[-1].append(i)
    return [int(np.mean(g)) for g in groups]


def grid_size(image):
    """按固定的几种规格匹配分割线。不能直接数线：有的原图自带黑边，会多数一行"""
    rows, cols = grid_lines(image, 1), grid_lines(image, 0)

    def has(found, n, size):
        return all(any(abs(k * size / n - f) <= 5 for f in found) for k in range(1, n))

    for r, c in GRIDS:
        if has(rows, r, Y1 - Y0) and has(cols, c, X1 - X0):
            return r, c
    return None


def cells(image, rows, cols):
    grid = image[Y0:Y1, X0:X1]
    h, w = grid.shape[:2]
    result = []
    for r in range(rows):
        for c in range(cols):
            y0, y1 = int(r * h / rows), int((r + 1) * h / rows)
            x0, x1 = int(c * w / cols), int((c + 1) * w / cols)
            m = max(4, (y1 - y0) // 20)
            result.append(cv2.resize(grid[y0 + m:y1 - m, x0 + m:x1 - m], (96, 96)))
    return result


def center(i, rows, cols):
    return (int(X0 + (i % cols + 0.5) * (X1 - X0) / cols),
            int(Y0 + (i // cols + 0.5) * (Y1 - Y0) / rows))


def match(current, reference):
    """返回 (to, scores)：当前第 i 格的碎片应该在第 to[i] 格"""
    n = len(reference)
    score = np.array([[cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0][0] for b in reference] for a in current])
    to, used = [None] * n, set()
    for _, i, j in sorted(((score[i, j], i, j) for i in range(n) for j in range(n)), reverse=True):
        if to[i] is None and j not in used:
            to[i] = j
            used.add(j)
    return to, [round(float(score[i, to[i]]), 2) for i in range(n)]


def solve(device):
    device.tap(*PREVIEW, wait=2)
    original = device.shot()
    device.save('jigsaw_ref', original)
    device.tap(*PREVIEW, wait=2)
    size = grid_size(original)
    if size is None:
        log('没认出拼图格子，确认当前是拼图页')
        return False
    rows, cols = size
    log(f'{rows} 行 {cols} 列')
    reference = cells(original, rows, cols)
    for _ in range(rows * cols + 6):
        to, scores = match(cells(device.shot(), rows, cols), reference)
        wrong = [i for i in range(rows * cols) if to[i] != i]
        if not wrong:
            log('拼好了')
            return True
        if min(scores) < 0.5:
            # 拼完弹出结算后画面对不上原图，属于正常结束
            time.sleep(1)
            if find_text(ocr(device.shot()), '获得奖励'):
                log('拼好了，弹出奖励')
                return True
            log('匹配不上，停下', scores)
            return False
        i = wrong[0]
        device.swipe(*center(i, rows, cols), *center(to[i], rows, cols), 500, wait=1.6)
    log('超过步数还没拼好')
    return False


def solve_all(device, limit):
    for _ in range(limit):
        score, x, y = find_image(device.shot(), 'badge_card')
        if score < 0.7 or y > 1120:
            log('列表上没有红点了（也可能要往下滑），看截图确认', device.save())
            return
        log('打开红点关卡', x - 58, y + 102)
        device.tap(x - 58, y + 102, wait=3)
        for _difficulty in range(3):
            if not solve(device):
                log('看截图确认', device.save())
                return
            time.sleep(2)
            device.tap(*DISMISS, wait=2.5)
        device.tap(*BACK, wait=3)
    device.save()


if __name__ == '__main__':
    if len(sys.argv) < 2 or sys.argv[1] not in ('one', 'all'):
        sys.exit(__doc__)
    dev = Device()
    if sys.argv[1] == 'one':
        solve(dev)
        dev.save()
    else:
        solve_all(dev, int(sys.argv[2]) if len(sys.argv) > 2 else 20)
