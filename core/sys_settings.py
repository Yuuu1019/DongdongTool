"""
系统设置读写（分辨率 / ICC 色彩）

执行器与恢复快照系统共用这一层，保证两处的读写行为完全一致。
目前只支持主显示器；ICC 走「写显示器关联表」（core/icc_apply），v2 / v4 都支持。
"""

import ctypes
import os
import sys

from core.logger import Logger

# ══════ 测试进程硬隔离 ══════
def running_under_unittest():
    """当前进程是否在跑自动化测试。

    ★ 真实事故（2026-10-27）：三次全量回归，每次都把开发机主显示器
      从 2560x1440@165Hz 切成 1920x1080@180Hz，最后一次恢复时
      「显示器已断开」，原分辨率丢失。
      漏网路径是**自动恢复**（core/snapshot._apply → 本模块 set_resolution），
      它不经过 executor 的 DONGYU_DRY_RUN 分支；测试里 patch 的范围
      盖不住后台线程/其它调用方，因此不能只靠测试自觉。
      这里做最后一道闸：测试进程一律不碰真实显示设置。

    三种跑法都要认出来，否则换个跑法就又漏：
      python -m unittest ...   → argv[0] 是 .../unittest/__main__.py
      pytest / py.test         → argv[0] 是 pytest 入口
      python tests/test_x.py   → __main__.__file__ 落在 tests/ 下
    """
    argv0 = (sys.argv[0] or "").replace("\\", "/").lower()
    if "unittest" in argv0 or "pytest" in argv0 or "py.test" in argv0:
        return True

    main_mod = sys.modules.get("__main__")
    main_file = (getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if "/tests/" in main_file or main_file.startswith("tests/"):
        return True

    return os.environ.get("DONGYU_TEST_MODE") == "1"


def write_blocked_reason():
    """返回拦截原因；None 表示允许真实写入。"""
    if os.environ.get("DONGYU_DRY_RUN"):
        return "演练模式"
    # 环境变量排在最前：它是进程级的，泄漏的 sys.argv 补丁绕不过去。
    # （2026-11-06 事故：_enter_production_like 对全局 sys.argv 打补丁，
    #   一次没恢复干净就让后面所有测试的真实写入闸失效，分辨率被改坏。）
    if os.environ.get("DONGYU_TEST_MODE") == "1":
        return "测试进程"
    if running_under_unittest():
        return "测试进程"
    return None


# ── Win32 原型声明（避免 64 位句柄截断）──
def _init_prototypes():
    """声明 ICC 相关 Win32 函数的原型；成功返回 True，失败返回 False。

    64 位下句柄/指针必须按指针宽度声明（c_void_p），否则 ctypes 默认
    c_int 会把 HDC 高位截断，后续 SetICMProfileW/ReleaseDC 拿到错句柄。
    与 core/actions.py 的 _icc_api_ready 保持同一套口径。
    """
    try:
        user32 = ctypes.windll.user32
        user32.EnumDisplaySettingsW.restype = ctypes.c_int
        user32.EnumDisplaySettingsW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p
        ]
        user32.ChangeDisplaySettingsW.restype = ctypes.c_long
        user32.ChangeDisplaySettingsW.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.PostMessageW.restype = ctypes.c_int
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t
        ]

        gdi32 = ctypes.windll.gdi32
        gdi32.GetICMProfileW.restype = ctypes.c_int
        gdi32.GetICMProfileW.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_wchar_p
        ]
        gdi32.SetICMProfileW.restype = ctypes.c_int
        gdi32.SetICMProfileW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        return True
    except Exception:
        return False


_ICC_PROTOS_OK = _init_prototypes()


def icc_api_ready():
    """ICC Win32 原型是否就绪（与 core/actions.py::_icc_api_ready 同口径）。"""
    return _ICC_PROTOS_OK


