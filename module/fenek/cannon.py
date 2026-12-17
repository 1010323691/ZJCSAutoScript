"""炮台谜题。每格 103 像素，点炮台逆时针转向，点发射器沿射线烧开第一处藤蔓。"""

import time

import cv2
import numpy as np

from module.fenek.assets import (
    CANNON_DOWN,
    CANNON_GOAL,
    CANNON_LEFT,
    CANNON_RIGHT,
    CANNON_ROCK,
    CANNON_THORN,
    CANNON_UP,
    CANNON_VINE,
    FIRE_DOWN,
    FIRE_LEFT,
    FIRE_RIGHT,
    FIRE_UP,
    YINFU_CHEST,
)
from module.logger import logger

DIRS = ((0, -1), (-1, 0), (0, 1), (1, 0))
GUNS = (CANNON_UP, CANNON_LEFT, CANNON_DOWN, CANNON_RIGHT)
FIRE = (FIRE_UP, FIRE_LEFT, FIRE_DOWN, FIRE_RIGHT)
OBJECTS = GUNS + FIRE + (CANNON_THORN, CANNON_VINE, CANNON_GOAL, CANNON_ROCK, YINFU_CHEST)
PITCH = 103


def read(image):
    """取每个格子得分最高的模板，返回屏幕坐标、物件。"""
    hits = []
    for obj in OBJECTS:
        template = obj.template
        h, w = template.shape[:2]
        score = cv2.matchTemplate(image[90:995], template, cv2.TM_CCOEFF_NORMED)
        for _ in range(32):
            _, v, _, (x, y) = cv2.minMaxLoc(score)
            if v < (0.64 if obj == CANNON_VINE else 0.72):
                break
            score[max(0, y - 45) : y + 45, max(0, x - 45) : x + 45] = -1
            hits.append((v, x + w // 2, y + 90 + h // 2, obj))
    out = {}
    for v, x, y, obj in sorted(hits, key=lambda a: -a[0]):
        if all(abs(x - a) > 45 or abs(y - b) > 45 for a, b in out):
            out[x, y] = obj
    return out


def routes(board):
    """从发射器按直线找第一个物件，经过炮台时枚举转向，绕开石墙和回路。"""

    if not board:
        return
    # 从棋盘外沿向内找角色能站的空地。即使发射器旁边有空格，也可能整片都被封住。
    xs, ys = zip(*board)
    left, right = min(xs) - 1, max(xs) + 1
    top, bottom = min(ys) - 1, max(ys) + 1
    pending = [(left, bottom)]
    reached = set(pending)
    while pending:
        x, y = pending.pop()
        for dx, dy in DIRS:
            q = (x + dx, y + dy)
            if q not in reached and q not in board and left <= q[0] <= right and top <= q[1] <= bottom:
                reached.add(q)
                pending.append(q)

    def accessible(cell):
        return any((cell[0] + dx, cell[1] + dy) in reached for dx, dy in DIRS)

    def ray(p, direction, path, turns):
        dx, dy = DIRS[direction]
        for i in range(1, 20):
            q = (p[0] + i * dx, p[1] + i * dy)
            obj = board.get(q)
            if obj is None:
                continue
            if obj in (CANNON_THORN, CANNON_VINE, CANNON_GOAL):
                yield (obj != CANNON_GOAL, turns, len(path), path, q)
            elif obj in GUNS and q not in path:
                for d in range(4):
                    if (d - direction) % 4 != 2 and (GUNS[d] == obj or accessible(q)):
                        yield from ray(q, d, {**path, q: d}, turns + (d - GUNS.index(obj)) % 4)
            break

    for start, obj in board.items():
        if obj in FIRE and accessible(start):
            yield from ray(start, FIRE.index(obj), {start: None}, 0)


class CannonSolver:
    def __init__(self, main):
        self.main = main
        self.device = main.device
        self.board = {}
        self.origin = None
        self.blocked = set()

    @staticmethod
    def matches(image):
        # 开局可能只能看见被缠住的宝箱和几块石墙。不能只靠石墙或雪地判断。
        return any(
            obj.match_region(image, (0, 0, 720, 950), similarity=0.85) > 0.85
            for obj in (CANNON_GOAL, CANNON_VINE, *GUNS)
        )

    def xy(self, cell):
        return tuple(a + b * PITCH for a, b in zip(self.origin, cell))

    def scan(self, shift=(0, 0)):
        self.device.screenshot()
        hits = read(self.device.image)
        if not hits:
            return {}
        # 同一镜头内各物件共享格子相位。拖动的实际距离有少量惯性，取多数格子共同的偏移。
        if self.origin is None:
            self.origin = next(iter(hits))
        expected = np.array(self.origin) + np.array(shift) * 1.03
        delta = (np.array(list(hits)) - expected + 51) % PITCH - 51
        self.origin = tuple(map(int, np.rint(expected + np.median(delta, axis=0))))
        visible = {}
        for pos, obj in hits.items():
            cell = tuple(round((a - b) / PITCH) for a, b in zip(pos, self.origin))
            if max(abs(a - b) for a, b in zip(pos, self.xy(cell))) > 14:
                continue
            visible[cell] = obj
        self.board.update(visible)
        return visible

    def pan(self, dx, dy):
        x, y = 360 - dx // 2, 550 - dy // 2
        self.device.swipe((x, y), (x + dx, y + dy), duration=1300, name='CANNON_PAN')
        time.sleep(0.6)
        return self.scan((dx, dy))

    def focus(self, cell):
        visible = None
        for _ in range(4):
            x, y = self.xy(cell)
            if 54 <= x <= 666 and 155 <= y <= 928:
                return self.scan() if visible is None else visible
            dx = int(np.clip(360 - x, -440, 440)) if not 54 <= x <= 666 else 0
            dy = int(np.clip(535 - y, -600, 600)) if not 155 <= y <= 928 else 0
            visible = self.pan(dx, dy)
            if not visible:
                break
        return {}

    def tap(self, cell, name):
        from module.fenek.fenek import tap_point

        tap_point(self.device, self.xy(cell), name)

    def aim(self, cell, target):
        # 角色的翅膀会挡住相邻炮台，之前确认方向正确且未操作过的无需再点。
        if self.board.get(cell) == GUNS[target]:
            return True
        visible = self.focus(cell)
        for i in range(7):
            obj = visible.get(cell)
            if obj not in GUNS:
                # 火焰翅膀盖住炮台一侧时，仅在已定位的格子里比对四个方向。
                x, y = self.xy(cell)
                if not (53 <= x <= 667 and 155 <= y <= 928):
                    return False
                crop = self.device.image[y - 52 : y + 52, x - 53 : x + 53]
                scores = [
                    cv2.minMaxLoc(cv2.matchTemplate(crop, g.template, cv2.TM_CCOEFF_NORMED))[1] for g in GUNS
                ]
                if max(scores) < 0.58 or max(scores) - sorted(scores)[-2] < 0.05:
                    return False
                obj = GUNS[int(np.argmax(scores))]
                self.board[cell] = obj
            if GUNS.index(obj) == target:
                return True
            if i == 6:
                break
            self.tap(cell, 'CANNON_TURN')
            # 旋转中亮点会先变暗，过早读到旧朝向会多转一次。
            time.sleep(4.2 if i == 0 else 2.6)
            visible = self.scan()
        return False

    def run(self, initial=True):
        from module.fenek.fenek import open_chest

        if initial:
            if not self.pan(0, 404):
                return False
        elif not self.scan():
            return False
        # 扫两侧，避免画面正好在一列外截断。之后只复查转动的炮台和火球落点。
        if not self.pan(340, 0) or not self.pan(-415, 0) or not self.pan(-300, 0):
            return False
        if not self.pan(375, 0):
            return False
        logger.info(f'炮台布局 {self.board}')
        for _ in range(24):
            for cell, obj in list(self.board.items()):
                if obj == YINFU_CHEST:
                    self.focus(cell)
                    return open_chest(self.main, (0, 100, 720, 995))
            options = sorted(routes(self.board), key=lambda r: r[:3])
            for _, _, _, path, end in options:
                start = next(iter(path))
                if (start, end) not in self.blocked:
                    break
            else:
                logger.warning(f'没有可用的炮台路线 {self.board}')
                return False
            logger.info(f'炮台路线 {path} → {end}')
            for cell, target in list(path.items())[1:]:
                if not self.aim(cell, target):
                    logger.warning(f'未能确认炮台方向 {cell}')
                    return False
            if self.focus(start).get(start) not in FIRE:
                return False
            self.tap(start, 'CANNON_FIRE')
            time.sleep(4 + len(path) * 0.7)
            thorn = self.board[end] == CANNON_THORN
            visible = self.focus(end)
            for _ in range(3):
                if visible.get(end) not in (None, CANNON_THORN, CANNON_VINE, CANNON_GOAL):
                    break
                time.sleep(1)
                visible = self.scan()
            if thorn and end not in visible:
                self.board.pop(end, None)
                self.blocked.clear()
                continue
            if visible.get(end) in (None, CANNON_THORN, CANNON_VINE, CANNON_GOAL):
                logger.warning(f'藤蔓未解开 {end}')
                self.blocked.add((start, end))
            else:
                logger.info(f'解锁 {end} {visible[end]}')
                self.blocked.clear()
        return False
