"""Qt 加载之前的极早启动画面（纯 ctypes，不依赖 PySide6）。

为什么要自己造
--------------
启动最慢的一段是「解包 + 导入 PySide6 + 构建主界面」。PyInstaller 的
`--splash` 虽然能在解包阶段显示，但它是 Tk 窗口，只能用 `-transparentcolor`
整色抠图，抗锯齿边缘会留下品红/黑边（实测），也没法做成圆角。

这里改用 Win32 分层窗口（UpdateLayeredWindow + 预乘 alpha）：
* 图像在构建时预渲染成 `res/splash.bgra`（520×320，预乘 BGRA），
  运行期只做内存拷贝，几十毫秒就能上屏；
* 真正的逐像素透明，圆角干净、没有彩边；
* 只 import ctypes/os/sys，能在 PySide6 之前执行。

用法：
    from core.pre_qt_splash import show_early_splash
    splash = show_early_splash()
    ...
    splash.close()
"""

import ctypes
import os
import struct
import threading
import sys
from ctypes import wintypes

WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_POPUP = 0x80000000
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0

_CLASS_NAME = "DongdongEarlySplash"
_wndproc_ref = None          # 防止回调被 GC


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", ctypes.c_uint), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


def _asset_path():
    base = getattr(sys, "_MEIPASS", "")
    if base:
        p = os.path.join(base, "res", "splash.bgra")
        if os.path.exists(p):
            return p
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "res", "splash.bgra")


