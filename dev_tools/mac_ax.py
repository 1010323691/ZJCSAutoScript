"""
处理 BlueStacks 自己的两个弹窗：启动时的「有可用更新」、退出时的确认框（只在本机 Mac 上给 daily_run.py 用）。

它们是模拟器的窗口，不在安卓里，adb 看不到也点不到；更新弹窗不关，安卓不会启动（12-25 实测）。这里用系统的辅助功能接口
按进程号找窗口；更新弹窗只按没有文字的「×」，不按「更新」。运行它的程序要有「系统设置 → 隐私与安全性 → 辅助功能」权限。
"""
import ctypes
from ctypes import c_bool, c_char_p, c_int32, c_long, c_uint32, c_void_p

POPUP_TITLE = '有可用更新'
UPDATE_BUTTON = '更新'
UTF8 = 0x08000100

AS = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
CF = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')


def _define(lib, name, restype, *argtypes):
    func = getattr(lib, name)
    func.restype, func.argtypes = restype, argtypes
    return func


_create_string = _define(CF, 'CFStringCreateWithCString', c_void_p, c_void_p, c_char_p, c_uint32)
_get_string = _define(CF, 'CFStringGetCString', c_bool, c_void_p, c_char_p, c_long, c_uint32)
_type_id = _define(CF, 'CFGetTypeID', c_long, c_void_p)
_string_type = _define(CF, 'CFStringGetTypeID', c_long)
_array_type = _define(CF, 'CFArrayGetTypeID', c_long)
_array_count = _define(CF, 'CFArrayGetCount', c_long, c_void_p)
_array_item = _define(CF, 'CFArrayGetValueAtIndex', c_void_p, c_void_p, c_long)
_dictionary = _define(CF, 'CFDictionaryCreate', c_void_p, c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p)
_application = _define(AS, 'AXUIElementCreateApplication', c_void_p, c_int32)
_attribute = _define(AS, 'AXUIElementCopyAttributeValue', c_int32, c_void_p, c_void_p, ctypes.POINTER(c_void_p))
_action = _define(AS, 'AXUIElementPerformAction', c_int32, c_void_p, c_void_p)
_trusted = _define(AS, 'AXIsProcessTrustedWithOptions', c_bool, c_void_p)


def _cf(text):
    return _create_string(None, text.encode('utf-8'), UTF8)


def _value(element, name):
    """元素的属性：文字返回 str，列表返回元素列表，没有返回 None"""
    out = c_void_p()
    if _attribute(element, _cf(name), ctypes.byref(out)) != 0 or not out.value:
        return None
    kind = _type_id(out)
    if kind == _string_type():
        buffer = ctypes.create_string_buffer(1024)
        return buffer.value.decode('utf-8') if _get_string(out, buffer, 1024, UTF8) else ''
    if kind == _array_type():
        return [_array_item(out, i) for i in range(_array_count(out))]
    return None


def trusted(prompt=False):
    """当前程序有没有辅助功能权限；prompt 为 True 时没有就让系统弹出授权提示"""
    if not prompt:
        return bool(_trusted(None))
    keys = (c_void_p * 1)(c_void_p.in_dll(AS, 'kAXTrustedCheckOptionPrompt').value)
    values = (c_void_p * 1)(c_void_p.in_dll(CF, 'kCFBooleanTrue').value)
    return bool(_trusted(_dictionary(None, keys, values, 1, None, None)))


def _windows(pid):
    """逐个给出窗口的标题和它的按钮：[(按钮文字, 元素)]"""
    for window in _value(_application(pid), 'AXWindows') or []:
        buttons = [e for e in _value(window, 'AXChildren') or [] if _value(e, 'AXRole') == 'AXButton']
        yield _value(window, 'AXTitle') or '', [(_value(b, 'AXTitle') or '', b) for b in buttons]


def _press(element):
    return _action(element, _cf('AXPress')) == 0


def close_update_popup(pid):
    """
    Returns:
        bool: 有没有找到「有可用更新」弹窗并按下「×」
    """
    for title, buttons in _windows(pid):
        # 样子和 12-25 见到的不一样就不按，免得按到更新
        if title == POPUP_TITLE and sorted(name for name, _ in buttons) == ['', UPDATE_BUTTON]:
            return _press(dict(buttons)[''])
    return False


def confirm_close(pid):
    """
    Returns:
        bool: 有没有找到「您要退出 …… 吗？」确认框并按下「关闭」
    """
    for title, buttons in _windows(pid):
        names = dict(buttons)
        if title.startswith('关闭 ') and '关闭' in names and '取消' in names:
            return _press(names['关闭'])
    return False
