"""
每天定时跑一遍日常（只在本机 Mac 上用，不随分发包发给用户）：
打开游戏所在的 BlueStacks 实例 → 重启游戏登录到家园 → 跑完所有到期任务 → 退出脚本 → 关掉这个实例。

    .venv/bin/python dev_tools/daily_run.py run         # 立刻跑一遍（定时任务调的就是它）
    .venv/bin/python dev_tools/daily_run.py start       # 只打开模拟器，等到 adb 能用
    .venv/bin/python dev_tools/daily_run.py stop        # 只关模拟器；脚本还在跑时拒绝
    .venv/bin/python dev_tools/daily_run.py install     # 装成系统定时任务，每天 12:00（本机时间）
    .venv/bin/python dev_tools/daily_run.py uninstall   # 去掉定时任务

推大地图（push_maps，调 map_push --all）写好了但暂时没接上。
没跑完（任务连续失败、登录不了）时不关模拟器，留着现场排查，修好再执行 run，已完成的任务不会重跑。
每次的进度追加到 log/daily_run.txt，最后一行是「结果: 完成」或「结果: 失败，……」。
"""
import datetime
import os
import plistlib
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CONFIG = 'zjcs'
# 只认这一个实例：另一个实例（Tiramisu64）跑着 ALAS，不能碰。下面还会核对它的 adb 端口和配置里的序列号一致
INSTANCE = 'Tiramisu64_2'
APP = '/Applications/BlueStacks.app'
BLUESTACKS_CONF = '/Users/Shared/Library/Application Support/BlueStacks/bluestacks.conf'
BOOT_TIMEOUT = 300
LOGIN_RETRY = 2
# 推图脚本自己到 90 分钟就不开新区域，这里是卡死时的兜底
PUSH_TIMEOUT = 2 * 60 * 60
PUSH_LOG = os.path.join(ROOT, 'log', 'map_push.txt')

LABEL = 'local.zjcs.daily'
PLIST = os.path.expanduser(f'~/Library/LaunchAgents/{LABEL}.plist')
HOUR, MINUTE = 12, 0
LOG_FILE = os.path.join(ROOT, 'log', 'daily_run.txt')


class DailyError(Exception):
    pass


