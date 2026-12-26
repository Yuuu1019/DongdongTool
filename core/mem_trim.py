# -*- coding: utf-8 -*-
"""托盘常驻态内存回收。

退到托盘后界面不再需要，把工作集换出到 pagefile，任务管理器「内存」列立刻降下来。
恢复窗口时系统按需重新调入，功能不受影响。

⚠️ 只清工作集，不释放对象：不可见页换出，可见页保留。
⚠️ 不要在「监控运行中就跳过」：真实用户基本都开着自动监控，跳过等于这道
   优化永远不生效；托盘态被换出的主要是界面页，监控线程只触达少量对象。

用法：
    from core.mem_trim import trim_now, maybe_trim
    trim_now()                       # 无条件清一次
    maybe_trim()                     # 清一次并给出前后读数
"""
import ctypes
import ctypes.wintypes as wt

_psapi = ctypes.windll.psapi
_k32 = ctypes.windll.kernel32

# ★ 必须显式声明 restype/argtypes：GetCurrentProcess 返回的是伪句柄
#   -1(0xFFFFFFFFFFFFFFFF)，不声明就被当成有符号 int -1 再塞回 HANDLE，
#   EmptyWorkingSet 直接返回 0（失败）。这是第一次自测踩的坑。
_k32.GetCurrentProcess.restype = wt.HANDLE
_k32.GetCurrentProcess.argtypes = []
_psapi.EmptyWorkingSet.restype = wt.BOOL
_psapi.EmptyWorkingSet.argtypes = [wt.HANDLE]
_psapi.GetProcessMemoryInfo.restype = wt.BOOL
_psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]


class _PMC(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS。字段顺序必须与 winapi 一致。"""
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def trim_now():
    """EmptyWorkingSet(self)。返回 True = 系统接受了请求。"""
    try:
        return bool(_psapi.EmptyWorkingSet(_k32.GetCurrentProcess()))
    except Exception:                       # noqa: BLE001 - 能力缺失静默跳过
        return False


def working_set_mb():
    """当前进程工作集（MiB）。读不到返回 -1。"""
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        if _psapi.GetProcessMemoryInfo(_k32.GetCurrentProcess(),
                                       ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / 1048576.0, 1)
    except Exception:                       # noqa: BLE001
        return -1.0
    return -1.0


def private_mb():
    """私有提交（MiB）。任务管理器「提交大小」列。读不到返回 -1。"""
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        if _psapi.GetProcessMemoryInfo(_k32.GetCurrentProcess(),
                                       ctypes.byref(pmc), pmc.cb):
            return round(pmc.PrivateUsage / 1048576.0, 1)
    except Exception:                       # noqa: BLE001
        return -1.0
    return -1.0


def maybe_trim(active=None):
    """清一次工作集，返回 (是否执行, 清前 MiB, 清后 MiB)。

    ★ 保留 active 参数只为兼容旧调用，传 True 时仍然跳过 —— 但现网调用
      （ui/main_window.py 的托盘回收）不再传它：真实用户基本都开着自动监控，
      按监控状态跳过会让这个优化永远不生效。托盘态被换出的主要是界面页，
      监控线程只触达少量对象，不会把界面页整体拽回来。
    """
    if active is True:
        return (False, -1.0, -1.0)
    before = working_set_mb()
    ok = trim_now()
    after = working_set_mb()
    return (ok, before, after)
