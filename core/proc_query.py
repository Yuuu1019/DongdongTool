"""
启动器 / 游戏目标进程的路径解析、校验与运行状态查询。

设计要点：
- 面向电脑小白：输入可以是「进程名」（notepad / notepad.exe）也可以是
  「完整路径」（C:\\Games\\foo.exe），本模块统一归一化。
- **存档字段 launcher_process / game_process 始终只保存进程名**，
  绝不保存完整路径——检测器是拿这个字段和 psutil 的进程名做比对的，
  存路径会导致永远匹配不上（这是本模块存在的首要原因）。
  用户选择的完整路径另存在 launcher_path / game_path，仅用于展示与校验。
- 只读取进程列表，**从不启动、结束或强制终止任何进程**。
- 所有对外文本都不暴露 PID、进程句柄、EXE 完整路径等技术细节。
"""

import os
import time
from collections import deque

try:
    import psutil
except Exception:  # pragma: no cover - 环境无 psutil 时降级
    psutil = None

# 状态取值（面向用户展示，不暴露技术细节）
ST_EMPTY = "未配置"
ST_NOT_FOUND = "文件不存在"
ST_RUNNING = "正在运行"
ST_STOPPED = "未运行"
ST_UNKNOWN = "无法检测"

_PATH_SEPS = ("\\", "/")

# 本进程 pid：枚举窗口时排除自己（含自己的对话框），否则「前台」永远是自己
_SELF_PID = os.getpid()


def split_proc_field(text):
    """把「附加进程」这类分号分隔字段拆成列表，去空白、去空项、保序去重。"""
    if not text:
        return []
    out = []
    for part in str(text).split(";"):
        name = part.strip()
        if name and name not in out:
            out.append(name)
    return out


def is_path_like(value):
    """判断输入是否像一条文件路径（含分隔符或盘符）。"""
    if not value:
        return False
    v = str(value).strip()
    if any(sep in v for sep in _PATH_SEPS):
        return True
    return len(v) >= 2 and v[1] == ":"


def normalize_proc_name(value):
    """
    归一化：路径取文件名，进程名补齐 .exe 判断交给匹配层。
    返回纯进程名字符串；空输入返回空串。
    注意：只做字符串处理，不访问磁盘。
    """
    if not value:
        return ""
    v = str(value).strip().strip('"').strip("'")
    if not v:
        return ""
    if is_path_like(v):
        # 同时兼容 / 与 \ 两种分隔符
        v = v.replace("/", "\\")
        v = v.rstrip("\\")
        v = v.split("\\")[-1]
    return v.strip()


def _safe_exe_basename(path):
    """从路径得到可执行文件名的小写形式（用于和进程名比对）。"""
    return normalize_proc_name(path).lower()


def validate_target(value):
    """
    校验单个输入项。

    返回 dict：
      ok        bool  是否可用（未配置不算错误，ok=True）
      kind      str   empty / name / path
      name      str   归一化后的进程名（用于存档与检测）
      status    str   面向用户的状态
      message   str   面向用户的说明（可为空）
      suggestion str  处理建议（可为空）
    """
    raw = (value or "").strip()
    if not raw:
        return {
            "ok": True, "kind": "empty", "name": "",
            "status": ST_EMPTY, "message": "", "suggestion": "",
        }

    name = normalize_proc_name(raw)
    if not name:
        return {
            "ok": False, "kind": "name", "name": "",
            "status": ST_UNKNOWN,
            "message": "看不懂这个内容，没法识别成程序名。",
            "suggestion": "点「浏览」直接选择程序文件，最省事。",
        }

    if is_path_like(raw):
        if os.path.isfile(raw):
            return {
                "ok": True, "kind": "path", "name": name,
                "status": ST_STOPPED, "message": "", "suggestion": "",
            }
        return {
            "ok": False, "kind": "path", "name": name,
            "status": ST_NOT_FOUND,
            "message": f"找不到这个文件：{os.path.basename(raw)}",
            "suggestion": "文件可能被移动、改名或卸载了。请重新「浏览」选择正确的程序。",
        }

    return {
        "ok": True, "kind": "name", "name": name,
        "status": ST_STOPPED, "message": "", "suggestion": "",
    }