def say(text):
    line = f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} | {text}'
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    with open(LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def wait_for(check, timeout, interval=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(interval)
    return False


# ---------- 模拟器 ----------
def emulator_pid():
    """INSTANCE 这个实例的进程号，没开返回 None"""
    out = subprocess.run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if re.search(rf'/BlueStacks --instance {re.escape(INSTANCE)}\s*$', line):
            return int(line.split(None, 1)[0])
    return None


def check_instance(config):
    """核对 INSTANCE 的 adb 端口就是配置里的序列号，防止开错、关错实例"""
    with open(BLUESTACKS_CONF, 'r', encoding='utf-8') as f:
        match = re.search(rf'^bst\.instance\.{re.escape(INSTANCE)}\.adb_port="(\d+)"', f.read(), re.M)
    if not match or str(config.Device_Serial) != f'127.0.0.1:{match.group(1)}':
        raise DailyError(f'实例 {INSTANCE} 的 adb 端口（{match and match.group(1)}）和配置的序列号 {config.Device_Serial} 对不上')


def booted(config):
    from module.device.connection import adb_devices, adb_path
    adb, serial = adb_path(config.Device_AdbExecutable), str(config.Device_Serial)
    try:
        if adb_devices(adb, serial).get(serial) != 'device':
            return False
        out = subprocess.run([adb, '-s', serial, 'shell', 'getprop sys.boot_completed'], capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        return False
    return out.stdout.strip() == b'1'


def booted_or_close_popup(config):
    """安卓启动完没有；没启动完就看是不是被「有可用更新」弹窗挡住，是就关掉它"""
    if booted(config):
        return True
    from dev_tools import mac_ax
    pid = emulator_pid()
    if pid and mac_ax.close_update_popup(pid):
        say('关掉了「有可用更新」弹窗')
    return False


def start_emulator(config):
    from dev_tools import mac_ax
    allowed = mac_ax.trusted(prompt=True)
    if not allowed:
        say('没有辅助功能权限，模拟器弹出更新提示时关不掉')
    if emulator_pid():
        say('模拟器已经开着')
    else:
        say(f'打开模拟器 {INSTANCE}')
        subprocess.run(['open', '-n', '-a', APP, '--args', '--instance', INSTANCE], check=True)
        if not wait_for(emulator_pid, 30):
            raise DailyError('模拟器进程没有起来')
    if not wait_for(lambda: booted_or_close_popup(config), BOOT_TIMEOUT, interval=5):
        hint = '' if allowed else '，可能被更新弹窗挡住：给 Python 开「辅助功能」权限'
        raise DailyError(f'{BOOT_TIMEOUT} 秒内模拟器没有启动完{hint}')
    say(f'模拟器已启动，pid {emulator_pid()}')


def stop_emulator():
    """按进程号正常退出这个实例，不影响另一个实例；退不掉就发 SIGTERM，不强杀"""
    from dev_tools import mac_ax
    pid = emulator_pid()
    if not pid:
        say('模拟器没有开着')
        return
    say(f'关闭模拟器，pid {pid}')
    script = f"ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationWithProcessIdentifier({pid}).terminate"
    subprocess.run(['osascript', '-l', 'JavaScript', '-e', script], capture_output=True, timeout=20)

    def closed():
        if emulator_pid() != pid:
            return True
        mac_ax.confirm_close(pid)
        return False

    if not wait_for(closed, 40):
        say('正常退出没有反应，发 SIGTERM')
        os.kill(pid, signal.SIGTERM)
        if not wait_for(lambda: emulator_pid() != pid, 30):
            raise DailyError('模拟器关不掉')
    say('模拟器已关闭')


# ---------- 跑任务 ----------
def running_script():
    """已经在操作这个游戏的脚本进程号：调度进程（例如从配置界面启动的常驻进程），或手动跑的推图、活动小游戏脚本（它们不写运行状态）"""
    from module.runtime import read_runtime
    data = read_runtime(CONFIG)
    if data.get('alive'):
        return data.get('pid')
    out = subprocess.run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True).stdout
    match = re.search(r'^\s*(\d+) \S*python\S* -m dev_tools\.(?:map_push|minigames)\b', out, re.M | re.I)
    return int(match.group(1)) if match else None


def zjcs(*args):
    return subprocess.run([sys.executable, 'zjcs.py', '--config', CONFIG, *args], cwd=ROOT,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def last_message():
    from module.runtime import read_runtime
    return read_runtime(CONFIG).get('message') or '看 log/ 里当天的日志'


def push_maps():
    """日常跑完后推大地图，输出留在 log/map_push.txt（每次覆盖）"""
    say('推大地图')
    with open(PUSH_LOG, 'w', encoding='utf-8') as f:
        try:
            code = subprocess.run([sys.executable, '-m', 'dev_tools.map_push', '--all', '--config', CONFIG], cwd=ROOT,
                                  stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                  timeout=PUSH_TIMEOUT).returncode
        except subprocess.TimeoutExpired:
            say(f'推图超过 {PUSH_TIMEOUT // 3600} 小时，已结束它')
            return
    with open(PUSH_LOG, encoding='utf-8', errors='replace') as f:
        summary = [line.split('|')[-1].strip() for line in f if '推图结束' in line or '推图停下' in line]
    say(summary[-1] if summary else f'推图脚本异常退出（{code}），看 log/map_push.txt')


def run():
    from module.config.config import ZjcsConfig
    from module.notify import notify
    # 跑的时候不让电脑睡眠，本进程结束后自动失效
    subprocess.Popen(['caffeinate', '-is', '-w', str(os.getpid())])
    config = ZjcsConfig(CONFIG)
    say('开始')
    try:
        check_instance(config)
        if pid := running_script():
            raise DailyError(f'已经有一个脚本在运行（pid {pid}），这次不跑')
        start_emulator(config)
        for n in range(1, LOGIN_RETRY + 1):
            say(f'打开游戏（第 {n} 次）')
            if zjcs('--task', 'Restart') == 0:
                break
        else:
            raise DailyError(f'进不了游戏: {last_message()}')
        say('跑到期的任务')
        if zjcs() != 0:
            raise DailyError(f'脚本停下了: {last_message()}')
        if pending := ZjcsConfig(CONFIG).pending_tasks():
            raise DailyError(f'还有任务没跑完: {", ".join(pending)}')
        # 12-27 用户说先不推了：要接回去就调用 push_maps()
        stop_emulator()
    except Exception as e:
        reason = str(e) if isinstance(e, DailyError) else f'{type(e).__name__}: {e}'
        say(f'结果: 失败，{reason}')
        notify(config, 'Human', 'ZJCSAutoScript 今天的日常没跑完', reason)
        return 1
    say('结果: 完成')
    return 0


# ---------- 定时任务 ----------
def launchctl(*args):
    return subprocess.run(['launchctl', *args], capture_output=True, text=True)


def uninstall():
    launchctl('bootout', f'gui/{os.getuid()}/{LABEL}')
    if os.path.exists(PLIST):
        os.remove(PLIST)
    print(f'已去掉定时任务 {LABEL}')


def install():
    log = os.path.join(ROOT, 'log', 'daily_run.launchd.txt')
    data = {
        'Label': LABEL,
        'ProgramArguments': [os.path.join(ROOT, '.venv', 'bin', 'python'), os.path.join(ROOT, 'dev_tools', 'daily_run.py'), 'run'],
        'WorkingDirectory': ROOT,
        'StartCalendarInterval': {'Hour': HOUR, 'Minute': MINUTE},
        'EnvironmentVariables': {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'zh_CN.UTF-8', 'PYTHONUTF8': '1'},
        'StandardOutPath': log,
        'StandardErrorPath': log,
        # 默认的后台档位会限制 CPU 和磁盘，OCR 会变慢
        'ProcessType': 'Interactive',
    }
    launchctl('bootout', f'gui/{os.getuid()}/{LABEL}')
    with open(PLIST, 'wb') as f:
        plistlib.dump(data, f)
    result = launchctl('bootstrap', f'gui/{os.getuid()}', PLIST)
    if result.returncode != 0:
        print(f'安装失败: {result.stderr.strip()}')
        return 1
    print(f'已安装 {PLIST}，每天 {HOUR:02d}:{MINUTE:02d} 运行')
    return 0


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
    if sys.platform != 'darwin' or command not in ('run', 'start', 'stop', 'install', 'uninstall'):
        print(__doc__)
        return 2
    os.chdir(ROOT)
    if command == 'run':
        return run()
    if command == 'install':
        return install()
    if command == 'uninstall':
        return uninstall()
    try:
        if command == 'start':
            from module.config.config import ZjcsConfig
            config = ZjcsConfig(CONFIG)
            check_instance(config)
            start_emulator(config)
        elif pid := running_script():
            raise DailyError(f'脚本还在运行（pid {pid}），先等它停下')
        else:
            stop_emulator()
    except DailyError as e:
        say(str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
