"""
剧情闯关类小游戏（联动活动「关于我转生变成冒险者这档事」）：关卡地图 → 进入 → 对话 → 自动战斗 → 对话 → 领奖。

用法（停在关卡地图或关卡里任意一步都可以开始）：
    .venv/bin/python -m dev_tools.minigames.story [最长秒数，默认 540]

一个难度打完（地图上没有红点）就停下；切到另一个难度后再运行一次。
遇到失败、认不出的画面也停下，截图在 log/minigames/s.png。
首次在新活动上用之前，先手动打开一关看确认框，进入要消耗体力或道具的话先问用户。
"""
import sys
import time

from dev_tools.minigames.common import Device, find_image, find_text, log, ocr


def is_dialog(image):
    """底部白色对话框加一个向下的小三角"""
    box = image[1060:1150, 100:620]
    triangle = image[1245:1268, 345:375]
    return box.std() < 6 and box.mean() > 200 and (triangle.mean(axis=2) < 80).sum() > 40


def run(device, budget):
    start = idle = time.time()
    entered = no_badge = 0
    while time.time() - start < budget:
        image = device.shot()
        if is_dialog(image):
            device.tap(360, 1150, wait=0.8)
            idle = time.time()
            continue
        items = ocr(image)
        if find_text(items, '失败') or find_text(items, '战败'):
            log('战斗失败')
            break
        if pos := find_text(items, '开始战斗'):
            log('开始战斗')
            device.tap(*pos, wait=8)
        elif pos := find_text(items, '进入', exact=True):
            log('进入关卡', [t for t, _, _ in items][:3])
            device.tap(*pos, wait=5)
        # 奖励弹窗的标题偶尔认不出，这时靠奖励名，但只认盖在关卡地图上的：抽奖页上也有「转盘抽奖券」，不能在那里点
        elif find_text(items, '获得奖励') or (find_text(items, '转盘抽奖券')
                                            and find_text(items, '普通') and find_text(items, '困难')):
            log('领奖', [t for t, _, y in items if 560 < y < 700])
            device.tap(360, 975, wait=3)
        elif find_text(items, '普通') and find_text(items, '困难'):
            score, x, y = find_image(image[80:1100], 'badge_stage')
            if score < 0.75:
                no_badge += 1
                if no_badge < 4:
                    time.sleep(3)
                    continue
                log('地图上没有红点了：这个难度打完，或要换难度 / 滑动地图')
                break
            no_badge = 0
            entered += 1
            if entered > 40:
                log('进了 40 次关卡，停下检查')
                break
            # 关卡图标在红点左下方
            bx, by = x + 10, y + 90
            log('点红点关卡', bx - 90, by + 75)
            device.tap(bx - 90, by + 75, wait=3)
        else:
            if time.time() - idle > 75:
                log('认不出的画面', [t for t, _, _ in items])
                break
            time.sleep(2)
            continue
        idle = time.time()
    log('结束，截图', device.save())


if __name__ == '__main__':
    run(Device(), float(sys.argv[1]) if len(sys.argv) > 1 else 540)
