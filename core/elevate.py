"""管理员权限：检测与「以管理员身份重启」。

为什么单独一个模块
------------------
main.py / ui 各写一遍 IsUserAnAdmin 容易出现判定不一致；重启逻辑也需要
在 UI 里复用（设置页「以管理员重启」按钮）。这里只做两件事：
    1) is_admin()        —— 当前进程是否高完整性级别
    2) relaunch_as_admin() —— 用 ShellExecuteW(runas) 重新拉起自己，成功则
       调用方应立即退出当前进程

不做任何静默提权：UAC 由系统弹，用户取消就返回 False，由调用方如实提示。
"""

import ctypes
import os
import sys


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:                                  # noqa: BLE001
        return False


def _launch_target():
    """返回 (可执行文件, 参数串)。

    · 打包后：exe 自身；
    · 源码运行：pythonw.exe + main.py（找不到 pythonw 就退回当前解释器）。
    参数原样带过去，保证「以管理员重启」后还在同一个工作模式。
    """
    args = " ".join(f'"{a}"' for a in sys.argv[1:])
    if getattr(sys, "frozen", False):
        return sys.executable, args
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root, "main.py")
    py = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(py):
        py = sys.executable
    params = f'"{script}"'
    if args:
        params += " " + args
    return py, params


def relaunch_as_admin():
    """以管理员身份重新启动本程序；成功返回 True（调用方应退出当前进程）。"""
    exe, params = _launch_target()
    try:
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, None, 1
        )
        return int(ret) > 32
    except Exception:                                  # noqa: BLE001
        return False
