"""跨 flavor 单实例：Windows 命名互斥体。

为什么不用 QLockFile 一套搞定
----------------------------
QLockFile 是 Qt 的锁文件，plus 不打包 Qt，两个壳各持一套锁就会各开各的。
命名互斥体属于内核对象，谁都能开，天然跨进程跨壳。

名字用 Local 前缀（会话内互斥）：同一登录会话内互斥，不跨用户会话
（跨用户共享一个 GUI 程序没有意义，还会互相踢掉）。
"""

import ctypes
import os
from ctypes import wintypes

MUTEX_NAME = r"Local\DongyuTool_SingleInstance"

_ERROR_ALREADY_EXISTS = 183
_handle = None


def acquire(name: str = MUTEX_NAME) -> bool:
    """拿到互斥体返回 True；已有实例返回 False。

    创建失败（权限异常等）时返回 True —— 单实例是体验优化，
    不能因为它把程序挡在启动之外。
    """
    global _handle
    if os.environ.get("DONGYU_MULTI_INSTANCE") == "1":
        # 验收/测量用：允许并存，避免被正在运行的实例挡住测量。
        # 正常启动不会带这个环境变量。
        return True
    if os.name != "nt":
        return True
    if _handle is not None:
        return True

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = k32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        return True
    if err == _ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return False

    _handle = handle
    return True


def release():
    global _handle
    if _handle is None:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(_handle)
    except Exception:                              # noqa: BLE001
        pass
    _handle = None


def is_held() -> bool:
    """当前进程是否持有（测试用）。"""
    return _handle is not None
