import datetime
import time

from module.base.timer import Timer
from module.logger import logger
from module.note.assets import *
from module.ui.assets import BATTLE_RESULT_CLOSE
from module.ui.page import page_arena
from module.ui.ui import UI

# 能认出的购买数量
QTY_BUTTONS = {1: ARENA_QTY_1, 3: ARENA_QTY_3}
# 用户 11-12：竞技场每周一重置，要手动操作一次，脚本周一不进竞技场，跑完提醒
RESET_WEEKDAY = 0
REMIND_MONDAY = '竞技场每周一重置，要你手动进竞技场操作一次，脚本今天跳过了'
REMIND_CLOSED = '竞技场打不开（点了没弹窗，可能是每周重置），脚本今天跳过了，要你手动看一下'


class ArenaClosed(Exception):
    """点「+」或对手都不弹窗：竞技场打不开（11-08 周日 23:11、11-09 周一 18:35 都是这样）"""
    pass


class Arena(UI):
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
        """挑战选择对手里的最后一个：确认框点挑战 → 扫荡直接出结算页 → 点空白关闭"""
        self.device.click(ARENA_LAST_CHALLENGE)
        if not self.wait_until_appear(ARENA_CHALLENGE_DIALOG, offset=(10, 10), timeout=6):
            raise ArenaClosed
        # 确认框有弹出动画，太早点会不生效；只在确认框还在时才重点，避免点到结算页的空白处把它关掉
        time.sleep(0.6)
        self.device.click(ARENA_CHALLENGE_CONFIRM)
        timer = Timer(3).start()
        timeout = Timer(30).start()
        while 1:
            self.device.screenshot()
            if self.appear(BATTLE_RESULT_CLOSE, offset=(20, 20)):
                break
            if timeout.reached():
                logger.warning('挑战后没有等到结算页（挑战券可能用完了）')
                return False
            if timer.reached() and self.appear(ARENA_CHALLENGE_DIALOG, offset=(10, 10)):
                self.device.click(ARENA_CHALLENGE_CONFIRM)
                timer.reset()
        self.ui_click(BATTLE_RESULT_CLOSE, check_button=PAGE_ARENA, offset=(10, 10), timeout=10,
                      skip_first_screenshot=True)
        return True

    def run(self):
        logger.hr('Arena', level=2)
        if datetime.datetime.now().weekday() == RESET_WEEKDAY:
            logger.info('今天周一，竞技场重置要手动操作，跳过')
            self.config.remind(REMIND_MONDAY)
            return True
        self.ui_ensure(page_arena)
        try:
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
