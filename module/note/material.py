import re
import time

from module.base.button import ClickArea
from module.base.timer import Timer
from module.exception import GamePageUnknownError
from module.logger import logger
from module.note.assets import *
from module.ocr.ocr import ocr_single_line
from module.ui.assets import BACK_ARROW
from module.ui.page import page_material
from module.ui.ui import UI

# 一键购买弹窗里四行（锤子、镐子、手套、铲子）的纵坐标，每行 112 像素
ROW_Y = [444, 556, 668, 780]
ROW_STEP = 112
PLUS = [ClickArea(f'MATERIAL_PLUS_{i + 1}', (574, y - 18, 610, y + 18)) for i, y in enumerate(ROW_Y)]
MINUS = [ClickArea(f'MATERIAL_MINUS_{i + 1}', (454, y - 18, 490, y + 18)) for i, y in enumerate(ROW_Y)]
# 弹窗会记住上次的组数；目前能认出的组数
COUNT_BUTTONS = {1: MATERIAL_COUNT_1, 4: MATERIAL_COUNT_4}
# 已有识别素材的总价；配置的预期花费不在这里就不买
COST_BUTTONS = {240: MATERIAL_COST_240, 1280: MATERIAL_COST_1280}
# 矿洞右上角的镐子数量，挖成一下少 1；出放大镜、矿石重新长出来时也一直显示。
# 以前看矿石血条（10-31）、开采按钮上数字的画面变化（12-25），都会把换矿的动画误算成挖了一次
MINE_PICK_REGION = (616, 38, 680, 70)


