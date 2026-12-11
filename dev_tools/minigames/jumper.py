"""
跳跃闯关类小游戏（联动活动「史莱姆大冒险」，类似 Doodle Jump）：角色自动弹跳，只控制左右，
踩砖块往上爬到目标分数过关；掉出屏幕底部、或头撞到怪物就失败（从上面踩怪物没事）。屏幕左右连通。

控制方法：按当前速度算这一跳能到多高，对每块够得着的砖模拟整条轨迹，排除会撞怪的，选最高的一块；
按键约 0.1 秒后才生效，所以用「已经发出、画面上还没体现的指令」预测当前位置，避免过冲后来回修正。

用法：
    .venv/bin/python -m dev_tools.minigames.jumper --start X,Y [--runs N]

--start 是开局要点的位置：关卡图上的关卡图标；结算页的「下一关」/「重新挑战」是默认值 505,1130。
--start none 表示已经在游戏画面里（比如手动进了关），不再点开局。
--runs 最多打几局：成功自动点下一关，失败自动重新挑战，下一关未解锁或认不出结算页就停。
每局结束后 log/minigames/jumper_last.png 是最后几十帧的拼图（红框砖块、红圈怪物、黄点角色、紫圈目标），
用来分析为什么输。
"""
import argparse
import collections
import time

import cv2
import numpy as np

from dev_tools.minigames import jumper_vision as vision
from dev_tools.minigames.common import OUT, Device, log, ocr
from dev_tools.minigames.realtime import Stream, Touch

# 720x1280 的按钮位置
LEFT, RIGHT = (165, 1108), (553, 1108)
RESULT_BUTTON = (505, 1130)      # 结算页右边按钮：下一关 / 重新挑战
# 360x640 画面上的物理量（2026-12-10 用录像拟合）
GRAVITY = 920.0                  # px/s²，起跳速度约 580，跳高约 180
SPEED = 300.0                    # 按住方向键的水平速度 px/s，加速时间可以忽略
DELAY = 0.10                     # 发出指令到画面上看到效果


def in_game(frame):
    """右上角暂停按钮在，才是游戏中；结算页和「游戏结束」横幅上绝不能按方向键（下面就是退出按钮）"""
    return np.abs(frame[32, 336].astype(int) - (239, 186, 54)).max() < 45


def wrap(d):
    """左右连通时的最短水平距离"""
    return (d + 180) % 360 - 180


