"""跨权限（UIPI）拖放放行基础设施。

为什么需要本模块：
- 现代 Windows 资源管理器拖文件进窗口走的是 **OLE/COM 拖放（IDropTarget）**，
  不是旧的 WM_DROPFILES。Qt 在 widget 调 `setAcceptDrops(True)` 时已通过
  `RegisterDragDrop` 注册了 OLE 拖放目标，文件拖入会被正确投递为 QDropEvent。
- 当本程序以管理员（高 IL）运行时，普通资源管理器（低 IL）向其窗口的拖放
  会被 Windows 的 UIPI 拦截，表现为「拖进去毫无反应」。必须显式放行拖放
  相关消息（WM_DROPFILES / WM_COPYDATA / 0x49）才能让低 IL 进程把拖放
  投递给高 IL 窗口。

为什么**不**调用 DragAcceptFiles：
- `DragAcceptFiles(hwnd, TRUE)` 会让窗口向系统注册「只接受旧式 WM_DROPFILES」，
  它内部同样走 `RegisterDragDrop` 但注册的是 shell 的 IDropTarget，**覆盖**掉
  Qt 注册的 OLE 目标。结果：explorer 走 OLE 投递进不来、WM_DROPFILES 也不会来
  （explorer 不用它），两头落空 —— 这正是此前多轮「拖入不生效」的真根因。
- 因此本模块**只**放行 UIPI 消息，绝不调用 DragAcceptFiles。窗口的拖放目标
  完全交给 Qt（setAcceptDrops + dragEnterEvent/dropEvent）注册。

本模块刻意不 import 任何 PySide6 符号，便于在沙箱里用 stub 验证放行逻辑。
"""

import os
import ctypes
from ctypes import wintypes

WM_DROPFILES = 0x0233

# ── ctypes 绑定（非 Windows / 加载失败则 _OK=False，不影响启动） ──
_OK = False
_ChangeWindowMessageFilterEx = None

try:
    if os.name == "nt":
        _user32 = ctypes.windll.user32
        _fn = _user32.ChangeWindowMessageFilterEx
        _fn.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, wintypes.LPVOID]
        _fn.restype = wintypes.BOOL
        _ChangeWindowMessageFilterEx = _fn
        _OK = True
except Exception:  # 非 Windows 或 user32 不可用：放行无副作用，但不影响启动
    _OK = False


def is_supported():
    """本平台是否支持跨权限拖放放行（仅 Windows）。"""
    return _OK


def allow_drop_for_hwnd(hwnd):
    """放行跨权限（UIPI）拖放消息，使 Qt 的 OLE 拖放在管理员运行时可用。

    仅调用 ChangeWindowMessageFilterEx 放行 WM_DROPFILES(0x233) /
    WM_COPYDATA(0x4A) / 0x49（OLE 兼容消息）——**不**调用 DragAcceptFiles，
    以免覆盖 Qt 的 IDropTarget 导致 OLE 拖放失效。

    非 Windows / 非管理员运行均无副作用。返回是否成功放行。
    """
    if not _OK or not hwnd:
        return False
    try:
        MSGFLT_ALLOW = 1
        for msg in (WM_DROPFILES, 0x004A, 0x0049):
            _ChangeWindowMessageFilterEx(
                wintypes.HWND(hwnd), wintypes.UINT(msg),
                wintypes.DWORD(MSGFLT_ALLOW), wintypes.LPVOID(0),
            )
        return True
    except Exception:
        return False