class MaterialRealm(UI):
    def cancel(self):
        # 弹窗还在就是这一下没点上，再点
        self.click_until(MATERIAL_CANCEL, self.gone(MATERIAL_DIALOG, offset=(10, 10)), skip_first_screenshot=True)
        self.wait_until_appear(PAGE_MATERIAL, offset=(10, 10), timeout=5)

    def buy(self):
        """一键购买：四种工具按配置调组数，总价等于预期花费才购买"""
        buy_count = str(self.config.MaterialRealm_BuyCount)
        if not re.fullmatch(r'[1-9]{4}', buy_count):
            logger.warning(f'组数配置 {buy_count} 不是 4 位 1~9 的数字，不购买')
            return False
        counts = [int(c) for c in buy_count]
        cost = int(self.config.MaterialRealm_ExpectedCost)
        cost_button = COST_BUTTONS.get(cost)
        if cost_button is None:
            logger.warning(f'还没有总价 {cost} 的识别素材，不购买（目前支持 {sorted(COST_BUTTONS)}）')
            return False

        self.ui_ensure(page_material)
        self.device.click(MATERIAL_ONEKEY)
        if not self.wait_until_appear(MATERIAL_DIALOG, offset=(10, 10), timeout=6):
            return False
        time.sleep(0.5)
        self.device.screenshot()
        # 弹窗会记住上次的组数，先认出每行当前是几组，再按差值点 + / -
        current = []
        for i in range(4):
            area = MATERIAL_COUNT_1.area
            area = (area[0], area[1] + ROW_STEP * i, area[2], area[3] + ROW_STEP * i)
            found = [n for n, button in COUNT_BUTTONS.items() if button.match_at(self.device.image, area)]
            if not found:
                logger.warning(f'认不出第 {i + 1} 行的组数，取消')
                self.cancel()
                return False
            current.append(found[0])
        logger.attr('MaterialCount', current)
        for i, n in enumerate(counts):
            diff = n - current[i]
            for _ in range(abs(diff)):
                self.device.click(PLUS[i] if diff > 0 else MINUS[i])
                time.sleep(0.3)
        time.sleep(0.5)
        self.device.screenshot()
        if not cost_button.match_at(self.device.image, cost_button.area, offset=5, similarity=0.95):
            logger.warning(f'总价不是 {cost} 钻石，取消，不购买')
            self.cancel()
            return False
        logger.info(f'组数 {buy_count}，总价 {cost} 钻石，购买')
        # 花钻石：弹窗还开着、总价还是这个数才补点；每下多等一会（5 秒），最多点 2 下，避免卡顿时买两次
        self.click_until(MATERIAL_BUY, lambda: self.reward_popup() or not self.appear(MATERIAL_DIALOG, offset=(10, 10)),
                         retry_wait=5, max_clicks=2, handle_popups=False, skip_first_screenshot=True,
                         abort=lambda: not cost_button.match_at(self.device.image, cost_button.area, offset=5,
                                                                similarity=0.95))
        # 买成后没有「获得奖励」弹窗、弹窗直接关掉（docs/02 3.9，11-01 日志），万一有就关掉
        self.wait_reward_popup(page_material, timeout=5, expected=False)
        if not self.wait_until_appear(PAGE_MATERIAL, offset=(10, 10), timeout=10):
            raise GamePageUnknownError
        return True

    def pick_count(self):
        """右上角的镐子数量，认不出返回 None"""
        text = ocr_single_line(self.device.image, MINE_PICK_REGION).strip()
        return int(text) if re.fullmatch(r'\d{1,6}', text) else None

    def mine_record(self):
        """今天（服务器日）已经挖了几次，记在 zjcs.state.json 的 MaterialRealm.Mined，失败重试时只补差的次数"""
        record = self.config.state.setdefault('MaterialRealm', {})
        day = self.config.next_server_update().isoformat(timespec='seconds')
        if record.get('MineDay') != day:
            record['MineDay'] = day
            record['Mined'] = 0
        return record

    def mine(self, times):
        """
        黄金矿洞今天一共开采 times 次（完成「探索 N 次素材秘境」类任务），次数按镐子实际少了几把算。
        「快捷开采」开着就先关掉；矿石挖碎后按钮变成放大镜，点掉它换下一块矿，不算次数（用户 12-25）。
        """
        record = self.mine_record()
        mined = record['Mined']
        times -= mined
        if times <= 0:
            return True
        if mined:
            logger.info(f'今天已经挖了 {mined} 次，再挖 {times} 次')

        def save(count):
            if record['Mined'] != mined + count:
                record['Mined'] = mined + count
                self.config.save_state()

        self.ui_ensure(page_material)
        if not self.ui_click(MATERIAL_GOLD_CAVE, check_button=MINE_CHECK, offset=(10, 10), retry_wait=3, timeout=10):
            return False
        time.sleep(1)
        start = None
        done = 0
        timer = Timer(30 + times * 6).start()
        while not timer.reached():
            self.device.screenshot()
            self.device.click_record.clear()
            if self.appear(MINE_LENS, offset=(10, 10), similarity=0.9):
                logger.info('点掉放大镜')
                self.device.click(MINE_LENS)
                time.sleep(1)
                continue
            if self.appear(QUICK_MINE_ON, offset=(10, 10), similarity=0.85):
                logger.info('「快捷开采」开着，先关掉')
                self.device.click(QUICK_MINE_ON)
                time.sleep(1)
                continue
            # 开关显示「关」时才是能挖的状态，其余是换矿的动画，接着等
            count = self.pick_count() if self.appear(QUICK_MINE_OFF, offset=(10, 10), similarity=0.85) else None
            if count is None:
                time.sleep(0.3)
                continue
            if start is None:
                # 起点认错了后面全对不上，隔一会儿再认一次，两次一样才用
                time.sleep(0.5)
                self.device.screenshot()
                if self.pick_count() != count:
                    continue
                start = count
            # 卡顿时补点的一下可能和上一下都生效，多挖一两次也算挖满
            if not 0 <= start - count <= times + 3:
                logger.warning(f'镐子数量认成 {count}，和开始的 {start} 对不上，重新认')
                time.sleep(0.3)
                continue
            done = start - count
            save(done)
            if done >= times:
                break
            if count == 0:
                logger.warning('镐子用完了')
                break
            self.device.click(MINE_BUTTON)
            # 数字有时晚一点才变，最多等 3 秒；没变说明这一下没生效，回到开头重新看画面再点
            for _ in range(10):
                time.sleep(0.3)
                self.device.screenshot()
                now = self.pick_count()
                if now == count - 1:
                    done = start - now
                    save(done)
                    break
            if done >= times:
                break
        if done < times:
            logger.warning(f'只开采了 {done}/{times} 次')
        else:
            logger.info(f'开采 {done}/{times} 次')
        self.ui_click(BACK_ARROW, check_button=PAGE_MATERIAL, offset=(10, 10), retry_wait=3)
        return done >= times

    def run(self):
        logger.hr('Material realm', level=2)
        self.buy()
        return self.mine(int(self.config.MaterialRealm_MineTimes))