class EarlySplash:
    def __init__(self):
        self.hwnd = None
        self._hdc_mem = None
        self._hbm = None
        self._old = None
        self._dib_bits = None

    # ── 内部 ──
    def _load(self):
        with open(_asset_path(), "rb") as f:
            w, h = struct.unpack("<II", f.read(8))
            data = f.read()
        if len(data) < w * h * 4:
            raise ValueError("splash 资源不完整")
        return w, h, data

    def show(self):
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        k32 = ctypes.windll.kernel32
        # 64 位下必须声明返回类型，否则句柄会被截成 int32
        k32.GetModuleHandleW.restype = ctypes.c_void_p
        u32.CreateWindowExW.restype = ctypes.c_void_p
        u32.ReleaseDC.argtypes = [wintypes.HWND, ctypes.c_void_p]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        g32.DeleteDC.argtypes = [ctypes.c_void_p]
        g32.DeleteObject.argtypes = [ctypes.c_void_p]
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        u32.RegisterClassW.argtypes = [ctypes.c_void_p]
        u32.GetDC.restype = ctypes.c_void_p
        u32.GetDC.argtypes = [wintypes.HWND]
        g32.CreateCompatibleDC.restype = ctypes.c_void_p
        g32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        g32.CreateDIBSection.restype = ctypes.c_void_p
        g32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                                         ctypes.c_void_p, ctypes.c_uint]
        g32.SelectObject.restype = ctypes.c_void_p
        g32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        u32.DefWindowProcW.restype = ctypes.c_void_p
        u32.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint,
                                       wintypes.WPARAM, wintypes.LPARAM]
        u32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_void_p, ctypes.c_uint]
        w, h, data = self._load()

        # 高 DPI 下按比例放大，避免在 125%/150% 上显得过小
        try:
            dpi = u32.GetDpiForSystem()
        except Exception:                          # noqa: BLE001
            dpi = 96
        scale = max(1.0, dpi / 96.0)
        dw, dh = int(w * scale), int(h * scale)

        screen_w = u32.GetSystemMetrics(0)
        screen_h = u32.GetSystemMetrics(1)
        x = (screen_w - dw) // 2
        y = (screen_h - dh) // 2

        global _wndproc_ref
        hinst = k32.GetModuleHandleW(None)
        if _wndproc_ref is None:
            _wndproc_ref = ctypes.WINFUNCTYPE(
                ctypes.c_void_p, wintypes.HWND, ctypes.c_uint,
                wintypes.WPARAM, wintypes.LPARAM)(u32.DefWindowProcW)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(_wndproc_ref, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = _CLASS_NAME
        u32.RegisterClassW(ctypes.byref(wc))

        ex = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        self.hwnd = u32.CreateWindowExW(
            ex, _CLASS_NAME, "咚咚游戏助手", WS_POPUP, x, y, dw, dh,
            None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败")

        # 32bpp 顶朝下 DIB
        hdc_screen = u32.GetDC(None)
        try:
            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = BI_RGB
            bmi.biSizeImage = w * h * 4
            bits = ctypes.c_void_p()
            self._hbm = g32.CreateDIBSection(
                hdc_screen, ctypes.byref(bmi), DIB_RGB_COLORS,
                ctypes.byref(bits), None, 0)
            if not self._hbm or not bits:
                raise OSError("CreateDIBSection 失败")
            ctypes.memmove(bits, data, len(data))
            self._dib_bits = bits

            self._hdc_mem = g32.CreateCompatibleDC(hdc_screen)
            self._old = g32.SelectObject(self._hdc_mem, self._hbm)

            pt_dst = wintypes.POINT(x, y)
            size = wintypes.SIZE(dw, dh)
            pt_src = wintypes.POINT(0, 0)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            ok = u32.UpdateLayeredWindow(
                self.hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(size),
                self._hdc_mem, ctypes.byref(pt_src), 0,
                ctypes.byref(blend), ULW_ALPHA)
            if not ok:
                raise OSError("UpdateLayeredWindow 失败")
            # 留给 set_progress() 原地更新进度条，不重建窗口
            self._w, self._h = w, h
            self._uld = (pt_dst, size, pt_src, blend)
        finally:
            u32.ReleaseDC(None, hdc_screen)

        u32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        u32.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0,
                         0x0001 | 0x0002 | 0x0010)   # NOSIZE|NOMOVE|NOACTIVATE
        return self

    def set_progress(self, value):
        """原地画进度条（不换图、不换窗口，因此绝不会闪）。"""
        if not getattr(self, "hwnd", None) or not hasattr(self, "_uld"):
            return
        try:
            u32 = ctypes.windll.user32
            u32.GetDC.restype = ctypes.c_void_p
            u32.GetDC.argtypes = [wintypes.HWND]
            u32.ReleaseDC.argtypes = [wintypes.HWND, ctypes.c_void_p]
            u32.UpdateLayeredWindow.argtypes = [
                wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                ctypes.c_void_p, ctypes.c_uint]
            w = self._w
            x0, y0, x1, y1 = 60, 250, 460, 256
            pct = max(0, min(100, int(value)))
            n = int((x1 - x0) * pct / 100)
            if n <= 0:
                return
            # 预乘 BGRA 的 #D8B26A（香槟金，配深色卡片）
            row = bytes((0x6A, 0xB2, 0xD8, 0xFF)) * n
            base = self._dib_bits.value
            for y in range(y0, y1):
                ctypes.memmove(base + y * w * 4 + x0 * 4, row, len(row))

            pt_dst, size, pt_src, blend = self._uld
            hdc = u32.GetDC(None)
            try:
                u32.UpdateLayeredWindow(
                    self.hwnd, hdc, ctypes.byref(pt_dst), ctypes.byref(size),
                    self._hdc_mem, ctypes.byref(pt_src), 0,
                    ctypes.byref(blend), ULW_ALPHA)
            finally:
                u32.ReleaseDC(None, hdc)
        except Exception:                          # noqa: BLE001
            pass

    def close(self):
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        k32 = ctypes.windll.kernel32
        if not self.hwnd:
            return
        hwnd = self.hwnd
        self.hwnd = None

        # ★ 第 150 轮：DestroyWindow 只能由创建窗口的线程调用。
        #   跨线程调用不仅会失败，还可能把调用方卡住（实测 plus 的
        #   Timer 线程就停在 DestroyWindow 里，卡片永远不消失）。
        #   所以先判断线程：同线程才走 DestroyWindow + GDI 清理，
        #   跨线程只做「隐藏 + 投递 WM_CLOSE」，交给原线程销毁。
        try:
            owner = u32.GetWindowThreadProcessId(hwnd, None)
            me = k32.GetCurrentThreadId()
        except Exception:                          # noqa: BLE001
            owner = me = 0

        same_thread = bool(owner and me and owner == me)
        try:
            if same_thread:
                # 同线程用同步版：立即生效
                u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
                u32.ShowWindow(hwnd, 0)
            else:
                # ★ 跨线程不能用 ShowWindow —— 它内部 SendMessage 到窗口线程，
                #   对方忙（WebView2 初始化）时会把调用线程**永久卡住**
                #   （实测：卡片线程停在这里，8 秒兜底都没救回来）。
                #   ShowWindowAsync 只投递消息，立刻返回。
                u32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
                u32.ShowWindowAsync(hwnd, 0)       # SW_HIDE
        except Exception:                          # noqa: BLE001
            pass

        if same_thread:
            try:
                u32.DestroyWindow.argtypes = [wintypes.HWND]
                u32.DestroyWindow(hwnd)
            except Exception:                      # noqa: BLE001
                pass
            if self._hdc_mem:
                try:
                    if self._old:
                        g32.SelectObject(self._hdc_mem, self._old)
                    g32.DeleteDC(self._hdc_mem)
                except Exception:                  # noqa: BLE001
                    pass
                self._hdc_mem = None
            if self._hbm:
                try:
                    g32.DeleteObject(self._hbm)
                except Exception:                  # noqa: BLE001
                    pass
                self._hbm = None
        else:
            try:
                u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                             wintypes.WPARAM, wintypes.LPARAM]
                u32.PostMessageW(hwnd, 0x0010, 0, 0)     # WM_CLOSE
            except Exception:                      # noqa: BLE001
                pass


