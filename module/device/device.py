import datetime
import os
import time
from collections import deque

from module.base.timer import Timer
from module.base.utils import save_image
from module.device.control import Control
from module.device.screenshot import Screenshot
from module.exception import GameNotRunningError, GameStuckError, GameTooManyClickError, ScriptError
from module.handler.assets import INVITE_REFUSE, TEAM_FLAG
from module.logger import LOG_DIR, logger
from module.shop.assets import TEAM_INVITE, TEAM_INVITE_2
from module.ui.assets import BACK_ARROW, GIFT_POPUP_CLOSE, GIFT_POPUP_FOOTER, GIFT_POPUP_TIMER

# 组队邀请横幅只出现在屏幕左下这一片；在这里找「拒绝」
INVITE_SEARCH = (200, 600, 460, 1150)
# 队员头像下面的小旗只在最左边，上下位置随人数变
TEAM_SEARCH = (20, 180, 110, 800)


class Device(Screenshot, Control):
    """
    设备 = 截图 + 点击，截图时顺手关掉付费礼包弹窗，再加两道保险：
    - 卡死检测：一段时间内只截图、没有点击，抛 GameStuckError
    - 连点检测：最近 15 次点击里同一个按钮占 12 次，抛 GameTooManyClickError
    """
    stuck_timer = Timer(60, count=60).start()
    stuck_timer_long = Timer(300, count=300).start()
    stuck_long_wait = False

    def __init__(self, config):
        super().__init__(config)
        self.click_record = deque(maxlen=15)

    def screenshot(self):
        self.stuck_record_check()
        image = super().screenshot()
        # 付费礼包弹窗任何操作之后都可能弹出，挡住页面，在这里统一关掉，各任务不用管
        for _ in range(3):
            if not self.gift_popup_appear(image):
                break
            logger.info('关闭付费礼包弹窗')
            super().click(GIFT_POPUP_CLOSE)
            time.sleep(1.5)
            image = super().screenshot()
        image = self.refuse_invite(image)
        if TEAM_FLAG.match_region(image, TEAM_SEARCH, similarity=0.8) > 0.8:
            image = self.leave_team()
        else:
            self.leave_failed = 0
        return image

    # ---------- 组队 ----------
    leave_failed = 0

    def leave_team(self):
        """
        进了别人的队伍会被队长带着走，任务全乱。退队方法（用户 12-28）：按左下返回，再点「确定」，退队回城。
        12-28 挖矿的点击落在邀请横幅的「同意」上进过一次队。
        """
        from module.ocr.ocr import ocr_lines
        if self.leave_failed >= 3:
            # 重启游戏能脱离队伍（12-28），交给出错处理去重启
            logger.warning('在别人的队伍里，退不出来，重启游戏')
            self.leave_failed = 0
            raise GameStuckError
        logger.warning('进了别人的队伍，按左下返回退队')
        self.save_team_screenshot('in')
        Control.click(self, BACK_ARROW)
        time.sleep(1.5)
        image = Screenshot.screenshot(self)
        ok = [(x, y) for x, y, text, _ in ocr_lines(image, (0, 300, 720, 1100)) if text == '确定']
        if ok:
            self.save_team_screenshot('confirm')
            self.adb_shell(f'input tap {ok[0][0]} {ok[0][1]}')
            time.sleep(5)
        else:
            logger.warning('按了返回没看到「确定」')
        self.leave_failed += 1
        self.stuck_record_clear()
        return Screenshot.screenshot(self)

    def save_team_screenshot(self, name):
        """退队过程的截图，留给知识库当依据"""
        os.makedirs(os.path.join(LOG_DIR, 'team'), exist_ok=True)
        save_image(self.image, os.path.join(LOG_DIR, 'team', f'{datetime.datetime.now():%m%d_%H%M%S}_{name}.png'))

    # ---------- 组队邀请 ----------
    @staticmethod
    def invite_area(image):
        """别人发来的组队邀请横幅占的范围，没有返回 None。「同意」「查看」点了就进队，整条横幅都不能点"""
        for found, button in (
                (lambda: INVITE_REFUSE.match_region(image, INVITE_SEARCH, similarity=0.8) > 0.8, INVITE_REFUSE),
                (lambda: TEAM_INVITE.match(image, offset=(20, 20)), TEAM_INVITE),
                (lambda: TEAM_INVITE_2.match(image, offset=(20, 40)), TEAM_INVITE_2)):
            if found():
                y = (button.button[1] + button.button[3]) // 2
                return 0, y - 85, 480, y + 60
        return None

    def refuse_invite(self, image):
        """认出邀请横幅就点「拒绝」（用户 12-28）。返回点过之后的新截图；没有横幅原样返回"""
        for _ in range(3):
            if not INVITE_REFUSE.match_region(image, INVITE_SEARCH, similarity=0.8) > 0.8:
                break
            logger.info('拒绝组队邀请')
            # 只点认出来的「拒绝」按钮中间，右边的「同意」「查看」隔着约 30 像素
            x1, y1, x2, y2 = INVITE_REFUSE.button
            self.adb_shell(f'input tap {(x1 + x2) // 2} {(y1 + y2) // 2}')
            time.sleep(1)
            image = Screenshot.screenshot(self)
        return image

    def clear_invite(self, rect, timeout=60):
        """
        要点的地方 rect (x1, y1, x2, y2) 可能被组队邀请横幅盖住时，先截一张新图看；有横幅就点「拒绝」，
        横幅没走之前不点 rect。
        """
        x1, y1, x2, y2 = rect
        if x1 > 480 or y2 < 550 or y1 > 1200:
            return
        timer = Timer(timeout).start()
        while 1:
            banner = self.invite_area(self.refuse_invite(Screenshot.screenshot(self)))
            if banner is None or x1 > banner[2] or y2 < banner[1] or y1 > banner[3]:
                return
            if timer.reached():
                logger.warning(f'组队邀请 {timeout} 秒还没关掉')
                raise GameStuckError
            self.stuck_record_clear()
            time.sleep(2)

    @staticmethod
    def gift_popup_appear(image):
        return GIFT_POPUP_TIMER.match(image, offset=(30, 150)) and GIFT_POPUP_FOOTER.match(image, offset=(30, 150))

    # ---------- 卡死检测 ----------
    def stuck_record_clear(self):
        self.stuck_timer.reset()
        self.stuck_timer_long.reset()

    def stuck_record_check(self):
        timer = self.stuck_timer_long if self.stuck_long_wait else self.stuck_timer
        if timer.reached():
            logger.warning(f'等待超过 {timer.limit} 秒没有任何进展')
            if not self.app_is_running():
                raise GameNotRunningError
            raise GameStuckError

    def long_wait(self, enable=True):
        """匹配、战斗等需要长时间等待时打开，把卡死判定放宽到 5 分钟"""
        self.stuck_long_wait = enable
        self.stuck_record_clear()

    # ---------- 连点检测 ----------
    def click_record_check(self):
        names = [str(b) for b in self.click_record]
        for name in set(names):
            if names.count(name) >= 12:
                logger.warning(f'按钮 {name} 被连续点击太多次: {names}')
                self.click_record.clear()
                raise GameTooManyClickError(name)

    def click(self, button):
        self.click_record_check()
        self.clear_invite(button.button)
        super().click(button)
        self.click_record.append(str(button))
        self.stuck_record_clear()

    def swipe(self, p1, p2, duration=400, name='SWIPE'):
        super().swipe(p1, p2, duration=duration, name=name)
        self.stuck_record_clear()

    def drag_path(self, points, name='DRAG'):
        super().drag_path(points, name=name)
        self.stuck_record_clear()

    def screenshot_fast(self):
        """
        不等截图间隔、不查礼包弹窗的截图，给要连续采样的地方用（菲涅克的谜题·音符晶灯听旋律，音符最短 0.1 秒一个）。
        结果照样存进 image 和 screenshot_deque，出错时能存下来。
        """
        try:
            if self.config.Device_ScreenshotMethod == 'adb_png':
                image = self.screenshot_adb_png()
            else:
                image = self.screenshot_adb_raw()
        except ScriptError:
            raise
        except Exception as e:
            # adb 偶尔断一下：交给普通截图，它会重试、重连
            logger.warning(f'快速截图失败，改用普通截图: {e}')
            return self.screenshot()
        self.image = image
        self.screenshot_deque.append((time.time(), image))
        return image

    def back(self):
        super().back()
        self.click_record.append('BACK')
        self.stuck_record_clear()

    def save_screenshots(self):
        """
        把最近的截图存到 log/error/<时间>/，方便排查。任务出错时框架会调；任务自己跳过某一步、又想留下画面时也可以调

        Returns:
            str: 文件夹名
        """
        folder = os.path.join(LOG_DIR, 'error', datetime.datetime.now().strftime('%Y%m%d_%H%M%S'))
        for ts, image in self.screenshot_deque:
            name = datetime.datetime.fromtimestamp(ts).strftime('%H%M%S_%f')[:-3]
            save_image(image, os.path.join(folder, f'{name}.png'))
        logger.info(f'截图已保存: {folder}')
        return os.path.basename(folder)
