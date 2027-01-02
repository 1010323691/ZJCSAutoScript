import datetime
import re
import time

from module.base.timer import Timer
from module.guild.assets import RAID_START
from module.logger import logger
from module.note.assets import *
from module.ocr.ocr import ocr_single_line
from module.ui.assets import BATTLE_RESULT_CLOSE, BATTLE_ROUND
from module.ui.page import page_arena
from module.ui.ui import UI

# 能认出的购买数量
QTY_BUTTONS = {1: ARENA_QTY_1, 3: ARENA_QTY_3}
# 竞技场每周一重置。用户 12-29：周一结算后用手上的券冲排名（不买券），其他日子照旧
RESET_WEEKDAY = 0
# 4 个对手卡片：中心横坐标、交叉剑按钮（左起，排名从高到低）
CARD_X = (98, 273, 447, 622)
FIGHT_BUTTONS = (ARENA_FIGHT_1, ARENA_FIGHT_2, ARENA_FIGHT_3, ARENA_FIGHT_4)
CARD_POWER_Y = (795, 826)
OWN_POWER_AREA = (335, 1022, 440, 1054)
TICKET_AREA = (505, 40, 562, 68)
REFRESH_AREA = (585, 524, 668, 555)
POWER_RE = re.compile(r'(\d+(?:\.\d+)?)([万亿])')
REMIND_CLOSED = '竞技场打不开（点了没弹窗，可能是每周重置），脚本今天跳过了，要你手动看一下'


class ArenaClosed(Exception):
    """点「+」或对手都不弹窗：竞技场打不开（11-08 周日 23:11、11-09 周一 18:35 都是这样）"""
    pass


def parse_power(text):
    """'5.25万' -> 52500，'8.1亿' -> 810000000。亿没有小数点却 ≥ 100 的是漏认了小数点，返回 None"""
    res = POWER_RE.search(text.replace(' ', ''))
    if not res:
        return None
    number, unit = res.groups()
    value = float(number)
    if unit == '亿' and '.' not in number and value >= 100:
        return None
    return value * (10 ** 8 if unit == '亿' else 10 ** 4)


def choose_target(own, powers, refresh):
    """
    用户 12-29：只打第 1、2 个里战力比自己低的；打不过就刷新；刷新用完打第 3、4 个里低的；
    还没有就打战力最低的。认不出的战力当作打不过。

    Returns:
        int: 对手下标 0～3；'refresh' 表示去刷新；None 表示一个战力都认不出
    """
    def weaker(i):
        return powers[i] is not None and powers[i] < own

    for i in (0, 1):
        if weaker(i):
            return i
    if refresh > 0:
        return 'refresh'
    for i in (2, 3):
        if weaker(i):
            return i
    known = [i for i in range(len(powers)) if powers[i] is not None]
    return min(known, key=lambda i: powers[i]) if known else None