def _toolhelp_names():
    """Toolhelp32 快照 → {pid: 进程名小写}。

    不需要 OpenProcess，所以杀软 / 反作弊保护的进程也能拿到名字。
    这是「任何机器上都检测得到」的兜底数据源。
    """
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        MAX_PATH = 260

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * MAX_PATH),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return {}
        out = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile:
                    out[int(entry.th32ProcessID)] = str(entry.szExeFile).lower()
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return {}


def query_image_path(pid):
    """只读取某 pid 的 exe 路径；读不到返回空串。

    用 PROCESS_QUERY_LIMITED_INFORMATION：普通权限也能查同用户下以管理员
    运行的进程，是 psutil 拿不到路径时的第二选择。
    """
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return buf.value
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ""


def windowed_processes():
    """当前有可见窗口的进程：[(pid, 标题, 层序, 是否前台)]，按层序从前往后。"""
    try:
        _refresh_window_cache()
        titles = _WINDOW_CACHE["titles"]
        zmap = _WINDOW_CACHE["z"]
        top = _WINDOW_CACHE["top_pid"]
        out = [(pid, title, zmap.get(pid, 9999), pid == top)
               for pid, title in titles.items()]
        out.sort(key=lambda item: item[2])
        return out
    except Exception:
        return []


def _iter_running_names():
    """
    取当前运行中的进程名集合（小写）。

    两条路合并：
      1. psutil 逐条读，单条失败只跳过那一条（绝不整批放弃）；
      2. Toolhelp32 快照兜底 —— 它不需要 OpenProcess，连杀软/反作弊保护的
         进程也能拿到名字，是「任何机器上都检测得到」的最后一道保险。
    整体失败才向上抛出，由调用方决定怎么降级。
    """
    if psutil is None:
        raise RuntimeError("psutil 不可用")

    names = set()
    for proc in psutil.process_iter(["name"]):
        try:
            info = getattr(proc, "info", None)
            n = info.get("name") if isinstance(info, dict) else None
            if not n:
                n = proc.name()
        except Exception:
            # AccessDenied / NoSuchProcess / ZombieProcess 等：只跳过这一条
            continue
        if n:
            names.add(str(n).lower())
    names.update(_toolhelp_names().values())
    return names


def query_status(values):
    """
    查询一组目标的运行状态。

    values: 进程名或路径的列表
    返回 list[dict]，每项含 raw / name / status / running / message / suggestion。
    只读，绝不启动或结束进程。
    """
    results = []
    if not values:
        return results

    try:
        running = _iter_running_names()
        query_error = None
    except Exception as e:
        running = set()
        query_error = str(e)

    for raw in values:
        item = validate_target(raw)
        name = item["name"]

        if item["kind"] == "empty":
            results.append({
                "raw": raw, "name": "", "status": ST_EMPTY,
                "running": False, "message": item["message"],
                "suggestion": item["suggestion"],
            })
            continue

        if not item["ok"]:
            results.append({
                "raw": raw, "name": name, "status": item["status"],
                "running": False, "message": item["message"],
                "suggestion": item["suggestion"],
            })
            continue

        if query_error:
            results.append({
                "raw": raw, "name": name, "status": ST_UNKNOWN,
                "running": False,
                "message": "暂时查不到运行状态。",
                "suggestion": "可以稍后再试；不影响已经配置好的自动化。",
            })
            continue

        target = name.lower()
        is_running = target in running or (
            not target.endswith(".exe") and target + ".exe" in running
        )
        results.append({
            "raw": raw, "name": name,
            "status": ST_RUNNING if is_running else ST_STOPPED,
            "running": is_running,
            "message": "" if is_running else "程序当前没有运行。",
            "suggestion": "" if is_running else "先把游戏或启动器打开，这里就会显示「正在运行」。",
        })

    return results


