"""
自动推大地图：清怪、拿物资、激活传送门和女神像，把一个区域的探索度推到 100%。
不接入调度和配置界面。

    .venv/bin/python -m dev_tools.map_push                 # 推当前主线任务要求的区域（写一二三四的大图）
    .venv/bin/python -m dev_tools.map_push 荒置车坪        # 推指定区域（要和当前所在国度相同、在大地图上看得到）
    .venv/bin/python -m dev_tools.map_push --list          # 只列出大地图上没推完的区域，不操作角色
    .venv/bin/python -m dev_tools.map_push --all           # 能推的区域一个个推，直到只剩红字、要解锁道具或解谜的

除 --all 外要先把游戏停在大地图里（角色站在地图上的画面），--all 从家园或大地图开始都行。日常脚本不能同时在跑。机制和截图见知识库 05 篇「推图」。
- 推荐战力是红字的区域不推（白、绿、橙字都推）；「回路重构」的一笔连线谜题会自动解。
- 只走路、打怪、捡东西、激活传送门和女神像，打区域里的剧情副本（不消耗次数），打怪点跳过直接结算，推图中弹出的「命运大转盘」点一次（用户 12-26 点名的例外），不点「探索」「探索10次」（耗命运果实）、不组队、不吃料理。
- 认不出画面、打不过、试遍了都没进展就停下，截图存到 dev_tools/screens/push_stop_*.png。
"""
import argparse
import os
import re
import subprocess
import sys
import time

import cv2
import numpy as np

from module.base.utils import save_image
from module.config.config import ZjcsConfig
from module.device.device import Device
from module.exception import (GameNotRunningError, GamePageUnknownError, GameStuckError, GameTooManyClickError,
                              RequestHumanTakeover, ScriptError)
from module.handler.assets import INJURED, PUZZLE_HELP, QUEST_INFO, SIGNIN_CHECK
from module.handler.login import LoginHandler
from module.logger import ROOT, logger
from module.ocr.ocr import ocr_lines, ocr_single_line
from module.reward.assets import EVENT_CHECK
from module.runtime import read_runtime
from module.ui.page import page_home

CENTER = (360, 640)
GAME_ERRORS = (GameNotRunningError, GamePageUnknownError, GameStuckError, GameTooManyClickError, RequestHumanTakeover,
               ScriptError, subprocess.TimeoutExpired)  # 后两个是模拟器卡住、关掉时截图和点击抛的
# 不推的区域（按名字开头认，「禁」会认成「票」）：超频要塞是解谜关卡用户自己打；两处要能量电池道具；巡防禁区门口是要供奉道具的石像解谜
SKIP_AREAS = ('超频要塞', '外环货', '轮爪', '巡防')
# 一次最多推多久，超过就不再开新区域
ALL_TIMEOUT = 90 * 60
BACK = (74, 1218)
MINIMAP = (616, 176)
# 大地图放到最大后，白框（当前画面，7.2 格宽）宽 215 像素，一格约 30 像素
BIG_TILE = 30
# 右上角小地图：自己永远在中间，一格 8 像素，边上有渐隐的网点，只看 10 格以内
MINI_CENTER, MINI_TILE, MINI_RANGE = (616, 177), 8, 10
# 地图画面上一格 100 像素；名字在自己那格下面 50 像素
TILE, NAME_BELOW = 100, 50
# 任务条右边的按钮：条的宽度随任务名变，按钮跟着左右移
TRACK_AREA = (205, 985, 330, 1045)
GIFT_AREA = (205, 940, 330, 1020)
ASSETS = {name[:-4]: cv2.cvtColor(cv2.imread(os.path.join(ROOT, 'dev_tools', 'map_push_assets', name)), cv2.COLOR_BGR2RGB)
          for name in os.listdir(os.path.join(ROOT, 'dev_tools', 'map_push_assets')) if name.endswith('.png')}


class PushStop(Exception):
    pass


def parse_power(text):
    """'6.32亿' / '9800万' → 数值，认不出返回 None"""
    match = re.search(r'(\d+(?:\.\d+)?)\s*(亿|万)', text)
    return float(match.group(1)) * {'亿': 1e8, '万': 1e4}[match.group(2)] if match else None