class Arena(UI):
    # 本次进竞技场时处理过结算弹窗
    settled = False

    def ui_additional(self):
        """每周结算：「开启挑战」顺带领上期排名奖励，接着可能弹赛季限定奖励说明"""
        if self.appear(ARENA_SETTLE, offset=(20, 20), interval=3):
            logger.info('竞技场结算，开启挑战')
            self.settled = True
            self.device.click(ARENA_SETTLE)
            return True
        if self.appear(ARENA_SEASON, offset=(20, 20), interval=3):
            self.device.click(ARENA_SEASON)
            return True
        return super().ui_additional()

    def clear_popups(self, seconds=3):
        """连续 seconds 秒没有弹窗才算清干净（结算后奖励框、赛季说明是一个接一个弹的）"""
        quiet = Timer(seconds).start()
        timeout = Timer(30).start()
        while not quiet.reached() and not timeout.reached():
            self.device.screenshot()
            if self.ui_additional():
                quiet.reset()
                continue
            time.sleep(0.5)

    def push_day(self):
        return self.config.next_server_update().isoformat(timespec='seconds')

    def read_number(self, area, pattern):
        res = re.search(pattern, ocr_single_line(self.device.image, area).replace(' ', ''))
        return int(res.group(1)) if res else None

    def read_power(self, area):
        return parse_power(ocr_single_line(self.device.image, area))

    def refresh(self, count):
        """点刷新，直到剩余次数变了"""
        logger.info(f'刷新对手（剩 {count} 次）')
        if not self.click_until(ARENA_REFRESH,
                                lambda: self.read_number(REFRESH_AREA, r'(\d)/5') not in (None, count),
                                raise_error=False):
            return False
        time.sleep(1.5)
        return True

    def challenge(self, button):
        """
        点对手 → 确认框点「碾压」或「挑战」→ 等结算页 → 点空白关闭。
        「碾压」直接出结算页；战力接近的对手是「挑战」，要在准备页点「开始战斗」（不点会超时退出、不扣券），
        战斗中点跳过直接结算（12-29）
        """
        self.device.click(button)
        if not self.wait_until_appear(ARENA_CHALLENGE_DIALOG, offset=(10, 10), timeout=6):
            raise ArenaClosed
        # 确认框有弹出动画，太早点会不生效；只在确认框还在时才重点，避免点到结算页的空白处把它关掉
        time.sleep(0.6)
        self.device.click(ARENA_CHALLENGE_CONFIRM)
        timer = Timer(3).start()
        timeout = Timer(180).start()
        skip = Timer(3)
        while 1:
            self.device.stuck_record_clear()
            self.device.screenshot()
            if self.appear(BATTLE_RESULT_CLOSE, offset=(20, 20)):
                break
            if timeout.reached():
                logger.warning('挑战后没有等到结算页（挑战券可能用完了）')
                return False
            if self.appear(RAID_START, offset=(20, 20)):
                if timer.reached():
                    self.device.click(RAID_START)
                    timer.reset()
                continue
            if self.appear(BATTLE_ROUND, offset=(90, 10)) and skip.reached():
                self.device.click(ARENA_SKIP)
                skip.reset()
                continue
            if timer.reached() and self.appear(ARENA_CHALLENGE_DIALOG, offset=(10, 10)):
                self.device.click(ARENA_CHALLENGE_CONFIRM)
                timer.reset()
        self.ui_click(BATTLE_RESULT_CLOSE, check_button=PAGE_ARENA, offset=(10, 10), timeout=10,
                      skip_first_screenshot=True)
        return True

    def push(self):
        """冲排名：把手上的挑战券打完。返回是否打完了"""
        logger.info('竞技场冲排名')
        # 券上限 20 张，多留几次给刷新
        for _ in range(40):
            self.clear_popups(seconds=1.5)
            self.device.screenshot()
            tickets = self.read_number(TICKET_AREA, r'(\d+)/')
            own = self.read_power(OWN_POWER_AREA)
            if tickets is None or own is None:
                logger.warning(f'认不出挑战券（{tickets}）或自己的战力（{own}），停止')
                self.device.save_screenshots()
                return False
            if tickets == 0:
                logger.info('挑战券打完了')
                return True
            powers = [self.read_power((x - 75, CARD_POWER_Y[0], x + 75, CARD_POWER_Y[1])) for x in CARD_X]
            count = self.read_number(REFRESH_AREA, r'(\d)/5')
            logger.info(f'挑战券 {tickets}，自己 {own:.0f}，对手 {powers}，刷新 {count}')
            target = choose_target(own, powers, count or 0)
            if target == 'refresh':
                if not self.refresh(count):
                    logger.warning('点了刷新没有反应，停止')
                    return False
                continue
            if target is None:
                logger.warning('一个对手的战力都认不出，停止')
                self.device.save_screenshots()
                return False
            logger.info(f'挑战第 {target + 1} 个对手')
            if not self.challenge(FIGHT_BUTTONS[target]):
                return False
        logger.warning('挑战次数超过上限还没打完，停止')
        return False

    def cancel_buy(self):
        """购买框没关掉就去点挑战，挑战会被挡住；框还在就再点取消"""
        self.click_until(ARENA_BUY_CANCEL, self.gone(ARENA_BUY_DIALOG, offset=(10, 10)), skip_first_screenshot=True)

    def buy_tickets(self, count):
        """买 count 张挑战券。核对数量显示正好是 count 才点购买"""
        if count <= 0:
            return True
        if count not in QTY_BUTTONS:
            logger.warning(f'还没有购买数量 {count} 的识别素材，不买票（目前支持 {sorted(QTY_BUTTONS)}）')
            return False
        self.device.click(ARENA_TICKET_PLUS)
        if not self.wait_until_appear(ARENA_BUY_DIALOG, offset=(10, 10), timeout=6):
            raise ArenaClosed
        time.sleep(0.5)
        self.device.screenshot()
        current = [n for n, button in QTY_BUTTONS.items() if self.appear(button, offset=(3, 3), similarity=0.9)]
        if not current:
            logger.warning('认不出当前购买数量，取消')
            self.cancel_buy()
            return False
        for _ in range(count - current[0]):
            self.device.click(ARENA_BUY_PLUS)
            time.sleep(0.4)
        time.sleep(0.4)
        self.device.screenshot()
        if not self.appear(QTY_BUTTONS[count], offset=(3, 3), similarity=0.9):
            logger.warning(f'购买数量不是 {count}，取消')
            self.cancel_buy()
            return False
        logger.info(f'购买 {count} 张挑战券')
        self.device.click(ARENA_BUY_CONFIRM)
        # 买票没有奖励弹窗（11-11 日志），万一有就关掉
        self.wait_reward_popup(page_arena, timeout=5, expected=False)
        return self.wait_until_appear(PAGE_ARENA, offset=(10, 10), timeout=10)

    def challenge_last(self):
        """挑战选择对手里的最后一个"""
        return self.challenge(ARENA_LAST_CHALLENGE)

    def run(self):
        logger.hr('Arena', level=2)
        record = self.config.state.setdefault('Arena', {})
        try:
            self.ui_ensure(page_arena)
            self.clear_popups()
            # 结算过（含周一）的这一天冲排名，记下来，中断重试后接着冲
            # 周几按服务器日算（8:00 刷新），刷新前的周一凌晨还没结算
            server_tz = datetime.timezone(datetime.timedelta(hours=float(self.config.Scheduler_ServerTimezone)))
            server_day = (self.config.next_server_update() - datetime.timedelta(days=1)).astimezone(server_tz)
            if self.settled or server_day.weekday() == RESET_WEEKDAY:
                record['PushDay'] = self.push_day()
                self.config.save_state()
            if record.get('PushDay') == self.push_day():
                return self.push()
            self.buy_tickets(self.config.Arena_BuyTickets)
            for count in range(1, self.config.Arena_Challenges + 1):
                logger.info(f'竞技场挑战第 {count} 次')
                if not self.challenge_last():
                    break
        except ArenaClosed:
            # 用户 11-12：打不开就跳过，不算失败（重试也打不开，连续失败还会停机），跑完提醒手动处理。
            # 截图留在 log/error 里，方便以后看清是什么画面
            self.device.save_screenshots()
            self.config.remind(REMIND_CLOSED)
        return True