def friendly_summary(results):
    """
    把查询结果压成一句面向小白的话。
    不出现进程名以外的技术细节（不给 PID、不给完整路径）。
    """
    if not results:
        return "还没配置要检测的程序。"

    valid = [r for r in results if r["name"]]
    if not valid:
        return "还没配置要检测的程序。"

    running = [r["name"] for r in valid if r["running"]]
    bad = [r for r in valid if r["status"] == ST_NOT_FOUND]

    parts = []
    if running:
        parts.append("、".join(running) + " 正在运行")
    if bad:
        parts.append("、".join(r["name"] for r in bad) + " 找不到文件")
    if not parts:
        stopped = [r["name"] for r in valid if r["status"] == ST_STOPPED]
        parts.append(("、".join(stopped) + " 未运行") if stopped else "暂时无法确定状态")
    return "；".join(parts)


def _default_title_resolver(pid):
    """
    best-effort 取某 pid 主窗口标题（帮助小白判断是哪个程序）。

    用 ctypes 直接调 user32，不依赖 pywin32 —— 本项目的运行环境没有 pywin32，
    旧实现（import win32gui）在这里永远返回空串，等于窗口标题这一列白给。

    窗口枚举是整表扫描，按 pid 逐个扫会是 O(进程数 × 窗口数)，
    所以整表结果缓存 1 秒：一次扫描只付一次 EnumWindows 的钱。
    拿不到就返回空串，**绝不抛错**。
    """
    try:
        _refresh_window_cache()
        return _WINDOW_CACHE["titles"].get(pid, "")
    except Exception:
        return ""


def window_meta(pid):
    """返回某 pid 的窗口元数据 {"z": 层序, "foreground": 是否前台窗口}。

    z 是 EnumWindows 的遍历序号：0 = 最上层（离用户最近），数字越大越靠后。
    这正是任务管理器「应用」那一栏的顺序，用户切到哪个游戏，它就在最上面。
    没有窗口的进程返回 {}。
    """
    try:
        _refresh_window_cache()
        if pid not in _WINDOW_CACHE["titles"]:
            return {}
        z = _WINDOW_CACHE["z"].get(pid, 9999)
        fg = _WINDOW_CACHE["foreground"]
        titles = _WINDOW_CACHE["titles"]
        # 前台窗口可能是「我们自己的对话框」，也可能是一个没标题的窗口；
        # 这两种情况都不能让列表一条「前台」都没有 —— 那就退而认最上层的那个。
        anchor = fg if fg in titles else _WINDOW_CACHE["top_pid"]
        try:
            recent = _RECENT_FOREGROUND.index(pid)
        except ValueError:
            recent = 999
        return {
            "z": z,
            "foreground": pid == anchor and pid not in _WINDOW_CACHE["minimized"],
            "recent": recent,
            "minimized": pid in _WINDOW_CACHE["minimized"],
        }
    except Exception:
        return {}


# 窗口缓存：{"ts": 上次枚举时间, "titles": {pid: 标题}, "z": {pid: 层序},
#          "foreground": pid, "top_pid": 层序最靠前的 pid}
_WINDOW_CACHE = {"ts": 0.0, "titles": {}, "z": {}, "foreground": 0,
                 "top_pid": 0, "minimized": set()}

# 最近用过的前台进程（新→旧）。列表打开时我们自己的对话框会抢走前台，
# 只靠 GetForegroundWindow 会丢掉「用户刚才在用什么」，这里补一份短期记忆。
_RECENT_FOREGROUND = deque(maxlen=8)
_TITLE_CACHE_TTL = 1.0

# 桌面壳 / UWP 幽灵窗口：标题对用户没意义，还会抢走真正的窗口标题
_SHELL_WINDOW_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow", "IME",
}

WS_EX_TOOLWINDOW = 0x00000080
GWL_EXSTYLE = -20


def _refresh_window_cache():
    now = time.monotonic()
    if now - _WINDOW_CACHE["ts"] <= _TITLE_CACHE_TTL:
        return
    titles, zmap, foreground, minimized = _enum_windows()
    _WINDOW_CACHE["minimized"] = minimized
    if foreground and foreground != _SELF_PID:
        try:
            _RECENT_FOREGROUND.remove(foreground)
        except ValueError:
            pass
        _RECENT_FOREGROUND.appendleft(foreground)
    _WINDOW_CACHE["titles"] = titles
    _WINDOW_CACHE["z"] = zmap
    _WINDOW_CACHE["foreground"] = foreground
    _WINDOW_CACHE["top_pid"] = min(zmap, key=zmap.get) if zmap else 0
    _WINDOW_CACHE["ts"] = now