# ══════ 分辨率 ══════
class DEVMODE(ctypes.Structure):
    _fields_ = [("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_ushort),
                ("dmDriverVersion", ctypes.c_ushort),
                ("dmSize", ctypes.c_ushort),
                ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_ulong),
                ("dmOrientation", ctypes.c_short),
                ("dmPaperSize", ctypes.c_short),
                ("dmPaperLength", ctypes.c_short),
                ("dmPaperWidth", ctypes.c_short),
                ("dmScale", ctypes.c_short),
                ("dmCopies", ctypes.c_short),
                ("dmDefaultSource", ctypes.c_short),
                ("dmPrintQuality", ctypes.c_short),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort),
                ("dmBitsPerPel", ctypes.c_ulong),
                ("dmPelsWidth", ctypes.c_ulong),
                ("dmPelsHeight", ctypes.c_ulong),
                ("dmDisplayFlags", ctypes.c_ulong),
                ("dmDisplayFrequency", ctypes.c_ulong)]


def parse_resolution(param: str):
    """解析 '1920x1080' → (w, h)；非法返回 None（保持旧契约，调用方众多）。"""
    if not param:
        return None
    try:
        parts = param.lower().split("x")
        if len(parts) != 2:
            return None
        w, h = int(parts[0]), int(parts[1])
        if w <= 0 or h <= 0:
            return None
        return w, h
    except Exception:
        return None


def parse_resolution_full(param: str):
    """解析 '1920x1080' 或 '1920x1080@144' → (w, h, hz)，hz 为 int 或 None。

    非法返回 None。兼容中文乘号 × / ＊ 与多余空格；
    '1920x1080x60'（用 x 分隔的第三维）按非法处理，避免与刷新率 @ 语法混淆。
    """
    if not param:
        return None
    import re
    m = re.match(
        r"^\s*(\d+)\s*[x×＊]\s*(\d+)\s*(?:@\s*(\d+))?\s*$",
        param.lower(),
    )
    if not m:
        return None
    try:
        w, h = int(m.group(1)), int(m.group(2))
        hz = int(m.group(3)) if m.group(3) else None
    except Exception:
        return None
    if w <= 0 or h <= 0 or (hz is not None and hz <= 0):
        return None
    return w, h, hz


# 常见刷新率（升序）。档位优先取这些里被显示器支持的；最大的档位永远是
# 该分辨率「实测支持的最高刷新率」——由 refresh_rate_presets 强制纳入。
COMMON_HZ = [60, 75, 120, 144, 165, 180, 200, 240, 360]


def refresh_rate_presets(w, h):
    """返回某分辨率可选的刷新率档位（升序，最多 5 个）。

    规则：
      - 取 COMMON_HZ 中「该分辨率支持」的项作为常用档；
      - 强制纳入该分辨率支持的最高刷新率，并作为最大档（满足「最大的一定是
        检测到的电脑设置的最大刷新率」）；
      - 不足 5 个时，从支持列表升序补足到 5 个；超过 5 个时去掉「非最大」的
        最大项，始终保留最大刷新率。
    读取失败 / 该分辨率不支持时返回空列表。
    """
    modes = list_modes(w, h)
    if not modes:
        return []
    supported = sorted({m["hz"] for m in modes})
    max_hz = supported[-1]
    common = [hz for hz in COMMON_HZ if hz in supported]

    merged = sorted(set(common) | {max_hz})
    # 补足到 5 个（从支持列表升序取尚未纳入的）
    for hz in supported:
        if len(merged) >= 5:
            break
        if hz not in merged:
            merged.append(hz)
    merged = sorted(set(merged))
    # 确保最大刷新率始终在列表中
    if max_hz not in merged:
        merged.append(max_hz)
        merged = sorted(set(merged))
    # 超过 5 个：去掉「非最大」里最大的，直到 <=5（最大刷新率永远保留）
    while len(merged) > 5 and max_hz in merged:
        removable = [hz for hz in merged if hz != max_hz]
        if not removable:
            break
        merged.remove(max(removable))
    return merged


