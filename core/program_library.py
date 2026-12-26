"""已安装程序库：给「选择程序」对话框提供「不用先启动程序也能选」的数据源。

三个来源，按可信度排序：
  1. 开始菜单快捷方式（.lnk）——用户眼里的名字就是它，最贴近「桌面上那个图标」；
  2. 注册表 App Paths ——系统登记的 exe 路径；
  3. 注册表卸载项 ——游戏的 DisplayName（中文名）+ DisplayIcon / InstallLocation。

约束：
- 全程只读，不启动任何程序、不写注册表、不改快捷方式。
- 任何单个条目解析失败都跳过，绝不因为一个坏链接让整张列表空掉。
- 只返回 exe 确实存在的条目；路径读不到的一律丢弃（宁可少一条，也不给错目标）。
"""

import os
import struct

try:                                   # 只有 Windows 才有 winreg
    import winreg
except Exception:                      # pragma: no cover - 非 Windows 环境降级
    winreg = None

# 明显不是「用户想监控的程序」的可执行文件
_NOISE_EXE = (
    "unins", "uninstall", "setup", "installer", "install", "update", "updater",
    "vcredist", "redist", "dxsetup", "dxwebsetup", "dotnet", "crashreport",
    "crashpad", "helper", "repair", "elevate",
)

# 明显是「附加组件 / 反作弊 / 运行库」的显示名
_NOISE_DISPLAY = (
    "卸载", "uninstall", "更新", "update", "运行库", "redistributable",
    "runtime", "反作弊", "anticheat", "easyanticheat", "sdk", "driver", "驱动",
    "语言包", "language pack", "插件", "plug-in", "plugin",
)

# 开始菜单快捷方式的搜索根（当前用户 + 所有用户）
def _start_menu_dirs():
    dirs = []
    for env in ("ProgramData", "APPDATA"):
        base = os.environ.get(env, "")
        if base:
            dirs.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    return [d for d in dirs if os.path.isdir(d)]


def _is_noise_exe(exe_name):
    low = exe_name.lower()
    return any(k in low for k in _NOISE_EXE)


def _is_noise_display(display):
    low = (display or "").lower()
    return any(k in low for k in _NOISE_DISPLAY)


# Windows 自己住的地方：系统进程全在这里，摆在列表里只会淹没用户要找的游戏
_SYSTEM_ROOT = (os.environ.get("SystemRoot") or r"C:\Windows").rstrip("\\/").lower()


def is_system_program(exe):
    """判断某个 exe 是不是 Windows 自带组件（System32 / SysWOW64 / WinSxS…）。"""
    path = (exe or "").rstrip("\\/").lower()
    if not path:
        return False
    return path == _SYSTEM_ROOT or path.startswith(_SYSTEM_ROOT + os.sep)


# ────────────────────────── .lnk 解析 ──────────────────────────
def read_lnk_target(path):
    """从 .lnk 里读出目标 exe 路径；读不到返回空串，绝不抛错。

    按 MS-SHLLINK 走：Header(0x4C) → 可选 IDList → LinkInfo。
    LinkInfo 里优先用 Unicode 的 LocalBasePath + CommonPathSuffix，
    没有 Unicode 段再退回 ANSI 版本。UWP / 系统内置应用通常没有
    LocalBasePath，这里直接返回空串由上层过滤。
    """
    try:
        with open(path, "rb") as f:
            data = f.read(64 * 1024)
    except Exception:
        return ""
    if len(data) < 0x4C or data[:4] != b"L\x00\x00\x00":
        return ""

    try:
        flags = struct.unpack_from("<I", data, 0x14)[0]
        pos = 0x4C
        if flags & 0x1:                       # HasLinkTargetIDList
            if pos + 2 > len(data):
                return ""
            size = struct.unpack_from("<H", data, pos)[0]
            pos += 2 + size
        if not (flags & 0x2):                 # HasLinkInfo
            return ""
        if pos + 0x1C > len(data):
            return ""

        link_info_size, link_info_hdr = struct.unpack_from("<II", data, pos)
        link_info_flags = struct.unpack_from("<I", data, pos + 8)[0]
        if not (link_info_flags & 0x1):       # 没有 VolumeIDAndLocalBasePath
            return ""
        if link_info_size < 0x1C or pos + link_info_size > len(data):
            return ""

        base = ""
        if link_info_hdr >= 0x24:
            base_u_off, suffix_u_off = struct.unpack_from("<II", data, pos + 28)
            base = _read_wstr(data, pos + base_u_off) if base_u_off else ""
            if base and suffix_u_off:
                base += _read_wstr(data, pos + suffix_u_off)

        if not base:
            base_off, suffix_off = struct.unpack_from("<II", data, pos + 16)[0], \
                struct.unpack_from("<I", data, pos + 24)[0]
            base = _read_str(data, pos + base_off) if base_off else ""
            if base and suffix_off:
                base += _read_str(data, pos + suffix_off)
        return base
    except Exception:
        return ""


def _read_wstr(data, start):
    """读 UTF-16LE 空串结尾字符串。"""
    if start < 0 or start >= len(data):
        return ""
    end = start
    while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
        end += 2
    return data[start:end].decode("utf-16-le", "ignore")


def _read_str(data, start):
    """读 ANSI（本机代码页）空串结尾字符串。"""
    if start < 0 or start >= len(data):
        return ""
    end = data.find(b"\x00", start)
    if end < 0:
        return ""
    return data[start:end].decode("mbcs", "ignore")


