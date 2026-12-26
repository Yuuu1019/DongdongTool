"""启动环境自检。

**为什么需要**
同一个人写的程序，在 A 机器上好好的，B 机器上「点了没反应」—— 十有八九不是代码
逻辑错，而是环境差异：没有 PowerShell、WMI 服务停了、不是管理员、显示器被禁用过、
系统是精简版、配置目录只读……

这些东西用户描述不出来，但日志里能一眼看出来。所以每次启动记一份环境快照，
出问题时让人把日志发过来就够定位了。

原则：
- **只读、只记日志**，绝不因为自检结果阻断启动；
- 任何一项探测失败都只是记一条 warn，不影响程序继续跑；
- 全程在几百毫秒内完成，不做会卡住的调用（不真的执行 PowerShell）。
"""

import os
import platform
import shutil
import sys

from core.logger import Logger

OK = "ok"
WARN = "warn"
BAD = "bad"


def _os_version():
    try:
        return f"{platform.system()} {platform.release()} (build {platform.version()})"
    except Exception:                                  # noqa: BLE001
        return "未知"


def _is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                  # noqa: BLE001
        return False


def _has_powershell():
    """只查是否存在，不实际执行（执行要几百毫秒到几秒）。"""
    try:
        return shutil.which("powershell") or shutil.which("pwsh") or ""
    except Exception:                                  # noqa: BLE001
        return ""


def _monitor_count():
    """接入桌面的显示器数量（EnumDisplayDevices）。"""
    try:
        import ctypes
        import ctypes.wintypes as wt

        class DISPLAY_DEVICE(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32),
                        ("DeviceString", wt.WCHAR * 128), ("StateFlags", wt.DWORD),
                        ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]

        user32 = ctypes.windll.user32
        count = 0
        i = 0
        while True:
            dev = DISPLAY_DEVICE()
            dev.cb = ctypes.sizeof(dev)
            if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dev), 0):
                break
            if dev.StateFlags & 0x1:
                count += 1
            i += 1
            if i > 16:                                 # 防御：正常不会超过这个数
                break
        return count
    except Exception:                                  # noqa: BLE001
        return -1


def _data_dir_status():
    try:
        from core.config import resolve_data_dir
        d = resolve_data_dir()
        return str(d), os.access(d, os.W_OK)
    except Exception as e:                             # noqa: BLE001
        return f"不可用（{e}）", False


def collect():
    """收集环境信息，返回 dict。全部只读。"""
    ps = _has_powershell()
    d, writable = _data_dir_status()
    info = {
        "os": _os_version(),
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "admin": _is_admin(),
        "powershell": ps or "未找到",
        "monitors": _monitor_count(),
        "data_dir": d,
        "data_writable": writable,
        "frozen_executable": sys.executable,
    }
    try:
        from core import icc_apply
        info["advanced_color"] = icc_apply.advanced_color_enabled()
        info["display_key"] = icc_apply.display_instance_key() or "未识别"
    except Exception as e:                             # noqa: BLE001
        info["advanced_color"] = f"探测失败（{e}）"
        info["display_key"] = "探测失败"
    return info


def run():
    """执行自检并写日志，返回 (info, problems)。problems 是需要提醒用户的问题。"""
    info = collect()
    problems = []

    if info["monitors"] == 0:
        problems.append("没有检测到已连接的显示器")
    if info["monitors"] < 0:
        problems.append("显示器枚举失败")
    if not info["data_writable"]:
        problems.append(f"配置目录不可写：{info['data_dir']}（设置保存不下来）")
    if info["powershell"] == "未找到":
        problems.append("找不到 PowerShell：显示器开关、驱动类操作会不可用")

    Logger.info(
        "环境自检 —— "
        f"系统={info['os']} | 管理员={'是' if info['admin'] else '否'} | "
        f"显示器={info['monitors']} 台 | 色彩管理="
        f"{'高级颜色(ACM)' if info['advanced_color'] is True else '标准'} | "
        f"PowerShell={'有' if info['powershell'] != '未找到' else '无'} | "
        f"数据目录={info['data_dir']}（{'可写' if info['data_writable'] else '只读'}）"
    )
    for p in problems:
        Logger.warn(f"环境问题：{p}")
    return info, problems