class MapPush:
    def __init__(self, config):
        self.config = config
        self.device = Device(config)
        self.image = None
        # 这一步里有没有出现剧情对话
        self.story = False
        # 进过几次副本
        self.dungeons = 0
        self.puzzles = 0
        # 回到地图之前关了几次道具说明框
        self.closed = 0
        # 回到地图之前转盘点过了没有
        self.spun = False
        # 刚解锁了女神像：人所在的区域推完了
        self.unlocked = False
        # 认过的区域：{推荐战力: 名字}
        self.known = {}
        # 自己名字的模板；世界坐标 (0, 0) 那格在画面上的位置（镜头不动时不变）
        self.player = None
        self.camera = None
        self.seen = None

    # ---------- 基本操作 ----------
    def shot(self):
        self.device.stuck_record_clear()
        for _ in range(40):
            self.image = self.device.screenshot()
            if not self.appear('RECONNECT', (240, 600, 480, 680), 0.9):
                return self.image
            # 断线了游戏会自己重连，这时点什么都没用（12-26 遇到，几秒就连上）
            logger.info('游戏断线，等它重连')
            time.sleep(1.5)
        self.stop('游戏一直连不上')

    def tap(self, x, y, wait=1.0):
        self.device.clear_invite((x, y, x, y))
        self.device.adb_shell(f'input tap {int(x)} {int(y)}')
        time.sleep(wait)

    def swipe(self, x1, y1, x2, y2, duration=500, wait=1.2):
        self.device.adb_shell(f'input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {duration}')
        time.sleep(wait)

    def hold(self, x, y, wait=1.2):
        """大地图上按得太短不认，要按住约 180 毫秒"""
        self.device.clear_invite((x, y, x, y))
        self.swipe(x, y, x + 1, y + 1, duration=180, wait=wait)

    def find(self, name, area=(0, 0, 720, 1280)):
        """返回 (相似度, 中心 x, 中心 y)"""
        x1, y1, x2, y2 = area
        template = ASSETS[name]
        result = cv2.matchTemplate(self.image[y1:y2, x1:x2], template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(result)
        return score, x1 + x + template.shape[1] // 2, y1 + y + template.shape[0] // 2

    def appear(self, name, area=(0, 0, 720, 1280), similarity=0.85):
        return self.find(name, area)[0] >= similarity

    def stop(self, reason):
        name = time.strftime('push_stop_%m%d_%H%M%S.png')
        # 不用 shot()：断线时它自己会调到这里
        self.device.stuck_record_clear()
        save_image(self.device.screenshot(), os.path.join(ROOT, 'dev_tools', 'screens', name))
        raise PushStop(f'{reason}（截图 {name}）')

    # ---------- 画面 ----------
    def on_map(self):
        # 背包按钮；黄点、头像标记会盖住它（12-26），再看左边的表情按钮
        return self.appear('MAP', (620, 985, 705, 1055), 0.8) or self.appear('MAP2', (535, 990, 600, 1052), 0.9)

    def on_big_map(self):
        # 右上图例的放大镜；超频要塞的黄光照上去会认不出（12-27，0.79），再看缩放条的「−」
        return self.appear('BIGMAP', (545, 220, 712, 262), 0.8) or self.appear('BIGMAP2', (660, 1090, 710, 1140), 0.9)

    def position(self):
        """小地图下面的「区域名(x,y)」"""
        return re.sub(r'[^\u4e00-\u9fff\d,]', '', ocr_single_line(self.image, (530, 262, 705, 286)))

    def settle(self, timeout=600):
        """
        点了一下之后等到角色停住、回到地图画面；中间的战斗、剧情、激活弹窗都处理掉。
        """
        deadline, last, unknown = time.time() + timeout, None, 0
        time.sleep(1.2)
        while time.time() < deadline:
            self.shot()
            if self.on_map():
                self.closed = 0
                self.spun = False
                now = self.position()
                if now == last:
                    return
                last, unknown = now, 0
                time.sleep(0.8)
                continue
            last = None
            if self.handle_popup():
                unknown = 0
                continue
            unknown += 1
            # 过场动画、切换画面都没有可认的东西，等着就行；太久认不出才停
            if unknown > 45:
                self.stop('认不出当前画面')
            if unknown % 8 == 0 and self.handle_blank_close():
                unknown = 0
                continue
            time.sleep(0.8)
        self.stop('等了太久没回到地图')

    def handle_popup(self):
        if INJURED.match(self.image, offset=(20, 20)):
            self.device.click(INJURED)
            time.sleep(5)
            self.stop('打输了，角色重伤（只点返回家园，不吃料理治疗）')
        if PUZZLE_HELP.match(self.image, offset=(20, 40)):
            logger.info('解谜机关要花黄金甲虫，点「离开」')
            self.device.click(PUZZLE_HELP)
            time.sleep(1.5)
            return True
        if QUEST_INFO.match(self.image, offset=(20, 30)):
            logger.info('关掉任务详情')
            self.device.click(QUEST_INFO)
            time.sleep(1.5)
            return True
        if self.on_big_map():
            self.tap(*BACK, wait=1.5)
            return True
        if self.appear('START', (240, 900, 480, 1010)):
            logger.info('开始战斗')
            self.tap(360, 956, wait=3)
            return True
        if self.appear('ROUND', (330, 15, 440, 60), 0.75):
            # 打怪可以点左侧的跳过按钮直接结算（用户 12-26）
            score, sx, sy = self.find('SKIP', (10, 880, 90, 965))
            if score >= 0.85:
                self.tap(sx, sy, wait=1)
            time.sleep(1.5)
            return True
        for name, text in (('ACTIVATE', '激活传送门'), ('UNLOCK', '解锁女神像'), ('OPEN', '开启战力之门')):
            score, x, y = self.find(name, (200, 700, 520, 1100))
            if score >= 0.95:
                # 战力之门（铁幕宝库门口）写着「战力达到 6.02 亿」，够了就能开，不收东西（12-26）；别的「开启」可能要交道具，不点
                if name == 'OPEN' and not any('战力达到' in line[2] for line in ocr_lines(self.image, (40, 500, 680, y))):
                    self.stop('有「开启」按钮，但不是战力之门')
                logger.info(text)
                self.unlocked = self.unlocked or name == 'UNLOCK'
                self.tap(x, y, wait=3)
                return True
        if self.appear('PROFILE', (60, 930, 660, 1150), 0.9):
            # 点到自己脚下会打开角色信息，点外面关掉。里面的「料理」「一键治疗」不能点
            self.tap(360, 1200, wait=1.2)
            return True
        if self.appear('LOCKED', (240, 850, 480, 1150), 0.95):
            logger.info('探索度没满，女神像还不能解锁')
            self.tap(360, 1200, wait=1.2)
            return True
        if self.appear('REWARD', (200, 300, 520, 460), 0.9):
            # 剧情里给东西（诺瓦六首领给「权限机芯」），点空白处关掉
            logger.info('获得奖励')
            self.tap(360, 1230, wait=1.5)
            return True
        # 剧情副本（火种飞船最后 20%）：直接进去打完领奖励，不消耗次数（用户 12-26）。不组队，路线不选、到时间自动走
        if self.appear('DUNGEON', (400, 1030, 680, 1130), 0.95):
            if self.dungeons >= 3:
                self.tap(360, 1230, wait=1.5)
                self.stop('副本打了 3 次还没过')
            self.dungeons += 1
            logger.info('进入副本')
            self.tap(537, 1082, wait=4)
            return True
        if self.appear('CLAIM', (400, 1180, 640, 1255), 0.95):
            logger.info('副本打完，领取奖励')
            self.tap(520, 1217, wait=2.5)
            self.shot()
            if not self.appear('CLAIMED', (400, 1180, 640, 1255), 0.95):
                # 日常副本领奖会弹「是否消耗1次领奖次数」，剧情副本没有；弹了就不能点确定
                self.stop('领取副本奖励后不是「已领取」')
            return True
        if self.appear('CLAIMED', (400, 1180, 640, 1255), 0.95):
            self.tap(*BACK, wait=4)
            return True
        # 推图中开宝箱会弹「命运大转盘」，点一次（用户 12-26；实测不扣转盘券），转完自己回地图领奖
        if self.appear('WHEEL', (200, 100, 520, 220), 0.9):
            if self.appear('SPIN', (200, 1060, 520, 1140), 0.9):
                if self.spun:
                    self.stop('转盘点过一次后又可以点了，不再点')
                logger.info('命运大转盘，转一次')
                self.spun = True
                self.tap(360, 1101, wait=8)
            else:
                time.sleep(1.5)
            return True
        if self.appear('PUZZLE', (60, 140, 480, 230), 0.9):
            self.solve_puzzle()
            return True
        # 剧情：有选项点第一个（只是台词），没有就点对话框往下走
        options = np.where(cv2.matchTemplate(self.image[500:1100], ASSETS['OPTION'], cv2.TM_CCOEFF_NORMED) > 0.9)[0]
        if len(options):
            self.tap(360, 500 + int(options.min()) + 16, wait=0.8)
            return True
        # 台词有三行时最后一行伸进 y 1170～1200（1-1 天成大人），再看它下面那条
        panels = self.image[1170:1200, 200:520], self.image[1195:1228, 200:520]
        if any(panel.mean() > 200 and panel.std() < 15 for panel in panels):
            if '转职' in ocr_single_line(self.image, (30, 30, 200, 80)):
                # 走地图时撞上转职界面（1-1 超频要塞旁），底部也是浅色的，不能当剧情点；只按返回，什么都不选
                logger.warning('进了转职界面，直接返回')
                self.tap(*BACK, wait=2)
                return True
            self.story = True
            self.tap(360, 1150, wait=0.5)
            return True
        return False

    def puzzle_cells(self):
        """「回路重构」盘面：{(行, 列): (数字或 None, x, y)}"""
        r, g, b = (self.image[..., i].astype(int) for i in range(3))
        mask = ((g > 95) & (g - b > 25) & (abs(g - r) < 40)).astype(np.uint8)
        mask[:270] = mask[1090:] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((25, 25), np.uint8))
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        circles = [(x + w // 2, y + h // 2, w) for x, y, w, h, _ in stats[1:count] if 0.8 < w / h < 1.25 and w >= 50]
        if not circles:
            return {}
        size = int(np.median([c[2] for c in circles]))

        def lines(values):
            groups = []
            for v in sorted(values):
                if not groups or v - groups[-1] > size // 2:
                    groups.append(v)
            return groups

        rows, columns = lines(c[1] for c in circles), lines(c[0] for c in circles)
        cells = {}
        for x, y, _ in circles:
            # 只看圈里面，圆圈的亮边不能算进来
            half = size // 4
            ink = self.image[y - half:y + half, x - half:x + half].min(axis=2) > 125
            text = None
            if ink.sum() > 40:
                # 黑字白底、四周补白，单个数字才认得稳
                digit = cv2.copyMakeBorder(np.where(ink, 0, 255).astype(np.uint8), 20, 20, 60, 60, cv2.BORDER_CONSTANT, value=255)
                digit = cv2.cvtColor(digit, cv2.COLOR_GRAY2RGB)
                text = ocr_single_line(digit, (0, 0, digit.shape[1], digit.shape[0]))
                # 单独一个 1 会认成「一」
                text = re.sub(r'\D', '', re.sub('[一丨|lI]', '1', text))
                if not text:
                    self.stop('回路重构有一格数字认不出')
            row = min(range(len(rows)), key=lambda i: abs(rows[i] - y))
            column = min(range(len(columns)), key=lambda i: abs(columns[i] - x))
            cells[row, column] = (int(text) if text else None, x, y)
        return cells

    @staticmethod
    def puzzle_path(cells):
        """从 1 开始一笔走完所有格子，第 n 步踩到的格子要么写着 n、要么是空的，横竖斜都能走。无解返回 None"""
        numbers = {n: cell for cell, (n, _, _) in cells.items() if n}

        def walk(path):
            step = len(path) + 1
            if step > len(cells):
                return path
            row, column = path[-1]
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    cell = row + i, column + j
                    if cell not in cells or cell in path or cells[cell][0] not in (None, step):
                        continue
                    if step in numbers and numbers[step] != cell:
                        continue
                    found = walk(path + [cell])
                    if found:
                        return found
            return None

        starts = [numbers[1]] if 1 in numbers else [c for c, v in cells.items() if v[0] is None]
        return next((path for path in map(lambda c: walk([c]), starts) if path), None)

    def solve_puzzle(self):
        """「回路重构」：从 1 开始按序拖动，一笔连完所有格子（用户 12-26 点名要推，规则写在界面上）"""
        self.puzzles += 1
        if self.puzzles > 3:
            self.stop('回路重构连了 3 次还没过')
        cells = self.puzzle_cells()
        path = self.puzzle_path(cells) if cells else None
        if not path:
            self.stop(f'回路重构解不出来：{ {c: v[0] for c, v in cells.items()} }')
        logger.info(f'回路重构：{len(cells)} 格，{" → ".join(str(c) for c in path)}')
        points = [cells[c][1:] for c in path]
        events = [f'input motionevent DOWN {points[0][0]} {points[0][1]}']
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            events += [f'input motionevent MOVE {x1 + (x2 - x1) * k // 3} {y1 + (y2 - y1) * k // 3}' for k in (1, 2, 3)]
        events.append(f'input motionevent UP {points[-1][0]} {points[-1][1]}')
        self.device.adb_shell(' && '.join(events), timeout=60)
        time.sleep(3)

    def handle_blank_close(self):
        lines = ocr_lines(self.image, (40, 200, 620, 1270))
        if any('掉落预览' in line[2] for line in lines):
            # 走到「歼灭协议」这类石碑上弹的挑战框（1-1 沉降廊道，推荐 13.4 亿），点框外关掉，不点「挑战」
            logger.info('关掉挑战框')
            self.tap(360, 1200, wait=1.5)
            return True
        for x, y, text, _ in lines:
            if '礼包消失' in text:
                # 付费礼包弹窗（12-27「晋级成长礼包」），点最下面的空白处关掉，里面的按钮一个都不能点
                logger.info('关掉付费礼包弹窗')
                self.tap(360, 1200, wait=1.5)
                return True
            if '空白处关闭' in text:
                self.tap(x, y, wait=1.5)
                return True
            if '持有数量' in text:
                # 点到聊天框里的链接、奖励条会弹道具说明（12-26「星之愿」），点框外关掉，不点「来源」里的跳转
                self.closed += 1
                if self.closed > 3:
                    self.stop('道具说明框关了 3 次还在')
                self.tap(360, 1200, wait=1.5)
                return True
        return False

    def ensure_map(self):
        self.shot()
        if not self.on_map():
            self.settle(60)

    # ---------- 任务条 ----------
    def quest(self):
        """主线任务条「探索诺瓦四 14/100」→ ('诺瓦四', 14)，不是推图任务返回 None"""
        for x1, y1, x2, y2 in ((20, 1014, 225, 1046), (20, 950, 225, 982)):
            match = re.search(r'探索(.+?)\s*(\d+)/100', ocr_single_line(self.image, (x1, y1, x2, y2)))
            if match:
                # 数字贴着区域名时偶尔会多认一位，超过 100 的当认错
                return match.group(1), min(int(match.group(2)), 100)
        return None

    def claim_quest(self):
        """主线任务完成后任务条右边是礼物图标，点了直接领奖并接下一个任务"""
        # 领完接到的下一个任务可能早就做完了（先推过那个区域），接着领
        for _ in range(8):
            if not self.appear('GIFT', GIFT_AREA, 0.8):
                return
            logger.info('领取主线任务奖励')
            self.tap(*self.find('GIFT', GIFT_AREA)[1:], wait=2.5)
            self.settle(60)

    # ---------- 大地图 ----------
    def finish_quest(self):
        """上次推满了还没收尾：先解锁女神像再领奖，领了任务就不知道是哪个区域了"""
        if not self.appear('GIFT', GIFT_AREA, 0.8):
            return
        quest = self.quest()
        if quest:
            self.unlock_statue(quest[0])
            self.ensure_map()
        self.claim_quest()

    def open_big_map(self, zoom=True):
        for _ in range(3):
            self.ensure_map()
            self.tap(*MINIMAP, wait=2)
            self.shot()
            if self.on_big_map():
                # 每次打开缩放都回到中间（滑块在 y=955）
                self.swipe(682, 955, 682, 770 if zoom else 1110, wait=1)
                return self.shot()
        self.stop('大地图打不开')

    def close_big_map(self):
        self.tap(*BACK, wait=1.2)
        self.ensure_map()

    def big_map_areas(self):
        """大地图上没推完的区域：{名字: (探索度, 推荐战力, x, y)}，x、y 是「探索度」那行的位置"""
        lines = ocr_lines(self.image, (0, 0, 660, 1160))
        areas, unnamed = {}, []
        for x, y, text, _ in lines:
            match = re.search(r'探索度\D*(\d+)%', text)
            if not match:
                continue
            above = sorted((l for l in lines if 0 < y - l[1] < 90 and abs(l[0] - x) < 70), key=lambda l: -l[1])
            power = next((parse_power(l[2]) for l in above if parse_power(l[2])), None)
            # 挨着区域名的图标会被认成数字、字母，只留汉字
            names = [re.sub(r'[^\u4e00-\u9fff]', '', l[2]) for l in above if parse_power(l[2]) is None]
            name = next((n for n in names if len(n) >= 2), None)
            if name:
                areas[name] = (int(match.group(1)), power, x, y)
            else:
                unnamed.append((int(match.group(1)), power, x, y))
        # 白框压在字上时整页识别会漏掉「探索度」那行，按区域名的位置单独再认一次
        for x, y, text, _ in lines:
            name = re.sub(r'[^\u4e00-\u9fff]', '', text)
            if len(name) < 2 or name in areas or '探索度' in name or not 30 < y < 1060 or not 95 < x < 560:
                continue
            for dy in (73, 41, 45, 25):
                match = re.search(r'索度\D*(\d+)%', ocr_single_line(self.image, (x - 95, y + dy - 17, x + 95, y + dy + 17)))
                if match:
                    power = parse_power(ocr_single_line(self.image, (x - 80, y + 22, x + 80, y + 56)))
                    areas[name] = (int(match.group(1)), power, x, y + dy)
                    break
        # 名字被白框压住认不出时，按先前认过的推荐战力认；认出了名字的优先，战力相同的两个区域不能互相顶替
        for info in unnamed:
            if info[1] in self.known:
                areas.setdefault(self.known[info[1]], info)
        # 个别字认错（「防空旧垒」→「防空口垒」，12-27）：推荐战力和认过的一样、名字只差一个字，当同一个区域。
        # 只看名字会把「诺瓦八」「诺瓦九」混在一起
        for name in list(areas):
            same = self.known.get(areas[name][1])
            if same and same != name and same not in areas and len(same) == len(name) \
                    and sum(a != b for a, b in zip(same, name)) == 1:
                areas[same] = areas.pop(name)
        return areas

    def view(self, zoom=True):
        """大地图上白框（当前画面范围）的中心，找不到返回 None。白框大小随缩放变，只认放到最大和缩到最小两种"""
        w, h, line, floor = (217, 391, 5, 225) if zoom else (74, 131, 3, 130)
        white = (self.image.min(axis=2) > floor).astype(np.float32)
        white[1150:] = 0
        outline = np.zeros((h, w), np.float32)
        cv2.rectangle(outline, (line // 2, line // 2), (w - 1 - line // 2, h - 1 - line // 2), 1, line)
        # 白框可能有一部分在屏幕外，按露在屏幕里的那部分线算匹配度，至少要露出四成
        pad = (200, 200, 120, 120)
        padded = cv2.copyMakeBorder(white, *pad, cv2.BORDER_CONSTANT)
        inside = np.ones_like(white)
        inside[1150:] = 0
        shown = cv2.matchTemplate(cv2.copyMakeBorder(inside, *pad, cv2.BORDER_CONSTANT), outline, cv2.TM_CCORR)
        result = cv2.matchTemplate(padded, outline, cv2.TM_CCORR) / np.maximum(shown, 0.4 * outline.sum())
        _, score, _, (x, y) = cv2.minMaxLoc(result)
        return (x + w // 2 - 120, y + h // 2 - 200) if score > 0.45 else None

    def aim(self, x, y):
        """让大地图上的 (x, y) 出现在画面里能点的地方，关掉大地图，返回它在画面上的坐标"""
        # 传送门、女神像的图标按了不移画面（激活过的会弹「传送」），换成按它旁边
        for ox, oy in ((0, 0), (0, -50), (0, 50), (50, 0), (-50, 0), (0, 0)):
            view = self.view()
            if view:
                sx, sy = CENTER[0] + (x - view[0]) * 100 / BIG_TILE, CENTER[1] + (y - view[1]) * 100 / BIG_TILE
                if self.tappable(sx, sy):
                    self.close_big_map()
                    return int(sx), int(sy)
            self.hold(x + ox, y + oy)
            self.shot()
            if not self.on_big_map():
                self.tap(360, 1200, wait=1.2)
                self.shot()
        self.stop(f'大地图上按 ({x}, {y})，画面没有移过去')

    def region_mask(self, x, y):
        """从 (x, y) 往外漫开，被区域之间的虚线和已推完的亮色区域挡住，得到这个区域在画面里的范围"""
        image = self.image.astype(int)
        value = image.max(axis=2)
        gray = (value - image.min(axis=2)) <= 6
        # 虚线是灰色的一段一段，横着、竖着各接起来，只留够一格长的线
        dash = (gray & (value >= 56) & (value <= 190)).astype(np.uint8)
        # 白框（当前画面范围）和它的边不算
        white = cv2.dilate((value > 200).astype(np.uint8), np.ones((7, 7)))
        dash[white > 0] = 0
        wall = np.zeros_like(dash)
        for kernel in ((25, 1), (1, 25)):
            joined = cv2.morphologyEx(dash, cv2.MORPH_CLOSE, np.ones(kernel, np.uint8))
            length = (24, 1) if kernel[0] > 1 else (1, 24)
            wall |= cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones(length, np.uint8))
        # 字的笔画会围成小圈，把起点关在里面
        for lx, ly in [(x, y), *(i[2:] for i in self.big_map_areas().values())]:
            wall[max(0, ly - 95):ly + 18, max(0, lx - 95):lx + 95] = 0
        wall = cv2.dilate(wall, np.ones((3, 3), np.uint8))
        # 已推完的区域底色亮（地面 93、墙 75），没推完的最亮 56 左右；点和文字不算墙
        bright = cv2.morphologyEx((value > 62).astype(np.uint8), cv2.MORPH_OPEN, np.ones((35, 35), np.uint8))
        blocked = (wall | bright).astype(np.uint8)
        blocked[1165:] = 1
        blocked[30:262, 535:712] = 1
        # 角色头像标记会压断虚线，整个当成墙，不然会漫到隔壁区域
        glow = ((image[..., 0] - image[..., 2] > 50) & (image[..., 1] > 140)).astype(np.uint8)
        count, _, stats, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(glow, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8)))
        for bx, by, w, h, _ in stats[1:count]:
            if 55 <= w <= 100 and 55 <= h <= 90:
                blocked[by:by + h, max(0, bx - 15):bx + w + 15] = 1
        seeds = np.argwhere(blocked[max(0, y - 60):y + 60, max(0, x - 60):x + 60] == 0)
        if not len(seeds):
            return np.zeros_like(blocked)
        oy, ox = max(0, y - 60), max(0, x - 60)
        sy, sx = min(seeds, key=lambda p: (p[0] + oy - y) ** 2 + (p[1] + ox - x) ** 2)
        _, labels = cv2.connectedComponents(1 - blocked, connectivity=4)
        return (labels == labels[sy + oy, sx + ox]).astype(np.uint8)

    def dots(self, mask, labels=()):
        """区域里的点：[(种类, x, y)]。红点是怪，绿点是物资，黄色是宝箱等"""
        r, g, b = (self.image[..., i].astype(int) for i in range(3))
        near = cv2.dilate(mask, np.ones((9, 9), np.uint8)) > 0
        colors = {
            '怪物': (r > 215) & (g > 110) & (g < 165) & (b < 125),
            '物资': (g > 190) & (g < 235) & (r > 132) & (r < 172) & (b > 85) & (b < 125),
            '宝箱': (r > 120) & (r - b > 60) & (g - b > 45) & (abs(r - g) < 60),
        }
        found = []
        # 推荐战力、探索度是黄绿色字，描边会混进宝箱的颜色里，把字所在的地方去掉
        for x, y in labels:
            colors['宝箱'][max(0, y - 95):y + 18, max(0, x - 95):x + 95] = False
        for kind, color in colors.items():
            color = (color & near).astype(np.uint8)
            color[1150:] = 0
            count, _, stats, centers = cv2.connectedComponentsWithStats(cv2.morphologyEx(color, cv2.MORPH_CLOSE, np.ones((3, 3))))
            for i in range(1, count):
                x, y, w, h, size = stats[i]
                # 推荐战力和探索度是同样的黄绿色字，笔画零碎；点是实心的圆
                if size >= 90 and 9 <= w <= 45 and 9 <= h <= 60 and size / (w * h) > 0.5:
                    # 挨着的怪会连成一条，按一格 30 像素拆开
                    parts = max(1, round(h / (BIG_TILE + 2)))
                    for n in range(parts):
                        found.append((kind, int(x + w // 2), int(y + h * (2 * n + 1) / (2 * parts))))
        return found

    def badges(self, mask):
        """能解锁的女神像右上角有红底白字的「!」，会盖住半个图标，按「!」的位置推出女神像"""
        r, g, b = (self.image[..., i].astype(int) for i in range(3))
        red = ((r > 200) & (g < 90) & (b < 90)).astype(np.uint8)
        red[1150:] = 0
        near = cv2.dilate(mask, np.ones((9, 9), np.uint8))
        count, _, stats, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(red, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)))
        found = []
        for x, y, w, h, size in stats[1:count]:
            cx, cy = int(x + w // 2), int(y + h // 2)
            if 15 <= w <= 28 and 15 <= h <= 28 and size / (w * h) > 0.6 and near[cy, cx]:
                found.append(('女神像', cx - 13, cy + 13))
        return found

    def entrances(self, mask, label):
        """
        区域的入口：边界上又白又亮的那段虚线（用户 12-26），暗的虚线只是边界，过不去。
        返回入口往区域里面走一格的点，按离画面中心远近排
        """
        image = self.image.astype(int)
        value = image.max(axis=2)
        bright = ((value - image.min(axis=2) <= 14) & (value >= 130)).astype(np.uint8)
        bright[1160:] = 0
        bright[780:, 655:710] = 0
        for x, y in [label, *(i[2:] for i in self.big_map_areas().values())]:
            bright[max(0, y - 95):y + 18, max(0, x - 95):x + 95] = 0
        view = self.view()
        if view:
            # 当前画面的白框也是白线，去掉
            cv2.rectangle(bright, (int(view[0]) - 107, int(view[1]) - 194), (int(view[0]) + 107, int(view[1]) + 194), 0, 13)
        points = []
        for kernel, size in (((15, 1), (45, 1)), ((1, 15), (1, 45))):
            line = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones(kernel, np.uint8))
            line = cv2.morphologyEx(line, cv2.MORPH_OPEN, np.ones(size, np.uint8))
            count, _, stats, _ = cv2.connectedComponentsWithStats(line)
            for x, y, w, h, _ in stats[1:count]:
                # 虚线只有三四像素宽，粗的是字或图标
                if min(w, h) > 8:
                    continue
                # 得是一段一段的（每段约 13 像素），头像标记的圆边、图标的边是连着的
                along = bright[y:y + h, x:x + w].max(axis=1 if h > w else 0).astype(int)
                if (np.diff(along) == 1).sum() < max(w, h) / 25:
                    continue
                # 角色头像标记的白圈有黄色光晕，虚线旁边没有
                around = image[max(0, y - 12):y + h + 12, max(0, x - 12):x + w + 12]
                if ((around[..., 0] - around[..., 2] > 70) & (around[..., 1] > 150)).sum() > 40:
                    continue
                cx, cy = int(x + w // 2), int(y + h // 2)
                sides = ((-BIG_TILE, 0), (BIG_TILE, 0)) if h > w else ((0, -BIG_TILE), (0, BIG_TILE))
                ends = [(cx + dx, cy + dy) for dx, dy in sides]
                inside = [0 <= px < 720 and 0 <= py < 1160 and mask[py, px] > 0 for px, py in ends]
                # 入口在边界上，一边是这个区域，另一边不是
                if sum(inside) == 1:
                    points.append(ends[inside.index(True)])
        return sorted(points, key=lambda p: (p[0] - CENTER[0]) ** 2 + (p[1] - CENTER[1]) ** 2)

    def frontier(self, mask):
        """看得见的地面和迷雾的交界，往迷雾里探。返回按离画面中心远近排的点"""
        image = self.image.astype(int)
        value, low = image.max(axis=2), image.min(axis=2)
        fog = (value <= 40) & (value - low <= 4) & (mask > 0)
        seen = (value <= 62) & (value - low >= 8) & (mask > 0)
        if seen.sum() < 200:
            return []
        # 能走的地面比墙亮
        limit = np.percentile(value[seen], [10, 95]).mean()
        floor = cv2.morphologyEx((seen & (value > limit)).astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        fog = cv2.morphologyEx(fog.astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        edge = cv2.dilate(floor, np.ones((31, 31), np.uint8)) & fog
        points = []
        for y, x in np.argwhere(edge)[::40]:
            if all((x - px) ** 2 + (y - py) ** 2 > 45 ** 2 for px, py in points):
                points.append((int(x), int(y)))
        return sorted(points, key=lambda p: (p[0] - CENTER[0]) ** 2 + (p[1] - CENTER[1]) ** 2)

    def locate(self, name):
        """把大地图移到 name 上并放到最大，返回它的 (探索度, 推荐战力, x, y)；已经推完（没有探索度那行）返回 None"""
        self.open_big_map()
        areas = self.big_map_areas()
        if name in areas:
            return areas[name]
        # 缩到最小找，画面外的区域拖着大地图绕两圈找
        self.close_big_map()
        self.open_big_map(zoom=False)
        # 绕着角色拖两圈够不到远处的区域（险桥据点、失控炉区，1-1），和扫图一样整张按行扫
        for _ in self.sweep():
            areas = self.big_map_areas()
            if name in areas:
                break
            lines = ocr_lines(self.image, (0, 0, 720, 1160))
            for x, y, text, _ in lines:
                # 名字下面还写着「探索度」的没解锁女神像，整块亮着也不算推完（诺瓦十五，1-1）
                if any('探索' in t and abs(tx - x) < 90 and 0 < ty - y < 100 for tx, ty, t, _ in lines):
                    continue
                # 推完的区域整块是亮的（地面 93、墙 75），没推完的最亮 56 左右；光是没认出探索度不能当推完
                if name in text and np.median(self.image[y + 14:y + 45, max(0, x - 60):x + 60].max(axis=2)) > 64:
                    return None
        else:
            self.stop(f'大地图上找不到「{name}」的探索度')
        if areas[name][1]:
            self.known[areas[name][1]] = name
        x, y = areas[name][2:]
        for oy in (0, -50, 20, -60):
            self.hold(x, y + oy)
            self.shot()
            if not self.on_big_map():
                # 按到了已激活的传送门，弹出「传送」框，点框外关掉
                self.tap(360, 1200, wait=1.2)
                self.shot()
            view = self.view(zoom=False)
            if view and abs(view[0] - x) < 25 and abs(view[1] - y - oy) < 25:
                break
        else:
            self.stop(f'画面移不到「{name}」')
        self.close_big_map()
        self.open_big_map()
        areas = self.big_map_areas()
        # 挨着地图边的区域移不到中间，名字会被底部、顶部的按钮挡住（吊臂工地），拖开再认
        # 四个斜角和上下左右都走到
        for dx, dy in ((1, 0), (0, -1), (0, 2), (-2, 0), (0, -1), (0, -1), (1, 0), (0, 2)):
            if name in areas:
                break
            self.swipe(330 - dx * 115, 600 - dy * 150, 330 + dx * 115, 600 + dy * 150, duration=1200, wait=1.2)
            self.shot()
            areas = self.big_map_areas()
        if name not in areas:
            self.stop(f'移过去后认不出「{name}」的探索度')
        return areas[name]

    # ---------- 推图 ----------
    def own_power(self):
        return parse_power(ocr_single_line(self.image, (150, 72, 265, 106)))

    def too_strong(self, x, y):
        """大地图上「探索度」那行是红字：推荐战力比自身高太多。白、绿、橙字都能推（用户 12-26）"""
        r, g, b = (self.image[y - 12:y + 12, x - 70:x + 70, i].astype(int) for i in range(3))
        # 橙字 (220,107,15) 的绿远大于蓝，红字 (202,75,74) 两者接近
        return ((r > 170) & (g < 120) & (b < 120) & (g - b < 40)).sum() > 60

    def check_power(self, name, need, red):
        """red：大地图上是不是红字"""
        self.ensure_map()
        power = self.own_power()
        logger.info(f'{name} 推荐战力 {need and need / 1e8} 亿，自身 {power and power / 1e8} 亿')
        if red:
            raise PushStop(f'{name} 推荐战力比自身高太多，跳过')

    def push_area(self, name, limit=80):
        """推一个区域，不需要任务追踪：开大地图找到它、从入口走进去，之后看着小地图走"""
        logger.hr(f'推图 {name}', level=1)
        checked, tried, last = False, {}, None
        near, statue = {}, None
        # 镜头位置是上一个区域算的，认不出自己名字时沿用它会往反方向拖（装甲防线，1-1）
        self.camera = None
        for step in range(limit):
            if self.unlocked:
                self.ensure_map()
                self.unlocked, statue = False, step
                if self.where()[0] == name:
                    logger.info(f'{name} 已推完')
                    return True
            if checked:
                # 人在区域里就看着小地图走，小地图上没东西了才开大地图
                self.ensure_map()
                if self.near_step(name, near):
                    continue
            try:
                info = self.locate(name)
            except PushStop:
                # 人站在区域边上解锁的神像（12-27 机壳堆地）：推完的区域没有探索度那行，也不一定认得出是亮的
                # 只放过刚解锁后的几步，早先解锁的（可能是别的区域的神像）不算
                if statue is None or step - statue > 3:
                    raise
                info = None
                self.shot()
                if self.on_big_map():
                    self.tap(*BACK, wait=1.2)
            else:
                if info is None:
                    self.close_big_map()
            if info is None:
                logger.info(f'{name} 已推完')
                return True
            progress, need, x, y = info
            if not checked:
                red = self.too_strong(x, y)
                self.close_big_map()
                self.check_power(name, need, red)
                checked = True
                continue
            if progress >= 100:
                self.close_big_map()
                self.unlock_statue(name)
                continue
            if progress != last:
                tried, last = {}, progress
            logger.info(f'{name} {progress}%，第 {step + 1} 步')
            self.map_step(name, info, tried)
        self.stop(f'{name} 走了 {limit} 步还没推完')

    # ---------- 看着小地图走 ----------
    def where(self):
        """小地图下面的「吊臂工地(188,40)」→ (区域名, x, y)，往右 x 变大、往上 y 变大。认不出返回 (None, 0, 0)"""
        for _ in range(3):
            match = re.match(r'([\u4e00-\u9fff]+)(\d{2,3}),(\d{2,3})$', self.position()) \
                or re.match(r'([\u4e00-\u9fff]+)(\d{3})(\d{2})$', self.position())
            if match:
                area, x, y = match.group(1), int(match.group(2)), int(match.group(3))
                last, self.seen = self.seen, (area, x, y)
                # 坐标会漏认一位（「92,110」认成「92,10」），同一区域里一步跳出 30 格的不信
                if last is None or last[0] != area or max(abs(x - last[1]), abs(y - last[2])) <= 30:
                    return area, x, y
                self.seen = last
            time.sleep(0.4)
            self.shot()
        # 连着认不出：可能真的传送走了，下一次认到什么算什么
        self.seen = None
        return None, 0, 0

    def update_camera(self, x, y):
        """按自己名字在画面上的位置算镜头；自己在画面外时沿用上次的（走路、打怪镜头都不动）"""
        low = self.image.min(axis=2).astype(np.float32)
        templates = [self.player] if self.player is not None else []
        if not templates:
            # 左上角的名字和头顶的是同一种字，缩小到 0.7 倍左右就能当模板；可能正被标记盖住，匹配上了才留用
            columns = np.where((low[20:46, 114:290] > 200).any(axis=0))[0]
            if len(columns):
                title = low[20:46, 114:min(290, 114 + int(columns.max()) + 4)]
                templates = [cv2.resize(title, None, fx=k, fy=k) for k in (0.68, 0.72, 0.76, 0.8)]
        best = 0.84
        for template in templates:
            h, w = template.shape
            _, score, _, (left, up) = cv2.minMaxLoc(cv2.matchTemplate(low[130:1055], template, cv2.TM_CCOEFF_NORMED))
            if score > best:
                best, self.player = score, template
                self.camera = left + w // 2 - x * TILE, up + 130 + h // 2 - NAME_BELOW + y * TILE
        return self.camera is not None

    def mini_targets(self):
        """小地图上的点：[(种类, 右几格, 上几格)]。带红「!」的神像、传送门可以直接去点"""
        cx, cy = MINI_CENTER
        size = (MINI_RANGE + 1) * MINI_TILE
        area = self.image[cy - size:cy + size, cx - size:cx + size]
        r, g, b = (area[..., i].astype(int) for i in range(3))
        colors = {
            '怪物': (r > 200) & (g > 100) & (g < 165) & (b < 130),
            '物资': (g > 170) & (r > 110) & (r < 180) & (b > 70) & (b < 130) & (g - r > 40),
            '宝箱': (r > 140) & (r - b > 70) & (g - b > 50) & (abs(r - g) < 60),
        }
        red = ((r > 190) & (g < 95) & (b < 95)).astype(np.uint8)
        found = []
        for kind, color in colors.items():
            count, _, stats, _ = cv2.connectedComponentsWithStats(color.astype(np.uint8))
            for x, y, w, h, n in stats[1:count]:
                # 点约 6 像素，大怪和神像、传送门图标十几像素；更大的是副本、校验门那种建筑和标记的光晕
                if not (4 <= w <= 20 and 4 <= h <= 20 and n >= 12):
                    continue
                dx, dy = x + w / 2 - size, size - y - h / 2
                if np.hypot(dx, dy) > MINI_RANGE * MINI_TILE:
                    continue
                mark = red[max(0, y - 6):y + h, max(0, x - 2):x + w + 8].sum() >= 6
                found.append(('可激活' if kind == '宝箱' and mark else kind, round(dx / MINI_TILE), round(dy / MINI_TILE)))
        return [t for t in found if t[1:] != (0, 0)]

    def mini_frontier(self):
        """小地图上看得见的地面和迷雾挨着的格子：[(右几格, 上几格)]，由近到远"""
        image = self.image.astype(int)
        cells = {}
        for dx in range(-MINI_RANGE, MINI_RANGE + 1):
            for dy in range(-MINI_RANGE, MINI_RANGE + 1):
                if np.hypot(dx, dy) > MINI_RANGE:
                    continue
                x, y = MINI_CENTER[0] + dx * MINI_TILE, MINI_CENTER[1] - dy * MINI_TILE
                color = np.median(image[y - 3:y + 3, x - 3:x + 3].reshape(-1, 3), axis=0)
                value, chroma = color.max(), color.max() - color.min()
                # 没推完的地面 44～62、墙 40；迷雾 36 左右而且是灰的；推完的区域更亮
                cells[dx, dy] = '迷雾' if value < 44 and chroma <= 5 else '地面' if 44 <= value <= 64 and chroma >= 7 else '其他'
        around = [(i, j) for i in range(-2, 3) for j in range(-2, 3)]
        edge = [c for c, kind in cells.items() if kind == '地面' and c != (0, 0)
                and sum(cells.get((c[0] + i, c[1] + j)) == '迷雾' for i, j in around) >= 3]
        return sorted(edge, key=lambda c: abs(c[0]) + abs(c[1]))

    def tap_tile(self, x, y):
        """点世界坐标 (x, y) 那一格，不在能点的地方就先拖镜头"""
        for _ in range(6):
            sx, sy = self.camera[0] + x * TILE, self.camera[1] - y * TILE
            if self.tappable(sx, sy):
                self.tap(sx, sy, wait=0.5)
                return
            dx, dy = (int(np.clip(v, -330, 330)) for v in (CENTER[0] - sx, CENTER[1] - sy))
            self.swipe(360 - dx // 2, 640 - dy // 2, 360 + dx // 2, 640 + dy // 2, duration=1200, wait=0.8)
            # 松手后还会滑一点，实测多 7% 左右
            self.camera = self.camera[0] + dx * 1.07, self.camera[1] + dy * 1.07
        self.stop(f'拖不到 ({x}, {y})')

    def near_step(self, name, tried):
        """
        像人一样走一步：小地图上有怪、物资、宝箱就直接在画面里点最近的，没有就往最近的迷雾边走。
        不开大地图。人不在这个区域、或者周围没有可去的地方返回 False。
        """
        area, x, y = self.where()
        if area != name or not self.update_camera(x, y):
            return False
        targets = [(kind, x + dx, y + dy) for kind, dx, dy in self.mini_targets()]
        if set(targets) != tried.get('targets'):
            # 点有变化说明有进展，之前点了没反应的（被怪围住的物资）可以再试
            for key in [k for k in tried if k != 'targets' and k[0] != '迷雾']:
                del tried[key]
            tried['targets'] = set(targets)
        # 普通的金色图标可能是还不能解锁的神像，放到最后
        order = {'宝箱': 1}
        targets.sort(key=lambda t: (order.get(t[0], 0), abs(t[1] - x) + abs(t[2] - y)))
        targets += [('迷雾', x + dx, y + dy) for dx, dy in self.mini_frontier()]
        target = next((t for t in targets if t not in tried), None)
        if target is None:
            return False
        tried[target] = True
        if target[0] == '迷雾':
            # 旁边几格是同一片，走过去就都看见了
            for i in range(-2, 3):
                for j in range(-2, 3):
                    tried['迷雾', target[1] + i, target[2] + j] = True
        logger.info(f'({x}, {y}) 去{target[0]} ({target[1]}, {target[2]})，周围 {len(tried["targets"])} 个点')
        self.tap_tile(*target[1:])
        self.settle()
        return True

    def look_around(self, name, info):
        """区域比一屏大时，入口和点会在画面外：先给出当前画面，再把大地图往右、左、下、上各拖开一段。给出 (区域信息, 区域范围)"""
        yield info, self.region_mask(*info[2:])
        for dx, dy in ((-1, 0), (2, 0), (-1, -1), (0, 2)):
            self.swipe(330 - dx * 115, 600 - dy * 120, 330 + dx * 115, 600 + dy * 120, duration=1200, wait=1.2)
            self.shot()
            info = self.big_map_areas().get(name)
            if info:
                yield info, self.region_mask(*info[2:])

    def map_step(self, name, info, tried):
        """
        按大地图上的点走一步，调用前大地图要已经放大、对准这个区域（locate 之后）。
        先去最近的怪、物资、宝箱，没有点就往迷雾边上探；探索度没变之前，同一个点只试一次。
        """
        for info, mask in self.look_around(name, info):
            x, y = info[2:]
            dots = self.dots(mask, [(x, y)])
            targets = sorted(dots, key=lambda d: (d[1] - CENTER[0]) ** 2 + (d[2] - CENTER[1]) ** 2)
            # 还没进过的区域只能从入口进，先去入口
            if info[0] == 0:
                targets = [('入口', *p) for p in self.entrances(mask, (x, y))] + targets
            targets += [('迷雾', *p) for p in self.frontier(mask)]
            target = next((t for t in targets if self.key(t, (x, y)) not in tried), None)
            if target:
                break
        else:
            self.stop(f'{name} 探索度 {info[0]}%，看得见的目标都试过了，没有进展（可能有要解锁的门，比如诺瓦七的校验门要位阶够）')
        tried[self.key(target, (x, y))] = True
        logger.info(f'看到 {len(dots)} 个点，去{target[0]} ({target[1]}, {target[2]})')
        self.tap(*self.aim(target[1], target[2]), wait=0.5)
        self.settle()

    @staticmethod
    def key(target, origin):
        """区域名在地图上的位置固定，拿它当原点，镜头移动后同一个点还是同一个键"""
        return target[0], round((target[1] - origin[0]) / BIG_TILE), round((target[2] - origin[1]) / BIG_TILE)

    # ---------- 跟着任务追踪推 ----------
    @staticmethod
    def tappable(x, y):
        """避开头像、小地图、挑战赛图标、公会讨伐横幅、任务条、聊天框这些会点开别的东西的地方"""
        # 右上是小地图、挑战赛图标，下面还会出现「限时礼包」（付费）。多一个「混沌侵袭」时礼包图标被挤到 y=690（12-27）
        return 30 <= x <= 690 and 300 <= y <= 930 and not (x > 590 and y < 700) and not (x < 250 and y > 835)

    def marker(self):
        """黄点（任务追踪标记）的位置，没有返回 None。任务条上的追踪按钮是同一个图案，要遮掉"""
        _, bx, by = self.find('TRACK_OFF', TRACK_AREA)
        image = self.image
        self.image = image.copy()
        self.image[by - 24:by + 24, bx - 23:bx + 23] = 0
        score, x, y = self.find('MARKER')
        self.image = image
        return (x, y) if score >= 0.8 else None

    def lock_marker(self):
        """把黄点指的目标弄到画面里能点的地方，返回目标的位置；没有黄点返回 None"""
        last = None
        for _ in range(12):
            spot = self.marker()
            if spot is None:
                return None
            x, y = spot
            # 目标在黄点下面约一格
            if 75 <= x <= 645 and y >= 130 and self.tappable(x, y + 92):
                return x, y + 92
            # 点一下黄点，画面就锁定到目标。黄点浮在所有按钮上面，压着按钮也能直接点，
            # 只有聊天框会挡住它（用户 12-26），这时先把镜头拖开
            behind_chat = 1030 <= y <= 1185
            if not behind_chat and spot != last:
                self.tap(x, y, wait=1.8)
            else:
                dx, dy = np.clip(360 - x, -250, 250), np.clip(640 - y, -300, 300)
                self.swipe(360 - dx // 2, 620 - dy // 2, 360 + dx // 2, 620 + dy // 2)
            last = spot
            self.shot()
            if not self.on_map():
                self.settle(60)
        self.stop('黄点一直拖不到能点的位置')

    def push_quest(self, limit=100):
        """推主线任务要求的区域，跟着黄点走，推完激活女神像、领任务奖励"""
        self.ensure_map()
        self.finish_quest()
        self.shot()
        quest = self.quest()
        if quest is None and self.lock_marker():
            # 黄点可能正好压在任务条的字上，挪开再认
            quest = self.quest()
        if quest is None:
            self.stop('主线任务不是「探索某区域」')
        name = quest[0]
        logger.hr(f'推图 {name}（主线）', level=1)
        # 整块没进过的主线区域大地图上可能定位不到（12-29 诺瓦十），照样跟着任务追踪走
        try:
            info = self.locate(name)
        except PushStop as e:
            logger.warning(f'{e}，改跟任务追踪走')
            info = None
        red = info is not None and self.too_strong(*info[2:])
        self.close_big_map()
        if info:
            self.check_power(name, info[1], red)
        tried, near = {}, {}
        self.enter(name)
        stuck, last, missing = 0, None, 0
        for step in range(limit):
            self.ensure_map()
            if self.appear('GIFT', GIFT_AREA, 0.8):
                break
            quest = self.quest()
            if quest and quest[1] >= 100:
                break
            score, x, y = self.find('TRACK_OFF', TRACK_AREA)
            if score >= 0.96 and self.marker() is None:
                logger.info('打开任务追踪')
                self.tap(x, y, wait=1.5)
                self.shot()
            target = self.lock_marker()
            if target is None:
                # 刚打完、刚拿完东西时黄点会晚一点出来
                missing += 1
                if missing <= 2:
                    time.sleep(1.5)
                    continue
            else:
                missing = 0
            state = (quest, self.position())
            stuck = stuck + 1 if state == last else 0
            last = state
            if target and stuck >= 2 and self.story:
                # 诺瓦五：点怪只会弹「先去找C01了解下莱伊的计划吧」，要先去安全屋找 C01（12-26）
                self.stop(f'{name} 有前置剧情，先推剧情里提到的地方（大地图上旁边没推完的小图）')
            self.story = False
            if stuck == 0 and quest != tried.get('quest'):
                tried = {'quest': quest}
            if target is None or stuck >= 2:
                # 黄点被自己的头像标记盖住（诺瓦六，12-26）；目标被怪围住；目标隔着墙
                # （火种飞船在安全屋南墙后面，要从诺瓦五那边进，12-26）。
                # 这几种都跟着黄点走不过去，换成按大地图上的点走
                if self.near_step(name, near):
                    continue
                logger.info(f'{name} 跟着黄点走不了，按大地图找')
                info = self.locate(name)
                if info is None:
                    self.close_big_map()
                    break
                self.map_step(name, info, tried)
                continue
            x, y = target
            logger.info(f'{name} {quest and quest[1]}%，第 {step + 1} 步，{self.position()}，点 ({x}, {y})')
            self.tap(x, y, wait=0.5)
            self.settle()
        else:
            self.stop(f'{name} 走了 {limit} 步还没推完')
        logger.info(f'{name} 探索度 100%')
        self.unlock_statue(name)
        self.ensure_map()
        self.claim_quest()
        return True

    def enter(self, name):
        """人还不在这个区域时，先把视角移到入口，点入口里面的地面跑过去（用户 12-26）。黄点可能在墙后面，直接点走不到"""
        self.shot()
        if name in self.position():
            return
        info = self.locate(name)
        if info is None:
            self.close_big_map()
            return
        for info, mask in self.look_around(name, info):
            points = self.entrances(mask, info[2:])
            if points:
                break
        else:
            logger.info(f'{name} 没看到入口，跟着黄点走')
            self.close_big_map()
            return
        logger.info(f'{name} 先去入口 {points[0]}')
        self.tap(*self.aim(*points[0]), wait=0.5)
        self.settle()

    def unlock_statue(self, name):
        """探索度满了，女神像在大地图上是金色图标。按住移过去再点它，弹窗里点「解锁」（免费）"""
        tried = set()
        for _ in range(5):
            info = self.locate(name)
            if info is None:
                # 已经解锁过
                if not tried:
                    logger.warning(f'{name} 大地图上没有探索度那行，按已解锁处理')
                self.close_big_map()
                return
            # 神像可能在画面外，和找点一样往四周拖着看
            for info, mask in self.look_around(name, info):
                origin = info[2:]
                gold = self.badges(mask) or [d for d in self.dots(mask, [origin]) if d[0] == '宝箱']
                gold = [d for d in gold if self.key(d, origin) not in tried]
                if gold:
                    break
            if not gold:
                break
            target = min(gold, key=lambda d: abs(d[1] - 360) + abs(d[2] - 640))
            tried.add(self.key(target, origin))
            self.tap(*self.aim(*target[1:]), wait=0.5)
            self.settle()
            if self.unlocked:
                return
        self.ensure_map()
        self.stop(f'{name} 探索度满了，但女神像没找到或者点了没解锁')

    # ---------- 全部推一遍 ----------
    def goto_map(self):
        """从家园进大地图：底部「世界」→ 中间的当前星球。已经在大地图里就什么都不做"""
        self.shot()
        ui = LoginHandler(self.config, self.device)
        ui.device.screenshot()
        # 家园右下角也是这个背包按钮，不能只看 on_map
        if self.on_map() and not ui.ui_page_appear(page_home):
            return
        self.clear_home_popups()
        ui.ui_ensure(page_home)
        # 刚回到家园时点击可能被吞掉（12-27 点到了每日签到），确认进了星图再点星球
        for _ in range(3):
            self.tap(640, 1230, wait=5)
            self.shot()
            if self.appear('WORLD', (560, 1220, 720, 1280), 0.9):
                self.tap(370, 620, wait=7)
                self.ensure_map()
                return
        self.stop('进不了世界星图')

    def clear_home_popups(self, quiet=6):
        """登录、断线重连后家园上会晚几秒弹「每日签到」「活动汇总」，连着 quiet 秒没有弹窗才算清干净"""
        last, deadline = time.time(), time.time() + 60
        while time.time() - last < quiet and time.time() < deadline:
            self.shot()
            if SIGNIN_CHECK.match(self.image, offset=(20, 20)) or EVENT_CHECK.match(self.image, offset=(10, 10)):
                self.tap(*BACK, wait=2)
                last = time.time()
                continue
            time.sleep(1)

    def sweep(self):
        """缩到最小的大地图从左上角起按行拖到右下角，每到一处截一张图"""

        def pan(dx, dy):
            # dx、dy 是地图内容移动的方向
            self.swipe(360 - dx // 2, 620 - dy // 2, 360 + dx // 2, 620 + dy // 2, duration=900, wait=0.8)

        for _ in range(5):
            pan(450, 600)
        for row in range(5):
            last = None
            for _ in range(6):
                self.shot()
                yield
                # 拖不动了（到边了）换下一行
                if last is not None and np.abs(self.image[200:1000].astype(int) - last).mean() < 2:
                    break
                last = self.image[200:1000].astype(int)
                pan(-450 if row % 2 == 0 else 450, 0)
            pan(0, -500)

    def scan_areas(self):
        """缩到最小，拖着整张大地图扫一遍。返回 {区域名: (探索度, 推荐战力, 是不是红字)}"""
        self.ensure_map()
        own = self.own_power()
        self.open_big_map(zoom=False)

        found = {}
        for _ in self.sweep():
            for name, (progress, power, x, y) in self.big_map_areas().items():
                # 白框压住字时会把红字认成不红（12-27 辐热工区）：有一次认成红字就算红字，
                # 推荐战力高出自身两成以上的也算（实测橙字最高 1.1 倍，红字最低 1.27 倍）
                red = bool(self.too_strong(x, y)) or bool(own and power and power > own * 1.2)
                old = found.get(name)
                found[name] = (progress, power or (old and old[1]), red or bool(old and old[2]))
        self.close_big_map()
        return found

    def recover(self):
        """推图停在认不出的画面时，重启游戏回到大地图"""
        LoginHandler(self.config, self.device).app_restart()
        self.goto_map()

    def push_all(self):
        """一个个推，直到只剩红字、跳过名单和这次推不动的区域"""
        done, failed = [], {}
        try:
            self._push_areas(done, failed)
        except (PushStop, *GAME_ERRORS) as e:
            # 重启登录失败、扫图认不出画面等：剩下的不推了，已经推完的照常记下
            logger.error(f'推图中断: {type(e).__name__} {e}')
        logger.info(f'推图结束，推完: {"、".join(done) or "无"}；推不动: {"、".join(failed) or "无"}')

    def _push_areas(self, done, failed):
        deadline = time.time() + ALL_TIMEOUT
        self.goto_map()
        while time.time() < deadline:
            areas = self.scan_areas()
            logger.info('没推完的区域: ' + ', '.join(
                f'{n}({p}%{"，红字" if red else ""})' for n, (p, _, red) in areas.items()))
            todo = [n for n, (_, _, red) in areas.items()
                    if not red and n not in failed and n not in done and not n.startswith(SKIP_AREAS)
                    # 带「亿」「万」的是把推荐战力那行认成了名字
                    and not re.search('[亿万]', n)
                    # 名字只认出一半（「机修坞」→「修坞」）的不重复推。战力不同的是两个区域（「诺瓦十」和「诺瓦十一」）
                    and not any(n != other and n in other and areas[n][1] in (None, areas[other][1])
                                for other in areas)]
            if not todo:
                break
            # 主线任务要求的区域先推：整块没进过时大地图上没有点可走，只能跟着任务追踪走，推完也才解锁别的。
            # 其余推荐战力低的先推，没写战力的放最后
            self.ensure_map()
            self.dungeons = self.puzzles = self.closed = 0
            self.spun = self.unlocked = False
            # 上一个区域的主线奖励没领的话任务条还停在它上面，下一个主线区域就认不出
            try:
                self.finish_quest()
            except PushStop as e:
                # 神像点不上也要领奖，不然认不出下一个主线区域
                logger.warning(f'主线区域没收好尾: {e}')
                self.ensure_map()
                self.claim_quest()
            quest = self.quest()
            main = quest[0] if quest and quest[0] in todo else None
            name = main or min(todo, key=lambda n: areas[n][1] or float('inf'))
            self.unlocked = False
            try:
                if main:
                    self.push_quest(limit=150)
                else:
                    self.push_area(name, limit=150)
                done.append(name)
            except (PushStop, *GAME_ERRORS) as e:
                logger.warning(f'{name} 推不动: {e}')
                failed[name] = str(e)
                self.recover()
        else:
            logger.warning(f'超过 {ALL_TIMEOUT // 60} 分钟，剩下的下次再推')

    def show_areas(self):
        self.open_big_map(zoom=False)
        for name, (progress, power, _, _) in self.big_map_areas().items():
            logger.info(f'{name}: 探索度 {progress}%，推荐战力 {power / 1e8 if power else "未显示"} 亿')
        self.close_big_map()


def main():
    parser = argparse.ArgumentParser(description='自动推大地图')
    parser.add_argument('area', nargs='?', help='区域名，不写就推当前主线任务要求的区域')
    parser.add_argument('--list', action='store_true', help='只列出没推完的区域')
    parser.add_argument('--all', action='store_true', help='能推的区域全部推一遍')
    parser.add_argument('--config', default='zjcs')
    args = parser.parse_args()
    if read_runtime(args.config).get('alive'):
        logger.critical('日常脚本正在运行，先等它停下')
        return 1
    push = MapPush(ZjcsConfig(args.config))
    try:
        if args.all:
            push.push_all()
        elif args.list:
            push.show_areas()
        elif args.area:
            push.push_area(args.area)
        else:
            push.push_quest()
    except PushStop as e:
        logger.warning(f'推图停下: {e}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