# ────────────────────────── 目录里猜主程序 ──────────────────────────
def guess_main_exe(folder):
    """在一个安装目录里挑最像「主程序」的 exe；挑不到返回空串。

    打分顺序：文件名 == 目录名 > 文件名包含目录名 > 文件体积最大。
    只看第一层，不递归——递归进去会捞到一堆 64 位/32 位子目录里的重复 exe。
    """
    try:
        names = os.listdir(folder)
    except Exception:
        return ""
    folder_key = os.path.basename(folder.rstrip("\\/")).lower().replace(" ", "")
    best, best_score, best_score_size = "", -1, -1
    for name in names:
        if not name.lower().endswith(".exe"):
            continue
        if _is_noise_exe(name):
            continue
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        stem = name[:-4].lower().replace(" ", "")
        score = 3 if stem == folder_key else (2 if folder_key and folder_key in stem else 1)
        try:
            size = os.path.getsize(full)
        except Exception:
            size = 0
        # 分数优先，同分取体积大的
        if score > best_score or (score == best_score and size > best_score_size):
            best, best_score, best_score_size = full, score, size
    return best


# ────────────────────────── 三个数据源 ──────────────────────────
def _scan_start_menu():
    """开始菜单里的 .lnk → (显示名, exe)。显示名用快捷方式文件名，用户最眼熟。"""
    out = []
    for root in _start_menu_dirs():
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                if not fn.lower().endswith(".lnk"):
                    continue
                display = fn[:-4].strip()
                if not display or _is_noise_display(display):
                    continue
                exe = read_lnk_target(os.path.join(dirpath, fn))
                if exe.lower().endswith(".exe") and os.path.isfile(exe):
                    out.append({"display": display, "exe": exe, "source": "startmenu"})
    return out


def _scan_app_paths():
    """HKLM App Paths：系统登记的 exe 路径。"""
    out = []
    if winreg is None:
        return out
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            root = winreg.OpenKey(hive, base)
        except Exception:
            continue
        for i in range(_subkey_count(root)):
            try:
                name = winreg.EnumKey(root, i)
                sub = winreg.OpenKey(root, name)
                exe, _ = winreg.QueryValueEx(sub, "")
            except Exception:
                continue
            exe = str(exe or "").strip().strip('"')
            if not exe.lower().endswith(".exe") or not os.path.isfile(exe):
                continue
            display = name[:-4] if name.lower().endswith(".exe") else name
            if _is_noise_display(display):
                continue
            out.append({"display": display, "exe": exe, "source": "apppath"})
    return out


def _scan_uninstall_entries():
    """注册表卸载项：DisplayName 是中文名，DisplayIcon / InstallLocation 给路径。"""
    out = []
    if winreg is None:
        return out
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, path in roots:
        try:
            root = winreg.OpenKey(hive, path)
        except Exception:
            continue
        for i in range(_subkey_count(root)):
            try:
                sub = winreg.OpenKey(root, winreg.EnumKey(root, i))
            except Exception:
                continue
            display = _reg_str(sub, "DisplayName")
            if not display or _is_noise_display(display):
                continue
            exe = _exe_from_display_icon(_reg_str(sub, "DisplayIcon"))
            if not exe:
                loc = _reg_str(sub, "InstallLocation").strip().strip('"')
                if loc and os.path.isdir(loc):
                    exe = guess_main_exe(loc)
            if not exe or not os.path.isfile(exe) or _is_noise_exe(os.path.basename(exe)):
                continue
            out.append({"display": display, "exe": exe, "source": "registry"})
    return out


def _subkey_count(key):
    try:
        return winreg.QueryInfoKey(key)[0]
    except Exception:
        return 0


def _reg_str(key, name):
    try:
        value, _type = winreg.QueryValueEx(key, name)
        return str(value) if value is not None else ""
    except Exception:
        return ""


def _exe_from_display_icon(value):
    """DisplayIcon 常写成 "C:\\a\\b.exe,0" 或带引号，这里只留 exe 路径。"""
    v = (value or "").strip().strip('"')
    low = v.lower()
    idx = low.find(".exe")
    if idx < 0:
        return ""
    return v[:idx + 4].strip().strip('"')


# ────────────────────────── 对外接口 ──────────────────────────
def scan_installed_programs():
    """枚举「已安装的程序」，返回可直接喂给选择器的候选列表。

    每项：
      name        str   exe 文件名（用于检测字段，只存进程名）
      exe         str   完整路径
      accessible  bool  恒为 True（不存在的不返回）
      title       str   恒为 ""（已安装但没有窗口）
      display     str   给用户看的名字（快捷方式名 / 注册表显示名）
      source      str   startmenu / apppath / registry

    按 exe 路径去重，保留先出现的来源（开始菜单 > App Paths > 卸载项）。
    全程只读，不启动任何程序。
    """
    rows = []
    for scan in (_scan_start_menu, _scan_app_paths, _scan_uninstall_entries):
        try:
            rows.extend(scan())
        except Exception:                  # 单个数据源挂了不影响其它
            continue

    seen = {}
    for row in rows:
        key = os.path.normpath(row["exe"]).lower()
        if key in seen:
            continue
        name = os.path.basename(row["exe"])
        seen[key] = {
            "name": name,
            "exe": row["exe"],
            "accessible": True,
            "title": "",
            "display": row["display"] or name,
            "source": row["source"],
        }
    items = list(seen.values())
    items.sort(key=lambda c: (c["display"].lower(), c["name"].lower()))
    return items