class Game:
    def __init__(self, touch):
        self.touch = touch
        self.cmd = 0
        self.changes = collections.deque([(0.0, 0)], maxlen=40)    # (时间, 指令)
        self.finder = vision.SlimeFinder()
        self.platforms, self.monsters, self.previous = [], [], []
        self.scroll = 0.0
        self.history = collections.deque(maxlen=6)
        self.target = None

    def press(self, c):
        if c == self.cmd:
            return
        self.changes.append((time.time(), c))
        if self.cmd:
            self.touch.up()
        if c:
            self.touch.down(*(RIGHT if c > 0 else LEFT))
        self.cmd = c

    def in_flight(self):
        """最近 DELAY 秒发出的指令还会让角色移动多少"""
        now = time.time()
        since, total, end = now - DELAY, 0.0, now
        for at, c in reversed(self.changes):
            begin = max(since, at)
            if end > begin:
                total += c * (end - begin)
            end = at
            if at <= since:
                break
        return SPEED * total

    def danger(self, x, bottom, vup, goal, horizon, extra=0):
        """模拟朝 goal 移动的这一跳，返回第一次会撞死的时刻，没有返回 None"""
        t, dt = 0.0, 0.02
        while self.monsters and t < horizon:
            t += dt
            x = (x + max(-SPEED * dt, min(SPEED * dt, wrap(goal - x)))) % 360
            y = bottom - (vup * t - GRAVITY * t * t / 2)
            v = vup - GRAVITY * t
            for m in self.monsters:
                if (abs(wrap(x - m['x'] - m['vx'] * t)) < m['w'] / 2 + 16 + extra
                        and y - 32 < m['y'] + m['h'] / 2 + 4 and y > m['y'] - m['h'] / 2 - 2):
                    if v < -60 and y < m['y'] + 2:
                        return None          # 从上面踩中
                    return t
        return None

    def update_world(self, frame, t, slime):
        found = vision.platforms(frame)
        # 镜头上移多少，从砖块的整体下移量得出
        shifts = []
        for k, x, y, w in found:
            for k2, x2, y2, w2 in self.previous:
                if k == k2 and w > 60 and w2 > 60 and abs(x - x2) <= 5 and -2 <= y - y2 < 45:
                    shifts.append(y - y2)
                    break
        dy = float(np.median(shifts)) if shifts else 0.0
        if abs(dy) < 0.6:
            dy = 0.0
        self.scroll += dy
        self.previous = found
        for item in self.platforms + self.monsters:
            item['y'] += dy
        # 砖块记几帧：被角色挡住时不能当它消失了
        for kind, x, y, w in found:
            if w < 45:
                continue
            old = next((p for p in self.platforms if abs(p['y'] - y) <= 7 and abs(p['x'] - x) <= 30), None)
            if old is None:
                self.platforms.append(dict(x=x, y=float(y), w=w, kind=kind, seen=t, vx=0.0))
                continue
            if w >= 70:
                gap = t - old['seen']
                if 0 < gap < 0.2:
                    old['vx'] = 0.8 * old['vx'] + 0.2 * (x - old['x']) / gap
                old.update(x=x, y=float(y), kind=kind)
            old['seen'] = t
        self.platforms = [p for p in self.platforms
                          if t - p['seen'] < (0.45 if p['y'] < 505 else 1.2) and p['y'] < 660]
        for x, y, w, h in vision.monsters(frame, found, slime):
            w, h = max(w, 40), max(h, 32)
            old = next((m for m in self.monsters if abs(m['x'] - x) < 45 and abs(m['y'] - y) < 35), None)
            if old is None:
                self.monsters.append(dict(x=x, y=y, w=w, h=h, vx=0.0, seen=t))
                continue
            gap = t - old['seen']
            if 0 < gap < 0.2:
                old['vx'] = 0.85 * old['vx'] + 0.15 * max(-200, min(200, (x - old['x']) / gap))
            old.update(x=x, y=y, w=w, h=h, seen=t)
        self.monsters = [m for m in self.monsters if t - m['seen'] < 0.35 and m['y'] < 660]

    def step(self, frame, t):
        """处理一帧，返回调试用的 (角色, 目标)"""
        slime = self.finder(frame)
        self.update_world(frame, t, slime)
        if slime is None:
            self.press(0)
            return None, None
        x, bottom = slime
        self.history.append((t, x, self.scroll - bottom))
        if len(self.history) < 4:
            return slime, None
        a, b = self.history[-4], self.history[-1]
        span = b[0] - a[0]
        if span <= 0 or span > 0.3:
            return slime, None
        vup = max(-900, min(900, (b[2] - a[2]) / span - GRAVITY * span / 2))
        xe = (x + self.in_flight()) % 360

        best = None      # (分数, 目标x, 砖, 撞怪时刻)
        for p in self.platforms:
            if p['y'] > 625:
                continue
            height = bottom - p['y']
            if vup > 0:
                rise = vup * vup / (2 * GRAVITY)
                if height > rise - 10:
                    continue
                landing = vup / GRAVITY + np.sqrt(2 * (rise - height) / GRAVITY)
            else:
                if height > 3:
                    continue
                v = -vup
                landing = (-v + np.sqrt(v * v - 2 * GRAVITY * height)) / GRAVITY if height < 0 else 0.0
            px = p['x'] + (p['vx'] * landing if abs(p['vx']) > 25 else 0)
            px = min(323, max(37, px))
            distance = abs(wrap(px - xe))
            need = distance - 28
            reach = SPEED * max(0, landing - DELAY - 0.02)
            score = -p['y'] - (60 if p['kind'] == 'brown' else 0) - 0.08 * distance
            if self.target and abs(self.target[0] - p['x']) < 20 and abs(self.target[1] - p['y']) < 25:
                score += 15
            if need > reach * 0.85:
                score = -5000 - (need - reach)
            hit = self.danger(xe, bottom, vup, px, min(landing, 1.1))
            if hit is not None:
                score -= 20000 - hit * 1000
            elif self.danger(xe, bottom, vup, px, min(landing, 1.1), extra=10) is not None:
                score -= 80
            if best is None or score > best[0]:
                best = (score, px, p, hit)

        goal = None
        if best and (best[3] is None or not self.monsters):
            goal = best[1]
            self.target = (best[2]['x'], best[2]['y'])
        elif self.monsters:
            # 没有安全的砖：先躲开怪，尽量靠近想去的位置
            wanted = best[1] if best else xe
            options = []
            for gx in range(20, 341, 20):
                hit = self.danger(xe, bottom, vup, gx, 0.8)
                options.append((-(1000 - hit * 1000 if hit is not None else 0) - abs(wrap(gx - wanted)) * 0.5, gx))
            goal = max(options)[1]

        if goal is None:
            self.press(0)
        else:
            error = wrap(goal - xe)
            if self.cmd == 0:
                self.press(1 if error > 12 else -1 if error < -12 else 0)
            elif error * self.cmd <= 3:
                self.press(-self.cmd if error * self.cmd < -16 else 0)
        return slime, None if goal is None else (goal, self.target[1] if self.target else bottom)