def get_current_resolution():
    """当前主显示器模式 {'w','h','hz','bpp'}；失败返回 None"""
    try:
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        user32 = ctypes.windll.user32
        if not user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            return None
        return {
            "w": dm.dmPelsWidth,
            "h": dm.dmPelsHeight,
            "hz": dm.dmDisplayFrequency,
            "bpp": dm.dmBitsPerPel,
        }
    except Exception:
        return None


def _find_mode(w, h, hz=None):
    """枚举显示模式，返回匹配 w×h（可选 hz）的模式；找不到返回 None"""
    try:
        user32 = ctypes.windll.user32
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        i = 0
        fallback = None
        while user32.EnumDisplaySettingsW(None, i, ctypes.byref(dm)):
            if dm.dmPelsWidth == w and dm.dmPelsHeight == h:
                if hz is None or dm.dmDisplayFrequency == hz:
                    return {
                        "w": dm.dmPelsWidth,
                        "h": dm.dmPelsHeight,
                        "hz": dm.dmDisplayFrequency,
                        "bpp": dm.dmBitsPerPel,
                    }
                if fallback is None:
                    fallback = {
                        "w": dm.dmPelsWidth,
                        "h": dm.dmPelsHeight,
                        "hz": dm.dmDisplayFrequency,
                        "bpp": dm.dmBitsPerPel,
                    }
            i += 1
        return fallback
    except Exception:
        return None


def list_modes(w=None, h=None):
    """枚举主显示器支持的模式（只读）；可按分辨率过滤。

    读取失败返回空列表，调用方不得把空列表当成「没有更高刷新率」。
    """
    modes = []
    try:
        user32 = ctypes.windll.user32
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        i = 0
        while user32.EnumDisplaySettingsW(None, i, ctypes.byref(dm)):
            if (w is None or dm.dmPelsWidth == w) and (h is None or dm.dmPelsHeight == h):
                modes.append({
                    "w": dm.dmPelsWidth,
                    "h": dm.dmPelsHeight,
                    "hz": dm.dmDisplayFrequency,
                    "bpp": dm.dmBitsPerPel,
                })
            i += 1
    except Exception:
        return []
    return modes


def preferred_hz(w, h, prefer_hz=None):
    """目标分辨率支持的刷新率里，优先沿用 prefer_hz，否则取最高。

    用于「只改分辨率、不改刷新率」的场景：避免 hz 传 None 时被
    EnumDisplaySettingsW 枚举顺序带到最低/默认刷新率（典型为 60Hz）。
    目标分辨率根本不支持时返回 None。
    """
    modes = list_modes(w, h)
    if not modes:
        return None
    hz_set = {m["hz"] for m in modes}
    if prefer_hz in hz_set:
        return prefer_hz
    return max(m["hz"] for m in modes)


def set_resolution(w, h, hz=None):
    """切换主显示器分辨率。

    hz 为 None 时：沿用目标分辨率支持的当前刷新率，若不支持则取该分辨率
    最高刷新率——绝不会悄悄降到最低刷新率。这是修复「高刷显示器被降级到
    60Hz」类问题的关键：此前 hz=None 会命中枚举到的第一个模式（常是 60Hz）。
    """
    blocked = write_blocked_reason()
    if blocked:
        # 硬隔离必须在最前面：连 _find_mode 都不用跑，杜绝任何写入可能
        Logger.info(
            f"[{blocked}] 跳过真实分辨率写入：{w}x{h}@{hz if hz else '自动'}Hz"
        )
        return True, f"{blocked}：已跳过真实显示设置写入（{w}x{h}）"

    if hz is None:
        cur = get_current_resolution()
        prefer = cur["hz"] if cur else None
        hz = preferred_hz(w, h, prefer)
        if hz is None:
            return False, f"你的显示器不支持 {w}x{h} 这个分辨率，请换一个分辨率。"

    mode = _find_mode(w, h, hz)
    if mode is None:
        return False, f"你的显示器不支持 {w}x{h} 这个分辨率，请换一个分辨率。"

    try:
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        dm.dmPelsWidth = mode["w"]
        dm.dmPelsHeight = mode["h"]
        dm.dmDisplayFrequency = mode["hz"]
        dm.dmBitsPerPel = mode["bpp"]
        # DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY | DM_BITSPERPEL
        dm.dmFields = 0x80000 | 0x100000 | 0x400000 | 0x40000

        result = ctypes.windll.user32.ChangeDisplaySettingsW(
            ctypes.byref(dm), 1
        )
        if result == 0:
            return True, f"已切换到 {mode['w']}x{mode['h']}@{mode['hz']}Hz"
        Logger.error(f"ChangeDisplaySettingsW 返回错误码 {result}")
        return False, "切换分辨率失败。请重试，或换一个分辨率再试。"
    except Exception as e:
        Logger.error(f"set_resolution 异常：{e}")
        return False, "切换分辨率时出错，请重试。详见日志。"