def _enum_windows():
    """一次 EnumWindows，按 Z 序（最上层在前）收集 {pid: 标题} 与层序。

    返回 (titles, zmap, foreground_pid)；失败返回 ({}, {}, 0)。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                    ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL

        foreground_hwnd = user32.GetForegroundWindow()
        fg_pid = wintypes.DWORD(0)
        if foreground_hwnd:
            user32.GetWindowThreadProcessId(foreground_hwnd, ctypes.byref(fg_pid))

        titles = {}
        zmap = {}
        minimized = set()
        z = 0

        def _collect(hwnd, _lparam):
            nonlocal z
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = (buf.value or "").strip()
                if not title:
                    return True
                # 工具窗（托盘气泡、隐藏面板）不算主窗口
                if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                    return True
                cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls, 256)
                if cls.value in _SHELL_WINDOW_CLASSES:
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value and pid.value != _SELF_PID:
                    # ★ 自己和自己的对话框不参与层序：用户打开选择列表时，
                    #   前台窗口就是这个列表，不排除的话「前台」永远轮不到游戏。
                    if user32.IsIconic(hwnd):
                        # 最小化的窗口记下标题（用户还得认得出它），但不占层序。
                        # 旧实现直接跳过，结果刚最小化的浏览器掉进后台组，
                        # 用户以为软件把它当成没运行。
                        minimized.add(pid.value)
                        titles.setdefault(pid.value, title)
                        return True
                    z += 1
                    if pid.value not in titles:
                        titles[pid.value] = title
                        zmap[pid.value] = z
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_collect), 0)
        # 同一进程既有可见窗口又有最小化窗口时，它不算最小化
        minimized -= set(zmap)
        return titles, zmap, fg_pid.value, minimized
    except Exception:
        return {}, {}, 0, set()

def _window_rank(cand):
    """有窗口的候选排前面，其次按层序（越小越靠前）。"""
    return (0 if cand.get("title") else 1, cand.get("z", 9999))


def scan_running_processes(title_resolver=None):
    """
    枚举当前可访问的运行进程，返回候选列表（已去重、按名称排序）。

    每个候选 dict：
      name        str   进程名（含 .exe），用于检测字段 launcher_process / game_process
      exe         str   可执行文件完整路径；无法读取时为空串
      accessible  bool  路径确实存在且可读（用于判断是否自动填入路径字段）
      title       str   主窗口标题（best-effort），拿不到时为空串——帮助小白判断是哪个程序

    只读，绝不启动 / 结束 / 终止任何进程。
    无权限或已退出的进程会被跳过，不影响其它进程枚举。
    """
    if psutil is None:
        raise RuntimeError("psutil 不可用")

    if title_resolver is None:
        title_resolver = _default_title_resolver

    seen = {}
    seen_pids = set()
    # ★ 只按 pid / name 迭代：psutil 在 process_iter 里带 "exe" 时，只要某个进程
    #   的 exe 读不到（AccessDenied，常见于杀软/提权进程），整条记录会抛异常，
    #   我们就得跳过它——用户会发现自己明明开着的游戏不在列表里。
    #   名字几乎总是可读的，路径单独 try，读不到就留空。
    for proc in psutil.process_iter(["pid", "name"]):
        pid = None
        try:
            info = getattr(proc, "info", None)
            if isinstance(info, dict):
                name = info.get("name")
                pid = info.get("pid")
            else:
                name = proc.name()
        except Exception:
            # AccessDenied / NoSuchProcess 等：跳过，绝不中断整个扫描
            continue
        if not name:
            continue
        name = normalize_proc_name(name)
        if not name:
            continue
        if pid is not None:
            seen_pids.add(pid)

        raw_exe = None
        try:
            exe_getter = getattr(proc, "exe", None)
            if callable(exe_getter):
                raw_exe = exe_getter()
            elif isinstance(info, dict):
                raw_exe = info.get("exe")
        except Exception:
            # 提权进程 / 已退出：路径读不到不影响「它正在运行」这个事实
            raw_exe = None

        # ★ 进程随时可能退出：exe 读不到 / 路径无法访问都按「无路径」处理，
        #   绝不把读不到的路径塞进字段（否则检测永远匹配不上，还会误导用户）。
        exe = raw_exe or ""
        accessible = bool(exe) and os.path.isfile(exe)
        if not accessible:
            exe = ""

        title = ""
        meta = {}
        if pid is not None:
            try:
                title = title_resolver(pid) or ""
            except Exception:
                title = ""
            try:
                meta = window_meta(pid)
            except Exception:
                meta = {}

        key = (name.lower(), exe.lower())
        if not exe:
            # 读不到路径的实例按进程名并入已有条目，否则同一个程序会出现两行
            # （一行有路径没窗口，一行有窗口没路径），用户不知道该选哪个。
            for known in seen:
                if known[0] == key[0]:
                    key = known
                    break
        entry = {
            "name": name,
            "exe": exe,
            "accessible": bool(accessible),
            "title": title,
            # 层序 / 前台标记：选择器按「前台优先」排序用；没有窗口时 z 排到最后
            "z": meta.get("z", 9999),
            "foreground": bool(meta.get("foreground")),
            "recent": meta.get("recent", 999),
            "minimized": bool(meta.get("minimized")),
        }

        prev = seen.get(key)
        if prev is None:
            seen[key] = entry
        elif _window_rank(entry) < _window_rank(prev):
            # ★ 同名同路径的多个实例（Electron / Chromium 一堆子进程）：
            #   必须留**有窗口**的那个。留错的话标题和「前台」标记会挂在一个
            #   没有窗口的子进程上，用户在那个进程里永远看不到自己的程序。
            if not entry["exe"] and prev["exe"]:
                entry["exe"] = prev["exe"]
                entry["accessible"] = prev["accessible"]
            seen[key] = entry

    # ★ 兜底：有窗口但 psutil 一条都读不到的进程（提权 / 被反作弊保护），
    #   用 Toolhelp 快照 + QueryFullProcessImageName 补进来。
    #   游戏开着却不在列表里，是最不能接受的失败。
    missing = [row for row in windowed_processes() if row[0] not in seen_pids]
    if missing:
        by_pid = _toolhelp_names()
        for pid, title, z, is_fg in missing:
            name = normalize_proc_name(by_pid.get(pid, ""))
            if not name:
                continue
            path = query_image_path(pid)
            accessible = bool(path) and os.path.isfile(path)
            if not accessible:
                path = ""
            key = (name.lower(), path.lower())
            if key in seen:
                continue
            seen[key] = {
                "name": name,
                "exe": path,
                "accessible": accessible,
                "title": title,
                "z": z,
                "foreground": bool(is_fg),
            }

    items = sorted(seen.values(), key=lambda c: c["name"].lower())
    return items


def candidate_to_fields(candidate, kind):
    """
    把扫描候选映射到档案字段。kind ∈ {'launcher', 'game'}。

    返回 (process_name, exe_path)：
      - process_name → 检测字段（launcher_process / game_process），**只存进程名**
      - exe_path     → 路径字段（launcher_path / game_path），**只存完整路径**

    关键约束：两者绝不可混——完整路径绝不能进只接受进程名的检测字段。
    候选无可访问路径时 exe_path 返回 ""（调用方应改用「浏览」选文件）。
    """
    name = normalize_proc_name(candidate.get("name", ""))
    exe = candidate.get("exe", "") or ""
    if not candidate.get("accessible", False):
        exe = ""
    return name, exe


def build_targets(launcher_process="", game_process="", extra_processes=""):
    """把档案的三个字段合成待查询列表（保持与检测器一致的拼接顺序）。"""
    targets = []
    if launcher_process:
        targets.append(launcher_process)
    if game_process:
        targets.append(game_process)
    for name in split_proc_field(extra_processes):
        targets.append(name)
    return targets