def save_sheet(ring):
    """最后几十帧拼成一张图"""
    tiles = []
    for frame, t, slime, goal, found_monsters in list(ring)[::-1][:80:10][::-1]:
        image = frame.copy()
        for _, x, y, w in vision.platforms(frame):
            cv2.rectangle(image, (int(x - w / 2), int(y)), (int(x + w / 2), int(y) + 10), (0, 0, 255), 1)
        for mx, my in found_monsters:
            cv2.circle(image, (mx, my), 22, (0, 0, 255), 2)
        if slime:
            cv2.circle(image, (int(slime[0]), int(slime[1])), 4, (0, 255, 255), -1)
        if goal:
            cv2.circle(image, (int(goal[0]), int(goal[1])), 6, (255, 0, 255), 2)
        cv2.putText(image, f'{t:.2f}', (5, 630), 0, 0.6, (0, 255, 255), 2)
        tiles.append(image)
    if tiles:
        cv2.imwrite(str(OUT / 'jumper_last.png'), np.hstack(tiles))


def play(device, start, max_seconds=200):
    """打一局，返回结束后画面上的文字"""
    stream, touch = Stream(device), Touch(device)
    game = Game(touch)
    ring = collections.deque(maxlen=80)
    try:
        time.sleep(0.3)
        if start:
            touch.tap(*start)
        begin = time.time()
        count, started, outside_since = 0, False, None
        while time.time() - begin < max_seconds:
            frame, new_count, t = stream.next(count, 0.1)
            fresh = new_count > count
            count = new_count
            if not (fresh and in_game(frame)):
                if started:
                    outside_since = outside_since or time.time()
                    if time.time() - outside_since > 0.25:
                        game.press(0)
                    if time.time() - outside_since > 1.5:
                        break
                elif time.time() - begin > 15:
                    log('15 秒没进游戏画面')
                    break
                continue
            started, outside_since = True, None
            slime, goal = game.step(frame, t)
            ring.append((frame, t - begin, slime, goal, [(int(m['x']), int(m['y'])) for m in game.monsters]))
        game.press(0)
    finally:
        stream.close()
        touch.close()
    save_sheet(ring)
    time.sleep(2)
    screen = device.shot()
    device.save('s', screen)
    log(f'这局 {time.time() - begin:.0f} 秒，{count} 帧')
    return [text for text, _, _ in ocr(screen)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--start', default='%d,%d' % RESULT_BUTTON)
    parser.add_argument('--runs', type=int, default=1)
    args = parser.parse_args()
    device = Device()
    start = None if args.start == 'none' else tuple(int(v) for v in args.start.split(','))
    for run in range(1, args.runs + 1):
        texts = play(device, start)
        joined = ''.join(texts)
        log(f'第 {run} 局:', texts[:8])
        if '挑战成功' in joined and '未解锁' in joined:
            log('过关，下一关还没解锁')
            break
        if '挑战成功' in joined and '下一关' not in joined:
            log('过关，这是最后一关')
            break
        if '挑战成功' not in joined and '挑战失败' not in joined:
            log('认不出结算页，看截图 log/minigames/s.png')
            break
        start = RESULT_BUTTON


if __name__ == '__main__':
    main()