# ══════ ICC 色彩配置 ══════
def get_current_icc():
    """当前显示器 ICC 配置文件路径；读取失败或原型不就绪返回空字符串。

    ★ 优先读显示器关联表（HKCU\\...\\ProfileAssociations\\Display）。
    GetICMProfileW 读的是临时 DC 的关联，在开了「自动管理颜色」(ACM) 的机器上
    永远返回系统默认的 sRGB，跟显示器真正在用的 profile 完全脱节 —— 这也是
    「显示已应用、实际没变」的另一半原因。

    测试进程跳过关联表：那会读到开发机的真实注册表，让断言依赖本机状态。
    """
    if not running_under_unittest():
        try:
            from core import icc_apply
            names = icc_apply.current_profile_names()
            if names:
                return os.path.join(icc_apply.COLOR_DIR, names[0])
        except Exception:  # noqa: BLE001 - 关联表读不到就退回旧接口
            pass
    if not _ICC_PROTOS_OK:
        return ""
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        if not hdc:
            return ""
        try:
            size = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(1024)
            ok = gdi32.GetICMProfileW(hdc, ctypes.byref(size), buf)
            return buf.value if ok else ""
        finally:
            user32.ReleaseDC(0, hdc)
    except Exception:
        return ""


def _same_profile_name(a, b):
    """两个 ICC 路径是否指向同一个配置文件。

    只比文件名：GetICMProfileW 有时给全路径、有时给纯文件名，目录也可能
    因 WOW64 重定向写成 C:\\WINDOWS\\system32 与 C:\\Windows\\System32 两种。
    """
    if not a or not b:
        return False
    return os.path.basename(a).lower() == os.path.basename(b).lower()


