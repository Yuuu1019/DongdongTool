"""Windows 原生窗口圆角。

为什么不自己在 Qt 里画圆角
--------------------------
主窗口是无边框 `QMainWindow`，中央布局是「侧栏（横跨整列高度）+ 右侧内容区」，
每一块都自带不透明底色。要在 Qt 层做圆角，就得把顶层改成
`WA_TranslucentBackground`，再给每个贴边的子控件单独补 `border-radius`
——只要有一处漏写，那个角立刻变回直角；而且窗口会同时失去系统描边和
抗锯齿。交给 DWM 裁剪整窗形状，四个角一次到位，边缘由系统做抗锯齿。

两条路径
--------
* Windows 11（build >= 22000）：`DwmSetWindowAttribute` 的
  `DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND`。DWM 自己负责
  抗锯齿、1px 描边，最大化时自动取消圆角，不需要我们跟着窗口尺寸重算。
* Windows 10：没有该属性，退回 `SetWindowRgn(CreateRoundRectRgn)`。
  区域不会跟着窗口尺寸变化，必须在 resize 时重设；最大化时要去掉，
  否则最大化窗口的四个角会被切掉。

只对「无边框顶层窗口」调用。带原生标题栏的窗口由系统自己圆角，
这里再设一遍没有意义。
"""

import ctypes
import ctypes.wintypes as wt
import sys

from PySide6.QtCore import QEvent, QObject

#: 与 Windows 11 系统窗口一致的圆角半径（像素，100% DPI）
CORNER_RADIUS = 8

#: DWMWA_WINDOW_CORNER_PREFERENCE / DWMWCP_ROUND
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = 2

#: 该 DWM 属性从 Windows 11 首个正式版（22000）开始可用
DWM_MIN_BUILD = 22000

#: RGN 回退路径要跟着这些事件重设区域
_WATCH_EVENTS = (QEvent.Resize, QEvent.WindowStateChange)


def windows_build():
    """当前 Windows build 号；非 Windows / 取不到时返回 0。"""
    if not sys.platform.startswith("win"):
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:  # noqa: BLE001 - 取不到就当作不支持，走回退
        return 0


def dwm_round_supported():
    """DWM 圆角属性是否可用（Windows 11 22000+）。"""
    return windows_build() >= DWM_MIN_BUILD


def _hwnd_of(window):
    """取窗口原生句柄；窗口还没创建或平台不支持时返回 0。"""
    if not sys.platform.startswith("win"):
        return 0
    try:
        hwnd = int(window.winId())
    except Exception:  # noqa: BLE001 - offscreen/损坏对象都按"没有句柄"处理
        return 0
    return hwnd if hwnd > 0 else 0


def _apply_dwm(hwnd):
    """Win11：让 DWM 圆角。返回是否成功（HRESULT == S_OK）。"""
    try:
        pref = ctypes.c_int(_DWMWCP_ROUND)
        hr = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wt.HWND(hwnd),
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
    except Exception:  # noqa: BLE001 - 老系统没有这个导出，退回 RGN
        return False
    return hr == 0


def _clear_region(hwnd):
    try:
        ctypes.windll.user32.SetWindowRgn(wt.HWND(hwnd), None, True)
    except Exception:  # noqa: BLE001
        pass


def _apply_region(window, hwnd, radius):
    """Win10：按当前窗口物理尺寸裁一个圆角区域。

    `SetWindowRgn` 用的是**物理像素**，窗口的 width()/height() 是逻辑像素，
    高 DPI 下直接拿逻辑尺寸会切小一圈，所以这里读 GetWindowRect。
    """
    if window.isMaximized() or window.isFullScreen():
        # 最大化时不该有圆角，否则屏幕四角会被切掉一块
        _clear_region(hwnd)
        return True
    try:
        rect = wt.RECT()
        if not ctypes.windll.user32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect)):
            return False
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return False
        try:
            scale = float(window.devicePixelRatioF())
        except Exception:  # noqa: BLE001
            scale = 1.0
        r = max(1, int(round(radius * scale)))
        # 右下角 +1：圆角区域按半开区间算，不给 +1 会吃掉最后一列/一行像素
        hrgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, r * 2, r * 2)
        if not hrgn:
            return False
        # 第三个参数 True = 重绘窗口；区域所有权交给系统，不要自己 DeleteObject
        ctypes.windll.user32.SetWindowRgn(wt.HWND(hwnd), hrgn, True)
    except Exception:  # noqa: BLE001
        return False
    return True


def apply(window, radius=CORNER_RADIUS):
    """给一个已创建原生句柄的窗口加圆角。返回是否生效。

    Win11 走 DWM；Win10 走区域裁剪（一次性，尺寸变了要再调或改用 install）。
    """
    hwnd = _hwnd_of(window)
    if not hwnd:
        return False
    if dwm_round_supported():
        return _apply_dwm(hwnd)
    return _apply_region(window, hwnd, radius)


class _RegionWatcher(QObject):
    """Win10 专用：窗口尺寸/最大化状态变了就重算裁剪区域。"""

    def __init__(self, window, radius):
        super().__init__(window)
        self._window = window
        self._radius = radius

    def eventFilter(self, obj, event):
        if obj is self._window and event.type() in _WATCH_EVENTS:
            hwnd = _hwnd_of(self._window)
            if hwnd:
                _apply_region(self._window, hwnd, self._radius)
        return False


def install(window, radius=CORNER_RADIUS):
    """应用圆角，并在 Win10 上挂 resize 监听。返回是否生效。

    可以重复调用：Win11 上是幂等的；Win10 上重复 install 会重复挂监听，
    所以调用方自己保证只调一次（本项目的调用点在 showEvent 的首次分支里）。
    """
    ok = apply(window, radius)
    if ok and not dwm_round_supported():
        watcher = _RegionWatcher(window, radius)
        window.installEventFilter(watcher)
        window._win_corners_watcher = watcher   # 防被 GC 掉
    return ok
