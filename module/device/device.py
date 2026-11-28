import datetime
import os
import time
from collections import deque

from module.base.timer import Timer
from module.base.utils import save_image
from module.device.control import Control
from module.device.screenshot import Screenshot
from module.exception import GameNotRunningError, GameStuckError, GameTooManyClickError, ScriptError
from module.logger import LOG_DIR, logger
from module.ui.assets import GIFT_POPUP_CLOSE, GIFT_POPUP_FOOTER, GIFT_POPUP_TIMER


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
        return image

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