def set_icc(path):
    """应用 ICC 配置文件；path 为空字符串时恢复系统默认。

    第 66 轮起只有一条路：写显示器 ICC 关联表（core/icc_apply），v2 / v4 都支持。
    ArgyllCMS 的 dispwin 通路已删除 —— 它只认 v2、中文路径装不上、还会绕过读回
    校验直接改注册表，留着只会制造「显示成功但没变」的假象。
    关联表写不进去就如实返回 (False, 原因)，不再回退到别的接口。
    """
    blocked = write_blocked_reason()
    if blocked:
        Logger.info(f"[{blocked}] 跳过真实 ICC 写入：{path or '（恢复默认）'}")
        return True, f"{blocked}：已跳过真实色彩配置写入"

    # ★ 第 63 轮：正路先走「显示器 ICC 关联表」。
    #   SetICMProfileW 只改临时 DC，ReleaseDC 就失效，对显示器永远无效；
    #   真正决定显示器用哪个 profile 的是 HKCU 下 ProfileAssociations\Display，
    #   而且开着自动管理颜色(ACM)的机器读的是 ICMProfileAC，不是 ICMProfile。
    #   写表 + 读回校验在 core/icc_apply，v2 / v4 都支持。
    apply_reason = ""
    try:
        from core import icc_apply
        if path:
            ok, msg = icc_apply.apply_icc(path)
            if ok:
                Logger.info(f"ICC 已关联到显示器：{path}（{msg}）")
                return True, msg
            apply_reason = msg
            Logger.warn(f"ICC 关联表写入未成功：{msg}")
            # 这些原因是「文件/环境本身不对」，跟 ACM 无关；直接如实返回，
            # 别让旧接口的假成功把它盖成一条误导性的 ACM 提示
            for marker in ("文件不存在", "不是 ICC", "不是显示器用的 ICC",
                           "无法创建 ICC 关联项", "无法确定当前显示器"):
                if marker in msg:
                    return False, msg
        else:
            ok, msg = icc_apply.restore_icc()
            if ok:
                Logger.info(f"ICC 恢复：{msg}")
                return True, msg
            # 没有可恢复的记录（本机没用本工具应用过）→ 继续往下走旧通路：
            # 用 SetICMProfileW 清关联，语义等价于"恢复系统默认"
            Logger.info(f"ICC 无关联表备份，走旧通路恢复默认：{msg}")
    except Exception as e:  # noqa: BLE001 - 关联层异常不该拖垮整个动作
        Logger.warn(f"ICC 关联层异常，回退旧通路：{e}")

    # 非 Windows / 原型缺失：没有可用的色彩接口，如实拒绝
    if not _ICC_PROTOS_OK:
        Logger.error("set_icc 中止：ICC Win32 原型声明失败")
        return False, "当前系统不支持色彩配置接口，无法应用 ICC 文件。"

    ok, msg = _set_icc_win32(path)
    if ok and path:
        # ★ 第 62 轮：SetICMProfileW 在 Win11 24H2 上对**显示器**是假成功——
        #   它返回 TRUE，但改的只是临时 DC 的关联，ReleaseDC 之后就没了，
        #   系统当前色彩配置一点没变（实测 v2/v4、色彩目录内外四种组合全一样）。
        #   所以必须读回校验：读得到且不是目标文件，就按失败处理，不能骗用户。
        cur = get_current_icc()
        if cur and not _same_profile_name(cur, path):
            Logger.warn(
                "ICC 未生效：SetICMProfileW 返回成功但系统当前仍为 "
                f"「{os.path.basename(cur)}」，目标「{os.path.basename(path)}」"
            )
            ok = False
            reason_line = (f"关联表写入失败：{apply_reason}\n"
                           if apply_reason else "")
            msg = (
                reason_line
                + f"ICC 没有生效：系统当前仍是「{os.path.basename(cur)}」，"
                "Windows 没有接受这次切换。\n"
                "常见原因：系统「自动管理颜色」（ACM/HDR）接管了色彩管理，"
                "或当前系统版本不再响应旧的色彩设置接口。\n"
                "可以试：系统设置 → 显示 → 颜色配置文件里手动切换。"
            )
    if ok:
        return True, msg
    return False, msg


def _set_icc_win32(path):
    """Win32 SetICMProfileW 应用 ICC；path 空串表示恢复系统默认。"""
    if not _ICC_PROTOS_OK:
        Logger.error("set_icc 中止：ICC Win32 原型声明失败（非 Windows 或接口缺失）")
        return False, "当前系统不支持色彩配置接口，无法应用 ICC 文件。"
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        if not hdc:
            Logger.error("set_icc 无法获取屏幕 DC（GetDC 返回空）")
            return False, "无法连接显示器以修改色彩设置。请确认屏幕正常连接并稍后重试。"
        try:
            buf = ctypes.create_unicode_buffer(path)
            result = gdi32.SetICMProfileW(hdc, buf)
        finally:
            user32.ReleaseDC(0, hdc)

        if result:
            # 广播 WM_SETTINGCHANGE，让系统刷新色彩设置
            user32.PostMessageW(0xFFFF, 0x001A, 0, 0)
            return True, "ICC 已应用"
        Logger.error("SetICMProfileW 返回失败")
        return False, "调色文件（ICC）加载失败。请确认文件有效且未被占用，然后重试。"
    except Exception as e:
        Logger.error(f"set_icc 异常：{e}")
        return False, "应用调色文件时出错，请重试。详见日志。"
