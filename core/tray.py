"""托盘（plus）：Shell_NotifyIcon + 自建消息泵。

菜单与文案对齐 lite（ui/main_window.py 的托盘）：
  打开主界面 / ── / 状态行（禁用） / ▶ 启动监控|■ 停止监控 / ── / 完全退出
tooltip 对齐 lite：`{app} · 未监控` / `{app} · 监控中`。
菜单每次右键重建、文本取自 labels_provider()，所以切换语言/监控状态立即生效。
气泡对齐 lite 的 Notifier.notify（第 186 轮）：NOTIFYICONDATAW + NIM_MODIFY +
NIF_INFO，文案随语言实时取，同 title|message 3 秒内去重。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import threading
import time

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

LRESULT = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wt.HWND, wt.HMENU,
                                   wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.CallWindowProcW.restype = LRESULT
user32.SendMessageW.restype = LRESULT

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
NIF_INFO = 0x10
NIIF_INFO, NIIF_WARNING, NIIF_ERROR, NIIF_NONE = 0x1, 0x2, 0x3, 0x0
MF_STRING = 0x0
MF_GRAYED = 0x1
MF_SEPARATOR = 0x800
TPM_RIGHTBUTTON = 0x0002

ID_OPEN = 1001
ID_QUIT = 1002
ID_TOGGLE = 1003


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wt.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT,
                             wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class Tray:
    def __init__(self, title="咚咚游戏助手", icon_path="", on_open=None,
                 on_toggle=None, on_quit=None, labels_provider=None):
        self.title = title
        self.icon_path = icon_path
        self.on_open = on_open
        self.on_toggle = on_toggle
        self.on_quit = on_quit
        self.labels_provider = labels_provider
        self.hwnd = None
        self.hicon = None
        self._thread = None
        self._ready = threading.Event()
        self._failed = ""
        self._tooltip = title
        self._lock = threading.Lock()
        # 气泡去重：与 lite core.notifier 同一语义（title|message，3 秒窗口）
        self._balloon_recent = {}
        self._balloon_dedup_sec = 3.0
        self.last_balloon_error = ""

    # ── 对外 ──
    def start(self, timeout=5.0) -> bool:
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return bool(self.hwnd) and not self._failed and self._thread.is_alive()

    @property
    def error(self) -> str:
        return self._failed

    def set_tooltip(self, text: str):
        """更新悬浮提示（NIM_MODIFY / NIF_TIP）。"""
        self._tooltip = text or self.title
        if not self.hwnd:
            return
        with self._lock:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_TIP
            nid.szTip = self._tooltip[:120]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def notify(self, message, title="咚咚游戏助手", icon=NIIF_INFO,
               balloon_icon=None):
        """托盘气泡（NOTIFYICONDATAW + NIM_MODIFY + NIF_INFO）。

        与 lite 的 Notifier 同一去重语义：同 title|message 3 秒内只弹一次。
        szInfoTitle(WCHAR[64]) / szInfo(WCHAR[256]) 由结构体自动截断；
        cbSize 用 ctypes.sizeof 实算，不写死数字。
        失败落 last_balloon_error 并返回 False，不静默吞。
        """
        if not self.hwnd:
            self.last_balloon_error = "托盘窗口未就绪"
            return False

        now = time.time()
        key = f"{title}|{message}"
        if now - self._balloon_recent.get(key, 0) < self._balloon_dedup_sec:
            return False                      # 去重命中：不算失败
        self._balloon_recent[key] = now
        if len(self._balloon_recent) > 30:
            self._balloon_recent = {k: v for k, v in self._balloon_recent.items()
                                    if now - v < 60}

        try:
            with self._lock:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = self.hwnd
                nid.uID = 1
                nid.uFlags = NIF_INFO
                # NIF_INFO 之外还要带 NIF_TIP：否则部分系统会把 tooltip 清空
                nid.uFlags = NIF_INFO | NIF_TIP
                nid.szTip = self._tooltip[:120]
                # ★ 结构体是 WCHAR*N，赋超长串由 ctypes 截断；这里再手动切一刀，
                #   保证不会被 Python 层的 UnicodeEncodeError 打断
                nid.szInfoTitle = str(title or "")[:63]
                nid.szInfo = str(message or "")[:255]
                nid.dwInfoFlags = int(icon)
                if balloon_icon:
                    nid.hBalloonIcon = balloon_icon
                if not shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)):
                    err = kernel32.GetLastError()
                    self.last_balloon_error = f"Shell_NotifyIconW(NIM_MODIFY) 失败 {err}"
                    return False
            self.last_balloon_error = ""
            return True
        except Exception as e:                 # noqa: BLE001
            self.last_balloon_error = f"{type(e).__name__}: {e}"
            return False

    def _labels(self):
        if self.labels_provider:
            try:
                d = self.labels_provider() or {}
                if d:
                    return d
            except Exception:                  # noqa: BLE001
                pass
        return {"open": "打开主界面", "status": "", "toggle": "启动 / 停止监控",
                "quit": "完全退出"}

    # ── 内部 ──
    def _load_icon(self):
        if self.icon_path and os.path.exists(self.icon_path):
            h = user32.LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40)
            if h:
                return h
        return user32.LoadIconW(None, ctypes.c_wchar_p(32512))

    def _run(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = "DongyuTrayWnd"
            wndproc = WNDPROC(self._wndproc)
            self._wndproc_ref = wndproc
            wc = WNDCLASSW()
            wc.lpfnWndProc = wndproc
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            if not user32.RegisterClassW(ctypes.byref(wc)):
                err = kernel32.GetLastError()
                if err != 1410:
                    self._failed = f"RegisterClassW 失败 {err}"
                    self._ready.set()
                    return
            hwnd = user32.CreateWindowExW(0, cls_name, self.title, 0,
                                          0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                self._failed = f"CreateWindowExW 失败 {kernel32.GetLastError()}"
                self._ready.set()
                return
            self.hwnd = hwnd
            self.hicon = self._load_icon()
            self._add_icon()
            self._ready.set()
            msg = wt.MSG()
            # ★ TranslateMessage（无 W 后缀）：user32 没有 TranslateMessageW
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:                 # noqa: BLE001
            self._failed = f"{type(e).__name__}: {e}"
            self._ready.set()

    def _nid(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self._tooltip[:120]
        return nid

    def _add_icon(self):
        nid = self._nid()
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            self._failed = "Shell_NotifyIconW(NIM_ADD) 失败（任务栏可能被策略限制）"

    def _show_menu(self):
        lb = self._labels()
        hmenu = user32.CreatePopupMenu()
        user32.AppendMenuW(hmenu, MF_STRING, ID_OPEN, str(lb.get("open", "")))
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        if lb.get("status"):
            user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, 0, str(lb["status"]))
        user32.AppendMenuW(hmenu, MF_STRING, ID_TOGGLE, str(lb.get("toggle", "")))
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, ID_QUIT, str(lb.get("quit", "")))
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        # SetForegroundWindow 是 TrackPopupMenu 的硬要求，否则点外面菜单不消失
        user32.SetForegroundWindow(self.hwnd)
        user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON, pt.x, pt.y, 0,
                              self.hwnd, None)
        user32.PostMessageW(self.hwnd, 0, 0, 0)
        user32.DestroyMenu(hmenu)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                low = int(lparam) & 0xFFFF
                if low == WM_RBUTTONUP:
                    self._show_menu()
                elif low == WM_LBUTTONDBLCLK and self.on_open:
                    self.on_open()
                return 0
            if msg == WM_COMMAND:
                cmd = int(wparam) & 0xFFFF
                if cmd == ID_OPEN and self.on_open:
                    self.on_open()
                elif cmd == ID_TOGGLE and self.on_toggle:
                    self.on_toggle()
                elif cmd == ID_QUIT:
                    if self.on_quit:
                        self.on_quit()
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                    user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_CLOSE:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:                      # noqa: BLE001
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def find_main_hwnd(title_part="咚咚游戏助手") -> int:
    """按标题找本进程的主窗口（用于显示/隐藏/置前）。"""
    pid = kernel32.GetCurrentProcessId()
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if title_part not in buf.value:
            return True
        wpid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid:
            found.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else 0
