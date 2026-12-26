import os
import subprocess
import sys

from module.exception import RequestHumanTakeover
from module.logger import ROOT, logger


def adb_path(path):
    """配置里的 adb 路径；相对路径按项目根目录算（默认值 bin/adb/adb.exe 是脚本自带的）"""
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


IS_MAC = sys.platform == 'darwin'
# Windows 上不弹黑色控制台窗口；其他系统没有这个标志
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def adb_devices(adb, serial=None):
    """
    adb devices 的结果：{序列号: 状态}，状态是 device 才算在线。配置界面的设备检查也用它。

    serial 是 127.0.0.1:5575 这种地址、又不在线时，先 adb connect 再查（不重启 adb 服务）。
    adb 服务只在启动时扫一遍 emulator-XXXX，之后才开的模拟器实例不会出现，按地址连就行（11-02 Mac 上 BlueStacks 第 3 个实例实测）。
    """
    def read():
        result = subprocess.run([adb, 'devices'], capture_output=True, timeout=10, creationflags=NO_WINDOW)
        devices = {}
        for line in result.stdout.decode('utf-8', errors='ignore').splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                devices[parts[0]] = parts[1]
        return devices

    devices = read()
    if serial and ':' in serial and devices.get(serial) != 'device':
        result = subprocess.run([adb, 'connect', serial], capture_output=True, timeout=10, creationflags=NO_WINDOW)
        out = (result.stdout + result.stderr).decode('utf-8', errors='ignore').strip()
        # 连不上时 adb 也常常返回 0，只能看输出
        (logger.info if out.startswith(('connected', 'already connected')) else logger.warning)(f'adb connect {serial}: {out}')
        devices = read()
    return devices


# 查前台应用。不带参数的 dumpsys window 开头有一段「LAST ANR」，是上次应用无响应那一刻的旧快照，里面也有一行
# mCurrentFocus，排在当前那行前面（11-28 23:58 游戏卡死出过一次 ANR，旧快照的焦点是桌面，之后每次都读到桌面，
# 判成「游戏不在前台」→ 重启 →「游戏没能启动」，直到模拟器重启）。所以先单独查 displays、windows 两段，它们不带
# 旧快照；mCurrentFocus 在哪一段随安卓版本变（Android 13 在 displays，旧版在 windows）。两段都没有时才用整份输出
FOCUS_COMMAND = ('dumpsys window displays | grep mCurrentFocus; dumpsys window windows | grep mCurrentFocus; '
                 'dumpsys window | grep mCurrentFocus')


def focus_package(out):
    """从 FOCUS_COMMAND 的输出里取前台应用包名：第一行带包名的 mCurrentFocus"""
    # mCurrentFocus=Window{6a362ba u0 com.leiting.zjcs/com.leiting.unity.AppActivity}
    for token in out.split():
        if '/' in token:
            return token.split('/')[0]
    return ''


class Connection:
    def __init__(self, config):
        """
        通过 adb 可执行文件发命令。

        默认用脚本自带的 adb（bin/adb，和 ALAS 同一份）。打开配置界面时会把雷电目录里的 adb 也换成这份
        （module/device/adb_replace.py），版本一致就不会互相踢掉 adb 服务。这里不执行 kill-server / start-server。
        Mac 上用 BlueStacks 自带的 hd-adb（和 ALAS 同一份），不替换。
        """
        self.config = config
        self.adb = adb_path(config.Device_AdbExecutable)
        self.serial = str(config.Device_Serial)
        self.package = config.Device_PackageName
        self.check_device()

    def adb_command(self, args, timeout=10):
        cmd = [self.adb, '-s', self.serial] + list(args)
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning(f'adb 命令超时: {" ".join(args)}')
            raise
        return result.stdout

    def adb_shell(self, cmd, timeout=10):
        out = self.adb_command(['shell', cmd], timeout=timeout)
        return out.decode('utf-8', errors='ignore')

    def check_device(self):
        devices = adb_devices(self.adb, self.serial)
        logger.attr('AdbDevices', devices)
        state = devices.get(self.serial)
        if state != 'device':
            logger.critical(f'设备 {self.serial} 不在线（状态: {state}），请检查模拟器和配置 Device.Serial')
            raise RequestHumanTakeover
        logger.info(f'已连接设备 {self.serial}')

    def reconnect(self):
        """
        地址形式的序列号（127.0.0.1:5575）在 adb 服务重启、模拟器重启后会从设备列表里消失，不会自己回来，
        重新 adb connect；emulator-XXXX 由 adb 服务自己找回，这里什么都不做
        """
        if ':' in self.serial:
            try:
                adb_devices(self.adb, self.serial)
            except (OSError, subprocess.TimeoutExpired) as e:
                logger.warning(f'重连 {self.serial} 失败: {e}')

    def app_current(self):
        """前台应用包名"""
        return focus_package(self.adb_shell(FOCUS_COMMAND))

    def app_is_running(self):
        """
        游戏是不是在前台；模拟器没响应（查询超时）也算不在，交给重启流程处理。
        什么都没查到多半是 adb 连接断了，先重连再查一次：常驻过夜后地址形式的设备会掉线，12-16～12-22 有 5 天 09:00
        都因此判成「游戏没能启动」停机，其实游戏一直停在家园
        """
        try:
            current = self.app_current()
            if not current:
                logger.warning(f'查不到前台应用，重连 {self.serial} 再查')
                self.reconnect()
                current = self.app_current()
            return current == self.package
        except subprocess.TimeoutExpired:
            return False
