"""
实时动作类小游戏的底层：60 帧画面流 + 常驻触控。「截图 → 判断 → input tap」一轮要半秒以上，打不了动作游戏。

画面：设备上 screenrecord 输出 H.264，本机 ffmpeg 解码成 360x640 的 BGR 帧（坐标是实际屏幕的一半）。
      单次录屏最长 180 秒。静止画面没有新帧。
触控：MaaTouch（https://github.com/MaaAssistantArknights/MaaTouch），按下到画面上看到反应约 0.1 秒，
      按压短于 30ms 会被游戏忽略。坐标是实际屏幕的 720x1280。
"""
import glob
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from dev_tools.minigames.common import OUT, ROOT

W, H = 360, 640
REMOTE_MAATOUCH = '/data/local/tmp/zjcs_maatouch'


def find_ffmpeg():
    path = shutil.which('ffmpeg') or str(Path.home() / '.local' / 'bin' / 'ffmpeg')
    if not os.path.exists(path):
        raise SystemExit('需要 ffmpeg')
    return path


def find_maatouch():
    candidates = [os.environ.get('ZJCS_MAATOUCH'), str(OUT / 'maatouch')]
    for base in (Path.home() / 'Projects', ROOT.parent):
        candidates += sorted(glob.glob(str(base / 'AzurLaneAutoScript*' / 'bin' / 'MaaTouch' / 'maatouch')))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise SystemExit('找不到 MaaTouch。ALAS 的 bin/MaaTouch/maatouch 就是它；'
                     '放到 log/minigames/maatouch，或用环境变量 ZJCS_MAATOUCH 指定路径')


class Stream:
    def __init__(self, device):
        self.record = subprocess.Popen(
            device.command('exec-out', f'screenrecord --output-format=h264 --size {W}x{H} '
                                       f'--bit-rate 6000000 --time-limit 180 -'),
            stdout=subprocess.PIPE)
        # 这组参数是试出来的：加 -fflags nobuffer 或把 probesize 设得很小，一帧都解不出来
        self.decode = subprocess.Popen(
            [find_ffmpeg(), '-loglevel', 'error', '-fpsprobesize', '0', '-analyzeduration', '0',
             '-probesize', '60000', '-flags', 'low_delay', '-threads', '1', '-f', 'h264', '-i', 'pipe:0',
             '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'bgr24', 'pipe:1'],
            stdin=self.record.stdout, stdout=subprocess.PIPE, bufsize=0)
        self.frame, self.count, self.time, self.alive = None, 0, 0.0, True
        self.condition = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        size = W * H * 3
        while self.alive:
            buffer = bytearray(size)
            view, got = memoryview(buffer), 0
            while got < size:
                n = self.decode.stdout.readinto(view[got:])
                if not n:
                    self.alive = False
                    break
                got += n
            if got < size:
                break
            with self.condition:
                self.frame = np.frombuffer(buffer, np.uint8).reshape(H, W, 3)
                self.count += 1
                self.time = time.time()
                self.condition.notify_all()
        with self.condition:
            self.condition.notify_all()

    def next(self, last, timeout=1.0):
        """等比第 last 帧新的画面，返回 (帧, 序号, 收到时间)"""
        with self.condition:
            self.condition.wait_for(lambda: self.count > last or not self.alive, timeout)
            return self.frame, self.count, self.time

    def close(self):
        self.alive = False
        self.decode.kill()
        self.record.kill()


class Touch:
    def __init__(self, device):
        device.run('push', find_maatouch(), REMOTE_MAATOUCH)
        self.process = subprocess.Popen(
            device.command('shell', f'CLASSPATH={REMOTE_MAATOUCH} app_process / com.shxyke.MaaTouch.App'),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        while True:
            line = self.process.stdout.readline().decode().strip()
            if not line:
                raise SystemExit('MaaTouch 没启动起来')
            if line.startswith('$'):
                break

    def _send(self, text):
        self.process.stdin.write(text.encode())
        self.process.stdin.flush()

    def down(self, x, y):
        self._send(f'd 0 {x} {y} 50\nc\n')

    def up(self):
        self._send('u 0\nc\n')

    def tap(self, x, y):
        self.down(x, y)
        time.sleep(0.06)
        self.up()

    def close(self):
        try:
            self.up()
            time.sleep(0.1)
        except OSError:
            pass
        self.process.kill()