def _ensure_dpi_aware():
    """在创建任何窗口之前声明 DPI 感知。

    ★ 不声明的话进程是 DPI-unaware，`GetDpiForSystem()` 恒返回 96：
      - 125% 屏幕上按 scale=1.0 画出 440x236 物理像素的卡片，比之后的 Qt 卡片小一圈，
        用户看到的就是「小卡片 → 消失 → 正常大小的卡片」；
      - `GetSystemMetrics` 也返回缩放后的假分辨率，居中会偏。
    这段必须在 EarlySplash() 之前调用，Qt 之后会沿用同一套感知设置。
    """
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return                                     # PER_MONITOR_AWARE_V2
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


#: 卡片失败时 Logger 通常还没初始化，先把文案攒着，等 Logger 就绪再落盘
_PENDING_ERRORS = []


def flush_pending_errors():
    """Logger.init() 之后调用：把早期攒下的错误写进真正的日志文件。"""
    global _PENDING_ERRORS
    if not _PENDING_ERRORS:
        return
    try:
        from core.logger import Logger
    except Exception:                              # noqa: BLE001
        return
    for line in _PENDING_ERRORS:
        try:
            Logger.error(line)
        except Exception:                          # noqa: BLE001
            return
    _PENDING_ERRORS = []


def _log_splash_failure(exc):
    """卡片创建失败必须留痕：异常类型 + Win32 GetLastError。

    以前只有 DONGYU_SPLASH_DEBUG=1 才写文件，结果用户报「没有启动卡片」时
    日志里什么都查不到。现在无条件写：先试 Logger，失败再落临时文件。
    """
    import traceback
    try:
        last_err = ctypes.get_last_error()
    except Exception:                              # noqa: BLE001
        last_err = 0
    detail = (f"启动卡片创建失败：{type(exc).__name__}: {exc}；"
              f"GetLastError={last_err}")
    _PENDING_ERRORS.append(detail)
    _PENDING_ERRORS.append(traceback.format_exc().strip())
    try:
        from core.logger import Logger
        Logger.error(detail)
        Logger.error(traceback.format_exc())
    except Exception:                              # noqa: BLE001
        pass
    try:
        import tempfile
        with open(os.path.join(tempfile.gettempdir(), "ddsplash.log"),
                  "a", encoding="utf-8") as f:
            f.write(f"[{detail}]\n{traceback.format_exc()}\n")
    except OSError:
        pass


def show_early_splash():
    """尽量早地显示启动画面；失败返回 None（绝不阻断启动）。"""
    if os.environ.get("DONGYU_SPLASH_FAIL") == "1":
        # 自检开关：模拟卡片创建失败，验证「日志留痕 + Qt 兜底画面」
        _log_splash_failure(OSError("模拟失败（DONGYU_SPLASH_FAIL=1）"))
        return None
    try:
        _ensure_dpi_aware()
        return EarlySplash().show()
    except Exception as e:                         # noqa: BLE001
        _log_splash_failure(e)
        return None


class SplashThread:
    """把启动卡片放到**自己的线程**里，并在该线程跑消息泵。

    为什么需要（第 150 轮，plus 实测）：
    - 卡片窗口属于创建它的线程；`DestroyWindow` 只能同线程调用。
    - plus 的主线程被 pywebview 的 .NET 消息循环占住（实为阻塞等待），
      根本不处理这个窗口的消息：跨线程 `ShowWindow` 会卡死调用方，
      `PostMessage(WM_CLOSE)` 永远没人处理。
    - 于是把窗口、绘制、销毁都放进专用线程，关闭 = `PostThreadMessage(WM_QUIT)`，
      线程退出前在同线程 `close()`，干净且不依赖别的线程。

    lite 不用这套：它的 Qt 主循环会处理所有同线程窗口的消息，行为不变。
    """

    def __init__(self):
        self.splash = None
        self.thread_id = None
        self._ready = threading.Event()

    def start(self):
        t = threading.Thread(target=self._run, name="splash", daemon=True)
        t.start()
        self._ready.wait(3.0)
        return self

    def _run(self):
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT]
        u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT, wintypes.UINT]
        try:
            self.thread_id = k32.GetCurrentThreadId()
            self.splash = EarlySplash().show()
            # 先给本线程建出消息队列，否则 PostThreadMessage 会丢
            msg = wintypes.MSG()
            u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        except Exception:                      # noqa: BLE001 - 卡片失败不阻断启动
            self.splash = None
        finally:
            self._ready.set()

        if self.splash is None:
            return

        msg = wintypes.MSG()
        while True:
            r = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r in (0, -1):
                break
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

        try:
            self.splash.close()
        except Exception:                      # noqa: BLE001
            pass

    def set_progress(self, value):
        if self.splash is not None:
            try:
                self.splash.set_progress(value)
            except Exception:                  # noqa: BLE001
                pass

    def close(self):
        if self.thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(
                    self.thread_id, 0x0012, 0, 0)      # WM_QUIT
            except Exception:                      # noqa: BLE001
                pass


def show_early_splash_threaded():
    """线程版启动卡片（plus 用）。失败返回 None。"""
    try:
        s = SplashThread().start()
        return s if s.splash is not None else None
    except Exception:                          # noqa: BLE001
        return None
