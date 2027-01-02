import time

from module.activity.activity import MatchActivity
from module.base.button import ClickArea
from module.base.timer import Timer
from module.exception import GamePageUnknownError
from module.logger import logger
from module.note.assets import *
from module.ocr.ocr import ocr_lines
from module.ui.assets import BACK_ARROW
from module.ui.page import page_dungeon, page_dungeon_detail, page_home

# 底部难度页签从左到右。页签数随副本不同（1-02 实测：2、4、5 个），按文字现找
DIFFICULTIES = ('普通', '困难', '噩梦', '炼狱', '深渊')
TAB_BAR = (150, 1190, 705, 1248)
# 爬难度时同一难度连续这么多场没打出 S，就把它当最高难度，按平时规则领奖（用户 1-02：多刷几场再领 A）
CLIMB_LIMIT = 15


class DailyDungeon(MatchActivity):
    # 连续没领到奖的场数，到了 DailyDungeon_STries 就降级接受 A（用户 12-14）
    miss = 0
    # 当前难度上面还有带锁的难度：打出 S 也不领，退出去解锁下一难度。选难度时记进 state，
    # 中断后接着上次的结算页时读回来；None 是没有记录，不领
    climbing = None
    # 本次爬难度打出 S 的那个难度，打完再进还是它、下一难度仍带锁时记次数
    climbed = None
    climbed_times = 0
    climb_miss = 0
    # 推不上去、不再往上爬的难度
    stuck = None

    @property
    def accept_a(self):
        return self.miss >= self.config.DailyDungeon_STries

    def in_match_or_battle(self):
        """副本战斗的回合字样和结算页都和其他玩法不一样，单独认"""
        return super().in_match_or_battle() \
            or self.appear(DUNGEON_ROUND, offset=(30, 10)) \
            or self.appear(DUNGEON_RESULT, offset=(20, 20)) \
            or self.appear(DUNGEON_CLAIM_CONFIRM, offset=(10, 10)) \
            or self.appear(DUNGEON_EXIT_CONFIRM, offset=(10, 10))

    def read_tabs(self):
        """
        底部难度页签。

        Returns:
            list: [(难度名, 文字中心 x, 是否带锁)]，从左到右
        """
        tabs = []
        for x, _, text, _ in ocr_lines(self.device.image, TAB_BAR):
            for name in DIFFICULTIES:
                if name in text:
                    lock = DUNGEON_TAB_LOCK.match_region(self.device.image, (x + 10, 1182, x + 65, 1222))
                    tabs.append((name, x, lock > 0.85))
                    break
        return sorted(tabs, key=lambda t: t[1])

    def select_highest_difficulty(self):
        """
        从高到低点不带锁的页签，第一个底部没有「解锁条件未达成」的就是现在能打的最高难度。
        带锁的页签要前一难度打出 S 才能点开，点开后才看得到战力、等级够不够（用户 1-02：
        推到符合入场条件的最高难度之前不能领奖，直接退出）
        """
        self.device.screenshot()
        tabs = self.read_tabs()
        names = tuple(name for name, _, _ in tabs)
        if not names or names != DIFFICULTIES[:len(names)]:
            # 漏认页签会在低难度领奖
            logger.warning(f'难度页签认不全：{names}')
            raise GamePageUnknownError
        logger.info(f'难度页签：{[name + ("(锁)" if lock else "") for name, _, lock in tabs]}')
        for i in range(len(tabs) - 1, -1, -1):
            name, x, lock = tabs[i]
            if lock:
                continue
            self.device.click(ClickArea(f'DUNGEON_TAB_{i + 1}', (x - 30, 1200, x + 30, 1240)))
            time.sleep(1)
            self.device.screenshot()
            if not self.appear(DUNGEON_LOCKED, offset=(20, 10)):
                self.climbing = i + 1 < len(tabs) and tabs[i + 1][2] and name != self.stuck
                self.config.state.setdefault('DailyDungeon', {})['Climbing'] = self.climbing
                self.config.save_state()
                logger.info(f'能打的最高难度：{name}' + ('，下一难度带锁，打出 S 不领、退出解锁' if self.climbing else ''))
                return name
        return None

    def latest_card(self):
        """
        最新解锁的副本。副本列表从上到下按章节逐个解锁，很长，进来时停在最底部，屏幕上是最后 3 张：
        最后一章还没解锁时，最下面那张盖着「解锁条件」倒计时，最新的是它上面那张（中间）；
        最后一章也解锁了，最新的就是最下面那张（11-27 实测）。不按名字选，副本名没有意义（用户 11-27）
        """
        self.device.screenshot()
        # 进来时离真正的底部还有约 30px 能滑（11-27 实测），纵向偏移放宽到 40，两种位置都认得出
        if self.appear(DUNGEON_CARD_3_LOCKED, offset=(20, 40)):
            logger.info('最后一章还没解锁，最新的是中间那个副本')
            return DUNGEON_CARD_2
        logger.info('最后一章已解锁，最新的是最下面那个副本')
        return DUNGEON_CARD_3

    def enter_detail(self):
        """
        进最新解锁的副本，选能打的最高难度。最新副本连普通都进不去（等级、战力不够）就打上一个

        Returns:
            str: 难度名，进不去返回 None
        """
        self.ui_ensure(page_dungeon)
        # 列表有入场动画，等卡片停稳再判断最下面那张锁没锁
        time.sleep(1)
        card = self.latest_card()
        previous = DUNGEON_CARD_2 if card == DUNGEON_CARD_3 else DUNGEON_CARD_1
        for card in [card, previous]:
            self.ui_ensure(page_dungeon)
            time.sleep(1)
            if not self.ui_click(card, check_button=PAGE_DUNGEON_DETAIL, offset=(10, 10), timeout=10):
                logger.warning('这个副本点不进去，打上一个副本')
                continue
            name = self.select_highest_difficulty()
            if name:
                return name
            logger.warning('这个副本所有难度都进不去，打上一个副本')
        return None

    def buy_extra(self):
        """
        「每日领奖次数」旁的 + → 滑条加到 2 次 → 总价是 250 晨星（100 + 150）才买。
        每天限购 2 次，今天买过价格就不是 250，取消不买。

        Returns:
            bool: 是否买了
        """
        if not self.ui_click(DUNGEON_BUY_PLUS, check_button=DUNGEON_BUY_DIALOG, offset=(10, 10),
                             retry_wait=3, timeout=10):
            logger.warning('没有打开购买领奖次数的弹窗')
            return False
        # 弹窗有弹出动画
        time.sleep(0.5)
        self.device.click(DUNGEON_BUY_ADD)
        time.sleep(1)
        self.device.screenshot()
        if self.appear(DUNGEON_BUY_COST_250, offset=(10, 5), similarity=0.9):
            logger.info('花 250 晨星购买 2 次领奖次数')
            self.device.click(DUNGEON_BUY_CONFIRM)
            bought = True
        else:
            logger.warning('买 2 次的价格不是 250 晨星（今天可能已经买过），不买')
            self.device.click(DUNGEON_BUY_CANCEL)
            bought = False
        timer = Timer(10).start()
        while 1:
            self.device.screenshot()
            if self.appear(PAGE_DUNGEON_DETAIL, offset=(10, 10)) \
                    and not self.appear(DUNGEON_BUY_DIALOG, offset=(10, 10)):
                return bought
            if timer.reached():
                raise GamePageUnknownError
            if self.ui_additional():
                continue
            time.sleep(0.5)

    def leave_result(self, timeout=15):
        """
        结算页左下返回。没领奖时会弹「尚未领取日常副本奖励，是否要退出副本?」，点确定（11-02 实测）。
        返回后可能落在副本详情页（匹配页）、副本列表页，也可能回到家园（重新登录后弹出的结算页），都算离开，
        run() 会按当前页面接着进副本
        """
        timer = Timer(timeout).start()
        while 1:
            self.device.screenshot()
            if self.appear(PAGE_DUNGEON, offset=(10, 10)) or self.appear(PAGE_DUNGEON_DETAIL, offset=(10, 10)) \
                    or self.ui_page_appear(page_home):
                return True
            if timer.reached():
                logger.warning('结算页返回后没有回到副本页或家园')
                return False
            # 确认框盖住结算页（背景变模糊，认不出结算页），先认它
            if self.appear(DUNGEON_EXIT_CONFIRM, offset=(10, 10), interval=2):
                logger.info('确认不领奖退出副本')
                # 确认框有弹出动画
                time.sleep(0.5)
                self.device.click(DUNGEON_EXIT_CONFIRM)
                continue
            if self.appear(DUNGEON_RESULT, offset=(20, 20), interval=3):
                self.device.click(BACK_ARROW)
                continue
            time.sleep(0.5)

    def handle_result(self):
        """
        结算页：S 评级才点「领取奖励」→ 确认消耗 1 次领奖次数；不是 S 就不领直接返回。
        连续 DailyDungeon_STries 场没打出 S 后，A 也领，之后一直接受 A（用户 12-14：副本太难，反复刷 S 太慢）。

        Returns:
            bool: 是否领了（之前领过的也算），None 表示出错
        """
        self.device.screenshot()
        # 上次点了「领取奖励」还没确认就中断了：确认框开着，背景变暗认不出评级，点领取前已经确认过是 S
        confirming = self.appear(DUNGEON_CLAIM_CONFIRM, offset=(10, 10))
        # 上次已经决定不领、点了返回，退出确认框还开着：接着退出
        if self.appear(DUNGEON_EXIT_CONFIRM, offset=(10, 10)):
            logger.info('评级不是 S，不领奖，确认退出副本')
            return False if self.leave_result() else None
        if confirming:
            rating = '已确认'
        elif self.climbing is not False:
            # 还没推到最高难度（或接着上次的结算页、不知道打的哪个难度）：不领奖，直接退出（用户 1-02）
            if self.climbing and self.appear(DUNGEON_RATING_S, offset=(20, 20)):
                logger.info('S 评级，还没到最高难度，不领奖，退出解锁下一难度')
                self.climbed_times += 1
                self.climb_miss = 0
            else:
                self.climb_miss += 1
                logger.info('还没到最高难度或不知道打的哪个难度，不领奖，返回')
            return False if self.leave_result() else None
        elif self.appear(DUNGEON_RATING_S, offset=(20, 20)):
            rating = 'S'
        elif self.accept_a and self.appear(DUNGEON_RATING_A, offset=(20, 20)):
            rating = 'A'
        else:
            need = 'A 以上' if self.accept_a else 'S'
            self.miss += 1
            logger.info(f'评级不到 {need}，不领奖，返回重新匹配（连续 {self.miss} 场没领）')
            if self.miss == self.config.DailyDungeon_STries:
                logger.info('之后 A 评级也领奖')
            return False if self.leave_result() else None
        if confirming or self.appear(DUNGEON_CLAIM, offset=(10, 10)):
            logger.info(f'{rating} 评级，领取奖励')
            timer = Timer(15).start()
            while 1:
                self.device.screenshot()
                if timer.reached():
                    raise GamePageUnknownError
                if self.appear(DUNGEON_CLAIM_CONFIRM, offset=(10, 10), interval=2):
                    # 确认框有弹出动画
                    time.sleep(0.5)
                    self.device.click(DUNGEON_CLAIM_CONFIRM)
                    continue
                if self.appear(DUNGEON_CLAIM, offset=(10, 10), interval=3):
                    self.device.click(DUNGEON_CLAIM)
                    continue
                # 领完按钮变成灰色「已领取」。不能用「黄色按钮不见了」判断：确认框弹出前那一帧黄色按钮也认不出（10-30 实测）
                if self.appear(DUNGEON_CLAIMED, offset=(10, 10)):
                    break
                time.sleep(0.5)
        else:
            logger.info(f'{rating} 评级，奖励已经领过')
        self.device.click_record.clear()
        return True if self.leave_result() else None

    def fight(self):
        """匹配打一场并处理结算页，返回值同 handle_result"""
        self.device.screenshot()
        if not self.appear(DUNGEON_CLAIM_CONFIRM, offset=(10, 10)) and not self.appear(DUNGEON_EXIT_CONFIRM, offset=(10, 10)) \
                and not self.match_battle(page_dungeon_detail, result_check=DUNGEON_RESULT):
            return None
        return self.handle_result()

    def run(self):
        """
        进最新解锁的副本 → 选能打的最高难度 → 买 2 次领奖次数（可选）→ 匹配战斗：
        S 评级才领奖，不是 S 不领、重新匹配，不限场数，直到「今日领奖次数已耗尽」（用户 11-02：一直刷 S 直到次数用完）。
        连续 DailyDungeon_STries 场没 S 后降级接受 A，这一轮后面都接受 A（用户 12-14）
        """
        logger.hr('Daily dungeon', level=2)
        self.device.screenshot()
        self.climbing = self.config.state.get('DailyDungeon', {}).get('Climbing')
        self.climbed, self.climbed_times, self.climb_miss, self.stuck = None, 0, 0, None
        if self.in_match_or_battle():
            # 上次中断时还在战斗或结算页（匹配制，中途退出会坑队友），先把这一场处理完
            logger.info('正在战斗或结算中，先处理完这一场')
            if self.fight() is None:
                return False
        name = self.enter_detail()
        if not name:
            return False
        buy = self.config.DailyDungeon_BuyExtra
        count = 0
        while 1:
            count += 1
            self.device.screenshot()
            # 爬难度时每场都重进，看下一难度解锁没有
            if count > 1 and self.climbing is not False or not self.appear(PAGE_DUNGEON_DETAIL, offset=(10, 10)):
                name = self.enter_detail()
                if not name:
                    return False
            if self.climbing:
                if name != self.climbed:
                    self.climbed, self.climbed_times, self.climb_miss = name, 0, 0
                elif self.climbed_times >= 2:
                    # 重试也一样，不算失败，跑完提醒手动处理
                    self.config.remind(f'日常副本{name}打出 2 次 S，下一难度还带锁，没有领奖，要你手动看一下')
                    return True
                elif self.climb_miss >= CLIMB_LIMIT:
                    logger.warning(f'{name} 连续 {self.climb_miss} 场没打出 S，推不上去，当最高难度领奖')
                    self.stuck, self.climbing = name, False
                    self.config.state.setdefault('DailyDungeon', {})['Climbing'] = False
                    self.config.save_state()
                    # 这些场次算进降级 A 的计数
                    self.miss = max(self.miss, self.climb_miss)
            if self.climbing is False and buy:
                # 推到最高难度才买次数
                buy = False
                self.buy_extra()
            self.device.screenshot()
            if self.appear(DUNGEON_EXHAUSTED, offset=(20, 10)):
                logger.info('今日领奖次数已耗尽')
                return True
            logger.info(f'日常副本第 {count} 场')
            if self.fight() is None:
                return False
