"""
活动小游戏脚本的公共部分：设备、截图、点击、OCR。设备和 adb 路径读项目配置 config/zjcs.yaml。

单独运行（AI 探索新界面时用）：
    .venv/bin/python -m dev_tools.minigames.common shot [名字]            截图到 log/minigames/<名字>.png
    .venv/bin/python -m dev_tools.minigames.common tap X Y                点一下，等 2 秒后截图到 log/minigames/s.png
    .venv/bin/python -m dev_tools.minigames.common swipe X1 Y1 X2 Y2 [毫秒]  滑动后截图
    .venv/bin/python -m dev_tools.minigames.common ocr                    打印当前画面的文字和中心坐标
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from module.config.config import ZjcsConfig
from module.device.connection import adb_devices, adb_path
from module.logger import ROOT as PROJECT_ROOT
from module.runtime import read_runtime

ROOT = Path(PROJECT_ROOT)
ASSETS = Path(__file__).resolve().parent / 'assets'
OUT = ROOT / 'log' / 'minigames'

_ocr = None


def log(*args):
    print(time.strftime('%H:%M:%S'), *args, flush=True)


class Device:
    def __init__(self, config_name='zjcs'):
        # 没有配置文件时 ZjcsConfig 会按默认值生成一份，默认序列号指向别的模拟器实例（跑着 ALAS）
        config_file = ROOT / 'config' / f'{config_name}.yaml'
        if not config_file.is_file():
            sys.exit(f'找不到 {config_file}，不用默认设备；请在配置过的项目目录里运行')
        config = ZjcsConfig(config_name)
        self.adb = adb_path(config.Device_AdbExecutable)
        self.serial = os.environ.get('ZJCS_SERIAL') or str(config.Device_Serial)
        # 日常任务正在执行时两边会抢着点屏幕
        runtime = read_runtime(config_name)
        if runtime.get('alive') and runtime.get('state') != 'waiting':
            sys.exit(f'调度进程正在执行任务（{runtime.get("state")} {runtime.get("task")}），等它跑完再清活动')
        if adb_devices(self.adb, self.serial).get(self.serial) != 'device':
            sys.exit(f'设备 {self.serial} 不在线')
        OUT.mkdir(parents=True, exist_ok=True)

    def command(self, *args):
        return [self.adb, '-s', self.serial, *map(str, args)]

    def run(self, *args):
        return subprocess.run(self.command(*args), capture_output=True, check=True, timeout=30).stdout

    def tap(self, x, y, wait=0.0):
        self.run('shell', 'input', 'tap', x, y)
        time.sleep(wait)

    def swipe(self, x1, y1, x2, y2, ms=500, wait=0.0):
        self.run('shell', 'input', 'swipe', x1, y1, x2, y2, ms)
        time.sleep(wait)

    def shot(self):
        """BGR 截图，720x1280"""
        data = self.run('exec-out', 'screencap', '-p')
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (1280, 720):
            sys.exit('截图失败或分辨率不是 720x1280')
        return image

    def save(self, name='s', image=None):
        file = OUT / f'{name}.png'
        cv2.imwrite(str(file), self.shot() if image is None else image)
        return file


def ocr(image):
    """[(文字, 中心x, 中心y)]"""
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    result, _ = _ocr(image)
    return [(text, int(sum(p[0] for p in box) / 4), int(sum(p[1] for p in box) / 4))
            for box, text, _score in result or []]


def find_text(items, key, exact=False):
    for text, x, y in items:
        if (text == key) if exact else (key in text):
            return x, y
    return None


def find_image(image, template_name):
    """返回 (分数, 左上角x, 左上角y)"""
    template = cv2.imread(str(ASSETS / f'{template_name}.png'))
    _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED))
    return float(score), loc[0], loc[1]


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    action, args = sys.argv[1], sys.argv[2:]
    device = Device()
    if action == 'shot':
        print(device.save(args[0] if args else 's'))
    elif action == 'tap':
        device.tap(*args[:2], wait=2)
        print(device.save())
    elif action == 'swipe':
        device.swipe(*args[:5], wait=1.5)
        print(device.save())
    elif action == 'ocr':
        for item in ocr(device.shot()):
            print(item)
    else:
        sys.exit(__doc__)
