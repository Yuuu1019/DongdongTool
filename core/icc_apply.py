"""显示器 ICC 应用（v2 / v4 通吃）。

为什么不用 SetICMProfileW
--------------------------
它改的是**调用时那个临时 DC** 的关联，ReleaseDC 之后立刻失效，碰不到显示器的
默认配置。实测（Win11 24H2 + ACM）：

    v2 / v4 × 色彩目录内 / 外，四种组合 SetICMProfileW 全部返回 TRUE，
    读回系统当前配置一次都没变。

它返回 TRUE 只代表参数合法，不代表生效。所以本模块不再看它的返回值。

真正决定「显示器用哪个 ICC」的是这块注册表：

    HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\ICM
        \\ProfileAssociations\\Display\\{显示器类GUID}\\<实例号>\\
            ICMProfile     = 标准 SDR 模式的 profile 列表（MULTI_SZ）
            ICMProfileAC   = 高级颜色(ACM/HDR)模式的 profile 列表（MULTI_SZ）
            UsePerUserProfiles = 1

* 关掉「自动管理颜色」的机器读 ICMProfile；
* 开着 ACM / HDR 的机器（Win11 24H2 广色域屏常见）读 ICMProfileAC。
  只写 ICMProfile 的实现在这类机器上永远无效——这正是之前"点了没反应"的根因。

ICC v2 / v4 都能用：Windows 的 WCS 色彩管线原生支持 v4。版本号只用来：
  1) 日志与报错里说清是哪种；
  2) v2 额外可以从 vcgt 标签加载显卡 LUT，让没有 ACM 的老机器也看到效果。

写入前会把原列表备份到应用目录（icc_assoc_backup.json），restore() 原样写回，
所以任何一步出错都能退回。
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import struct
import time

from core.config import Config
from core.logger import Logger

VALID_EXTS = (".icc", ".icm")

#: 显示器设备类 GUID（固定值，Windows 所有机器都一样）
DISPLAY_CLASS_GUID = "{4d36e96e-e325-11ce-bfc1-08002be10318}"
DISPLAY_ASSOC = (
    r"Software\Microsoft\Windows NT\CurrentVersion\ICM\ProfileAssociations\Display"
)
VALUE_STANDARD = "ICMProfile"
VALUE_ADVANCED = "ICMProfileAC"
#: 「最初基线」——程序第一次改这台机器之前的样子，只在不存在时写入，永不覆盖
BACKUP_NAME = "icc_assoc_backup.json"
#: 「上一次状态」——每次 apply 前覆盖，供「撤销本次」用
LAST_NAME = "icc_assoc_last.json"

COLOR_DIR = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "spool", "drivers", "color")

QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
COLORPROFILETYPE_ICC = 0
CPST_STANDARD_DISPLAY_COLOR_MODE = 4
CPST_EXTENDED_DISPLAY_COLOR_MODE = 5
WCS_SCOPE_CURRENT_USER = 1


# ══════════════════════ ICC 文件解析 ══════════════════════

def read_version(path):
    """返回 (major, minor)；读不到返回 (0, 0)。

    ICC 头固定 128 字节，版本在偏移 8 的 4 字节：0x04300000 = v4.3，
    0x02100000 = v2.1。有些"转换工具"会把这里改成 0，形成 0.0 的畸形文件。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        if len(head) < 12:
            return (0, 0)
        raw = struct.unpack(">I", head[8:12])[0]
        return ((raw >> 24) & 0xFF, (raw >> 20) & 0xF)
    except Exception:
        return (0, 0)


def read_device_class(path):
    """ICC 头偏移 12 的 4 字节设备类别：mntr=显示器 / prtr=打印机 / scnr=扫描仪。

    ★ 第 68 轮：只允许把显示器类 profile 挂到显示器上。把打印机 profile 塞进
    `ICMProfileAC` 会让 Windows 色彩管线算出荒谬的转换矩阵，表现就是花屏、绿屏。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(16)
        return head[12:16].decode("ascii", "replace").strip()
    except Exception:                              # noqa: BLE001
        return ""


def describe_version(path):
    major, minor = read_version(path)
    if major == 4:
        return f"ICC v4.{minor}"
    if major == 2:
        return f"ICC v2.{minor}"
    if major == 0:
        return "ICC 版本号缺失（0.0，多为二次转换工具写坏的文件头）"
    return f"ICC v{major}.{minor}"


#: vcgt 里 768×uint16 曲线的候选起始偏移。
#: ★ 第 72 轮实测：不同校色工具写出来的头部长度不一样。
#:   1.icc / TPLCD_1628_Default.icm 的数据从 offset **18** 开始，
#:   而按「'vcgt'+4+type(4)+data」算出来是 12 —— 用 12 读出来是错位的垃圾，
#:   写进显卡 LUT 就是花屏/绿屏（第 68 轮那个事故的真正根因）。
#:   所以这里不写死，逐个偏移打分，取最像合法曲线的那个。
VCGT_OFFSETS = (12, 18, 20, 16, 22, 24, 26, 28, 14, 30)
VCGT_TABLE_BYTES = 1536          # 3 通道 × 256 × uint16


def _lut_score(ramp):
    """给一条 768 值曲线打分，越高越像真 LUT（满 180）。"""
    score = 0
    for ch in range(3):
        c = ramp[ch * 256:(ch + 1) * 256]
        if all(c[i] <= c[i + 1] for i in range(255)):
            score += 40                                  # 单调不减
        if c[0] < 3000:
            score += 10                                  # 黑场起点低
        if c[255] > 50000:
            score += 10                                  # 白场终点高
    return score


def read_vcgt(path):
    """从 ICC 里取显卡 LUT 曲线（vcgt 标签）。

    返回 768 个 uint16（R/G/B 各 256），没有该标签或读不出合法曲线返回 None。
    偏移不写死：候选起点逐个打分，取最像合法 LUT 的那个（见 VCGT_OFFSETS）。
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
        if len(data) < 132:
            return None
        count = struct.unpack(">I", data[128:132])[0]
        if count > 4096:                      # 明显损坏的 tag 表，别去遍历
            return None
        for i in range(count):
            off = 132 + i * 12
            if off + 12 > len(data):
                break
            if data[off:off + 4] != b"vcgt":
                continue
            toff, tsize = struct.unpack(">II", data[off + 4:off + 12])
            if toff + tsize > len(data) or tsize < 32:
                return None
            blob = data[toff:toff + tsize]
            vtype = struct.unpack(">I", blob[8:12])[0] if len(blob) >= 12 else 0
            if vtype == 1:
                # 公式型（gamma/min/max 9 个 s15Fixed16），网上很多"滤镜 ICC"是这种，
                # 转成采样表才能写 LUT。
                return _vcgt_formula_to_ramp(blob)
            best = None
            for start in VCGT_OFFSETS:
                raw = blob[start:start + VCGT_TABLE_BYTES]
                if len(raw) < VCGT_TABLE_BYTES:
                    continue
                ramp = list(struct.unpack(">768H", raw))
                sc = _lut_score(ramp)
                if sc >= 170 and (best is None or sc > best[0]):
                    best = (sc, ramp)
            if best:
                return best[1]
            return None
    except Exception:                          # noqa: BLE001 - 坏文件一律当没有
        return None
    return None


def _vcgt_formula_to_ramp(blob):
    """vcgt type 1（公式）：9 个 s15Fixed16 = gamma×3 / min×3 / max×3。"""
    try:
        vals = struct.unpack(">9i", blob[12:48])
    except struct.error:
        return None
    g = [v / 65536.0 for v in vals[0:3]]
    lo = [v / 65536.0 for v in vals[3:6]]
    hi = [v / 65536.0 for v in vals[6:9]]
    if any(not (0.1 <= x <= 10.0) for x in g):
        return None
    out = []
    for ch in range(3):
        for i in range(256):
            x = i / 255.0
            y = x ** g[ch]
            y = lo[ch] + (hi[ch] - lo[ch]) * y
            out.append(max(0, min(65535, int(round(y * 65535)))))
    return out


def display_refresh_rate():
    """主显示器当前刷新率（Hz）；取不到返回 0。

    用于「高刷 + HDR + 显卡 LUT」组合的风险提示：部分驱动在这种组合下
    会周期性重载 LUT（写入→被改回→再写→再改回），每一次都伴随桌面重绘。
    """
    try:
        paths = _active_paths()
        if not paths:
            return 0
        rat = paths[0].targetInfo.refreshRate
        den = rat.Denominator
        num = rat.Numerator
        if not den:
            return 0
        return int(round(num / den))
    except Exception:                              # noqa: BLE001
        return 0


def curve_quality(ramp):
    """检查校准曲线会不会在画面上造成暗部死黑、色带、颗粒感。

    ★ 第 77 轮：从用户真实的诊断包里抓到一条坏曲线（frty.icc）：
      输入 1~17 级全部输出 0，第 18 级直接跳到 549，256 级里有 38 处平台。
      屏幕上表现就是暗部一片死黑 + 渐变区出现阶梯状颗粒 —— 用户会说成「噪点」。

    判定（阈值按「人眼开始察觉」定，不是随便取的）：
      * first_nonzero >= 6   → 至少 2% 的暗部被硬切成纯黑；
      * zero_steps 总和 >= 24 → 相邻灰阶挤在同一输出，压缩处必然出色带；
      * max_step >= 600      → 跳变超过正常步进（257）两倍以上。

    返回 dict；数据不可用返回 {"ok": False, ...}。
    """
    if not ramp or len(ramp) != 768:
        return {"ok": False, "severity": "ok", "reasons": []}

    firsts, zeros, maxs = [], [], []
    for ch in range(3):
        c = list(ramp[ch * 256:(ch + 1) * 256])
        firsts.append(next((i for i, v in enumerate(c) if v > 0), 256))
        zeros.append(sum(1 for i in range(255) if c[i + 1] == c[i]))
        maxs.append(max(c[i + 1] - c[i] for i in range(255)))

    first = min(firsts)
    total_zero = sum(zeros)
    peak = max(maxs)

    reasons = []
    if first >= 6:
        reasons.append(
            f"暗部被压死：输入 0~{first - 1} 级（约 {first / 256 * 100:.0f}% 的暗部）"
            "全部输出纯黑，暗部细节会丢失，渐变区出现色带"
        )
    if total_zero >= 24:
        reasons.append(
            f"曲线不平滑：256 级灰阶里有 {total_zero} 处相邻两级输出完全相同，"
            "压缩处会出现条纹/颗粒"
        )
    if peak >= 600:
        reasons.append(
            f"存在明显跳变：最大一级跳了 {peak}（正常约 257），"
            "阶梯感明显"
        )

    return {
        "ok": True,
        "severity": "warn" if reasons else "ok",
        "first_nonzero": first,
        "black_crush_pct": round(first / 256 * 100, 1),
        "zero_steps": tuple(zeros),
        "max_step": tuple(maxs),
        "flat_count": total_zero,
        "peak_step": peak,
        "reasons": reasons,
    }


def lut_deviation(ramp):
    """这条曲线相对线性有多大的改动，返回 (最大偏差%, 每通道%)。"""
    if not ramp or len(ramp) != 768:
        return 0.0, (0.0, 0.0, 0.0)
    per = []
    for ch in range(3):
        c = ramp[ch * 256:(ch + 1) * 256]
        d = max(abs(c[i] - int(i * 65535 / 255)) for i in range(256))
        per.append(round(d / 65535 * 100, 1))
    return max(per), tuple(per)


# ══════════════════════ 显示器信息 ══════════════════════

class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class _SOURCE(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32), ("statusFlags", ctypes.c_uint32)]


class _RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class _TARGET(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32),
                ("rotation", ctypes.c_uint32), ("scaling", ctypes.c_uint32),
                ("refreshRate", _RATIONAL), ("scanLineOrdering", ctypes.c_uint32),
                ("targetAvailable", ctypes.c_int32),
                ("statusFlags", ctypes.c_uint32)]


class _PATHINFO(ctypes.Structure):
    _fields_ = [("sourceInfo", _SOURCE), ("targetInfo", _TARGET),
                ("flags", ctypes.c_uint32)]


class _MODEINFO(ctypes.Structure):
    _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32),
                ("adapterId", _LUID), ("_pad", ctypes.c_byte * 64)]


class _ADVANCED_COLOR(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32),
                ("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("value", ctypes.c_uint32), ("colorEncoding", ctypes.c_uint32),
                ("bitsPerColorChannel", ctypes.c_uint32)]


class _DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32),
                ("adapterId", _LUID), ("id", ctypes.c_uint32)]


class _SOURCE_DEVICE_NAME(ctypes.Structure):
    """DISPLAYCONFIG_SOURCE_DEVICE_NAME：拿输出对应的 GDI 名（\\\\.\\DISPLAY1）。"""
    _fields_ = [("header", _DEVICE_INFO_HEADER),
                ("viewGdiDeviceName", wt.WCHAR * 32)]


class _TARGET_DEVICE_NAME(ctypes.Structure):
    """DISPLAYCONFIG_TARGET_DEVICE_NAME：拿监视器设备接口路径（含实例号）。"""
    _fields_ = [("header", _DEVICE_INFO_HEADER), ("flags", ctypes.c_uint32),
                ("monitorDevicePath", wt.WCHAR * 128),
                ("monitorFriendlyDeviceName", wt.WCHAR * 64),
                ("connectorInstance", ctypes.c_uint32)]


DEVICE_INFO_GET_SOURCE_NAME = 1
DEVICE_INFO_GET_TARGET_NAME = 2


class _DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32),
                ("DeviceString", wt.WCHAR * 128), ("StateFlags", wt.DWORD),
                ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]


def _declare():
    """声明 Win32 原型。

    ★ 64 位下不声明 argtypes，ctypes 会把指针按 c_int 传，地址被截断，
    GetDisplayConfigBufferSizes 直接失败 → 拿不到任何显示路径（实测）。
    """
    user32 = ctypes.windll.user32
    user32.GetDisplayConfigBufferSizes.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32)]
    user32.GetDisplayConfigBufferSizes.restype = ctypes.c_long
    user32.QueryDisplayConfig.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(_PATHINFO), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(_MODEINFO), ctypes.POINTER(ctypes.c_uint32)]
    user32.QueryDisplayConfig.restype = ctypes.c_long
    user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
    user32.DisplayConfigGetDeviceInfo.restype = ctypes.c_long
    user32.EnumDisplayDevicesW.argtypes = [
        ctypes.c_wchar_p, wt.DWORD, ctypes.POINTER(_DISPLAY_DEVICE), wt.DWORD]
    user32.EnumDisplayDevicesW.restype = wt.BOOL


def _active_paths():
    _declare()
    user32 = ctypes.windll.user32
    n_path = ctypes.c_uint32(0)
    n_mode = ctypes.c_uint32(0)
    if user32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_path), ctypes.byref(n_mode)):
        return []
    if n_path.value == 0:
        return []
    paths = (_PATHINFO * n_path.value)()
    modes = (_MODEINFO * max(n_mode.value, 1))()
    if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_path),
                                 paths, ctypes.byref(n_mode), modes, None):
        return []
    return list(paths[:n_path.value])


def display_info():
    """主显示器的当前模式与色彩状态，供诊断 / 决策用。

    返回 dict：
        width / height / refresh_hz   当前分辨率与刷新率
        advanced_color                是否开着「高级颜色」(ACM/HDR)
        color_encoding                0=SDR, 非 0=广色域/HDR 编码
        bpc                           每通道位深（8 / 10 / 12）

    取不到就返回空值，绝不抛异常（诊断路径不许因为一个字段崩掉）。
    """
    out = {"width": 0, "height": 0, "refresh_hz": 0.0,
           "advanced_color": False, "color_encoding": 0, "bpc": 0}
    try:
        for path in _active_paths():
            rr = path.targetInfo.refreshRate
            if rr.Denominator:
                out["refresh_hz"] = round(rr.Numerator / rr.Denominator, 1)
            try:
                user32 = ctypes.windll.user32
                # 当前显示模式：宽高从这里拿（QueryDisplayConfig 的模式块太脆）
                mode = _DEVMODE()
                mode.dmSize = ctypes.sizeof(mode)
                if user32.EnumDisplaySettingsW(None, -1, ctypes.byref(mode)):
                    out["width"] = int(mode.dmPelsWidth)
                    out["height"] = int(mode.dmPelsHeight)
                    if not out["refresh_hz"] and mode.dmDisplayFrequency > 1:
                        out["refresh_hz"] = float(mode.dmDisplayFrequency)
            except Exception:              # noqa: BLE001
                pass

            info = _ADVANCED_COLOR()
            info.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
            info.size = ctypes.sizeof(info)
            info.adapterId = path.targetInfo.adapterId
            info.id = path.targetInfo.id
            if ctypes.windll.user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) == 0:
                out["advanced_color"] = bool(info.value & 0x2)
                out["color_encoding"] = int(info.colorEncoding)
                out["bpc"] = int(info.bitsPerColorChannel)
            break
    except Exception:                      # noqa: BLE001
        pass
    return out


def is_hdr_like():
    """当前是否处在 HDR / 广色域输出（GDI gamma ramp 在这类模式下常被忽略）。"""
    info = display_info()
    return bool(info.get("advanced_color")) or int(info.get("color_encoding") or 0) != 0


def advanced_color_enabled():
    """主显示器是否开着「自动管理颜色」(ACM/HDR)。

    开了就必须写 ICMProfileAC —— 这是之前所有实现踩空的地方。
    取不到信息时按「关」处理（老系统只有 ICMProfile）。
    """
    for path in _active_paths():
        info = _ADVANCED_COLOR()
        info.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
        info.size = ctypes.sizeof(info)
        info.adapterId = path.targetInfo.adapterId
        info.id = path.targetInfo.id
        if ctypes.windll.user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) == 0:
            return bool(info.value & 0x2)
    return False


def _pick_instance_key(candidates):
    """从 [(是否主屏, 键)] 里选关联键：主屏优先，否则第一个可用键。

    独立成纯函数，便于在双屏场景下做回归测试（不依赖真实 EnumDisplayDevices）。
    """
    for primary, key in candidates:
        if primary and key:
            return key
    for _primary, key in candidates:
        if key:
            return key
    return ""


def display_instance_key():
    """当前主显示器在 ProfileAssociations\\Display 下的子键路径。

    例：`{4d36e96e-...}\\0004`。取不到返回 ""。

    ★ 第 86 轮：优先主显示器（DISPLAY_DEVICE_PRIMARY_DEVICE）。
      老实现取「第一个接入桌面的」，双屏机器上一旦枚举顺序变了（接副屏、
      副屏先初始化），配置就写到副屏上——用户看着主屏，结论就是「没效果」。
    """
    user32 = ctypes.windll.user32
    candidates = []
    idx = 0
    while True:
        dev = _DISPLAY_DEVICE()
        dev.cb = ctypes.sizeof(dev)
        if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dev), 0):
            break
        idx += 1
        if not (dev.StateFlags & 0x1):      # 未接入桌面（虚拟/断开）跳过
            continue
        # 监视器层的 DeviceID 形如 MONITOR\AOCB410\{4d36e96e-...}\0004
        mon = _DISPLAY_DEVICE()
        mon.cb = ctypes.sizeof(mon)
        if not user32.EnumDisplayDevicesW(dev.DeviceName, 0, ctypes.byref(mon), 0):
            continue
        parts = mon.DeviceID.split("\\")
        key = ""
        if len(parts) >= 3 and parts[-2].lower() == DISPLAY_CLASS_GUID:
            key = f"{parts[-2]}\\{parts[-1]}"
        if key:
            candidates.append((bool(dev.StateFlags & 0x4), key))
    key = _pick_instance_key(candidates)
    if key:
        return key
    # 监视器层枚举不出来（虚拟显示驱动 / 远程串流常见）→ 走 DisplayConfig
    key = _instance_key_from_display_config()
    if key:
        return key
    # 最后兜底：优先「列表里含有系统当前 profile」的键，再退「最近被写过」的键。
    # 都比直接失败强 —— 至少功能可用，而不是整页报「找不到关联项」。
    try:
        from core import sys_settings
        active = os.path.basename(sys_settings.get_current_icc() or "")
    except Exception:                              # noqa: BLE001
        active = ""
    key = _instance_key_containing_active_profile(active)
    if key:
        return key
    return _instance_key_from_recent_write()


# ══════════════════════ 注册表读写 ══════════════════════

def _primary_gdi_name():
    """主屏的 GDI 设备名（`\\\\.\\DISPLAY1`）。适配器层枚举就够，不依赖监视器层。"""
    _declare()
    user32 = ctypes.windll.user32
    idx = 0
    while True:
        dev = _DISPLAY_DEVICE()
        dev.cb = ctypes.sizeof(dev)
        if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dev), 0):
            return ""
        idx += 1
        if (dev.StateFlags & 0x5) == 0x5:      # ATTACHED_TO_DESKTOP | PRIMARY
            return dev.DeviceName
    return ""


def _gdi_name_of(path):
    """某条 DisplayConfig 输出对应的 GDI 名。"""
    _declare()
    info = _SOURCE_DEVICE_NAME()
    info.header.type = DEVICE_INFO_GET_SOURCE_NAME
    info.header.size = ctypes.sizeof(info)
    info.header.adapterId = path.sourceInfo.adapterId
    info.header.id = path.sourceInfo.id
    if ctypes.windll.user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) != 0:
        return ""
    return info.viewGdiDeviceName


def _monitor_path_of(path):
    r"""某条输出的监视器设备接口路径（形如 `\\?\DISPLAY#XXX#5&...&UID4352#{GUID}`）。"""
    _declare()
    info = _TARGET_DEVICE_NAME()
    info.header.type = DEVICE_INFO_GET_TARGET_NAME
    info.header.size = ctypes.sizeof(info)
    info.header.adapterId = path.targetInfo.adapterId
    info.header.id = path.targetInfo.id
    if ctypes.windll.user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) != 0:
        return ""
    return info.monitorDevicePath


def _instance_key_from_monitor_path(device_path):
    """设备接口路径 → 关联键（`{显示器类GUID}\\0004`）。

    路径里的实例（`5&2c1b7d1f&0&UID4352`）在
    `HKLM\\SYSTEM\\CurrentControlSet\\Enum\\DISPLAY\\<硬件ID>\\<实例>` 下，
    那里的 `Driver` 值正是类子键号（`{4d36e96e-...}\\0004`）—— 这就是
    Windows 关联表用的实例号。比「猜第几个」可靠得多。
    """
    import winreg
    body = str(device_path or "")
    if body.startswith("\\\\?\\"):
        body = body[4:]
    parts = body.split("#")
    if len(parts) < 3 or parts[0].upper() != "DISPLAY":
        return ""
    hwid, instance = parts[1], parts[2]
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{hwid}\{instance}",
        ) as k:
            driver, _type = winreg.QueryValueEx(k, "Driver")
    except Exception:                              # noqa: BLE001
        return ""
    seg = str(driver).split("\\")
    if len(seg) == 2 and seg[0].lower() == DISPLAY_CLASS_GUID:
        return f"{seg[0]}\\{seg[1]}"
    return ""


def _instance_key_from_display_config():
    """DisplayConfig 通路：主屏输出的监视器路径 → 关联键。

    ★ 第 86 轮：部分机器（虚拟显示驱动、远程串流、某些 NVIDIA 配置）
      `EnumDisplayDevices` 的监视器层直接枚举失败，旧实现拿不到实例号就整个
      功能不可用。DisplayConfig 这条路不依赖监视器枚举，能拿到精确实例。
    """
    try:
        primary = _primary_gdi_name()
        candidates = []
        for path in _active_paths():
            key = _instance_key_from_monitor_path(_monitor_path_of(path))
            if key:
                candidates.append((_gdi_name_of(path), key))
        for gdi, key in candidates:
            if primary and gdi.lower() == primary.lower():
                return key
        return candidates[0][1] if candidates else ""
    except Exception:                              # noqa: BLE001
        return ""


def _instance_key_from_recent_write():
    """兜底：选关联键里**最后被写过**的那个。

    EDD 与 DisplayConfig 都拿不到实例时（虚拟显示驱动 / 串流 / 远程桌面），
    调用方至少要挑一个真实存在的键，而不是直接失败。Windows 在同一台显示器
    建立关联时会更新它的键，所以「最近写过」通常就是当前这台。
    """
    import winreg
    best_name, best_ts = "", -1
    for name in _display_class_subkeys():
        root = f"{DISPLAY_ASSOC}\\{DISPLAY_CLASS_GUID}\\{name}"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as k:
                _sub, _val, ts = winreg.QueryInfoKey(k)
        except Exception:                          # noqa: BLE001
            continue
        if ts > best_ts:
            best_name, best_ts = name, ts
    if not best_name:
        return ""
    return f"{DISPLAY_CLASS_GUID}\\{best_name}"


def _instance_key_containing_active_profile(active_name):
    """兜底：选「列表里含有系统当前 profile」的那个关联键。"""
    import winreg
    target = str(active_name or "").strip().lower()
    if not target:
        return ""
    for name in _display_class_subkeys():
        root = f"{DISPLAY_ASSOC}\\{DISPLAY_CLASS_GUID}\\{name}"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as k:
                for value_name in (VALUE_STANDARD, VALUE_ADVANCED):
                    try:
                        val = winreg.QueryValueEx(k, value_name)[0]
                    except FileNotFoundError:
                        continue
                    items = val if isinstance(val, list) else [val]
                    if any(os.path.basename(str(x)).lower() == target
                           for x in items if x):
                        return f"{DISPLAY_CLASS_GUID}\\{name}"
        except Exception:                          # noqa: BLE001
            continue
    return ""


def _assoc_root():
    key = display_instance_key()
    if key:
        return f"{DISPLAY_ASSOC}\\{key}"
    # 枚举不到当前显示器（虚拟机 / 远程桌面 / 驱动异常）时，
    # 如果这类 GUID 下只有一个关联键，就是它，不用因此直接失败
    subs = _display_class_subkeys()
    if len(subs) == 1:
        return f"{DISPLAY_ASSOC}\\{DISPLAY_CLASS_GUID}\\{subs[0]}"
    return ""


def _display_class_subkeys():
    """列出 `...\\ProfileAssociations\\Display\\{显示器类GUID}` 下已有的实例键。"""
    import winreg
    base = f"{DISPLAY_ASSOC}\\{DISPLAY_CLASS_GUID}"
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except FileNotFoundError:
        return []
    except Exception:                              # noqa: BLE001
        return []
    return out


def _ensure_assoc_key():
    """关联键不存在就建一个；返回 (ok, 原因)。

    ★ 第 86 轮：Windows 在显示器重新连接 / 换线 / 驱动更新后会生成**新的**
      实例号（0004 → 0005）。旧键里的 profile 不会跟着走，新键一开始根本不存在。
      老实现遇到「键不存在」直接报「找不到当前显示器的 ICC 关联项」，用户看到
      的现象就是「之前能用，用着用着就应用失败了」。
      建键这件事等同于用户在系统「颜色管理」里第一次给该显示器选 profile，
      是 Windows 自己也会做的操作，安全。
    """
    import winreg
    root = _assoc_root()
    if not root:
        return False, "无法确定当前显示器的关联项位置"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, root, 0,
                                winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            try:
                winreg.QueryValueEx(k, "UsePerUserProfiles")
            except FileNotFoundError:
                # 与系统「颜色管理」写入的结构保持一致：按用户生效
                winreg.SetValueEx(k, "UsePerUserProfiles", 0, winreg.REG_DWORD, 1)
        return True, root
    except Exception as e:                          # noqa: BLE001
        return False, f"无法创建 ICC 关联项：{e}"


def _read_lists():
    """读当前标准 / 高级颜色两份 profile 列表。"""
    import winreg
    root = _assoc_root()
    if not root:
        return None
    out = {VALUE_STANDARD: [], VALUE_ADVANCED: []}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as k:
            for name in (VALUE_STANDARD, VALUE_ADVANCED):
                try:
                    val = winreg.QueryValueEx(k, name)[0]
                    out[name] = list(val) if isinstance(val, list) else ([val] if val else [])
                except FileNotFoundError:
                    out[name] = []
    except FileNotFoundError:
        return None
    return out


def _write_lists(values):
    """把两份列表写回。values 是 {值名: [文件名...]}。"""
    import winreg
    root = _assoc_root()
    if not root:
        return False, "找不到当前显示器的 ICC 关联项"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, root, 0,
                                winreg.KEY_SET_VALUE) as k:
            for name, items in values.items():
                if items:
                    winreg.SetValueEx(k, name, 0, winreg.REG_MULTI_SZ, list(items))
                else:
                    try:
                        winreg.DeleteValue(k, name)
                    except FileNotFoundError:
                        pass
    except Exception as e:  # noqa: BLE001 - 权限/键被占用都要如实报
        return False, f"写入 ICC 关联失败：{e}"
    return True, "已写入"


def backup_path():
    d = Config.config_dir()
    return os.path.join(str(d), BACKUP_NAME) if d else ""


def save_backup(values):
    p = backup_path()
    if not p:
        return False
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(values, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:  # noqa: BLE001
        Logger.warn(f"ICC 关联备份失败：{e}")
        return False


def load_backup():
    p = backup_path()
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def last_path():
    d = Config.config_dir()
    return os.path.join(str(d), LAST_NAME) if d else ""


def _save_last(values):
    p = last_path()
    if not p:
        return False
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(values, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:  # noqa: BLE001
        Logger.warn(f"ICC 上一次状态备份失败：{e}")
        return False


def load_last():
    p = last_path()
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _names_of(values, only_existing=False):
    """把 {'ICMProfile': [...], 'ICMProfileAC': [...]} 摊成去重后的文件名列表。"""
    if not values:
        return []
    seen, out = set(), []
    for key in (VALUE_STANDARD, VALUE_ADVANCED):
        for item in values.get(key, []) or []:
            base = os.path.basename(str(item))
            if not base or base.lower() in seen:
                continue
            if only_existing and not os.path.exists(os.path.join(COLOR_DIR, base)):
                continue
            seen.add(base.lower())
            out.append(base)
    return out


def has_baseline():
    return load_backup() is not None


def ensure_baseline():
    """在还没动过这台机器之前，把当前关联存成「最初基线」。

    ★ 由 ICC 页构造时调用。老实现只在 apply 时备份 —— 用户从没用过本工具，
    或者备份文件被删掉，就再也没有"原来的 ICC"可还原了。现在一进页面就记下，
    且**只在基线不存在时写**：一旦记录过，后续 apply 绝不覆盖它。

    返回 (ok, msg)，msg 面向日志，不弹给用户。
    """
    if _writes_blocked():
        return False, "测试进程：跳过基线记录"
    if has_baseline():
        return True, "基线已存在，不覆盖"
    current = _read_lists()
    if current is None:
        return False, "读不到显示器关联项，本次不记录基线"
    if not _names_of(current):
        return False, "当前关联表为空，本次不记录基线"
    if not save_backup(current):
        return False, "基线写入失败（配置目录不可写？）"
    Logger.info(f"ICC 基线已记录：{', '.join(_names_of(current))}")
    return True, "基线已记录"


# ══════════════════════ 安装 + 通知 ══════════════════════

def _install_profile(path):
    """把 profile 装进系统色彩目录（关联只能引用已安装的文件）。

    已在色彩目录里 → 算已安装。不在 → 先试 InstallColorProfileW，
    失败再尝试直接复制（需要管理员）。
    """
    name = os.path.basename(path)
    target = os.path.join(COLOR_DIR, name)
    if os.path.normcase(os.path.abspath(path)) == os.path.normcase(target):
        return True, name, ""
    try:
        mscms = ctypes.WinDLL("mscms")
        if mscms.InstallColorProfileW(None, path):
            return True, name, ""
    except Exception:  # noqa: BLE001 - 老系统没有该导出
        pass
    try:
        shutil.copy2(path, target)
        return True, name, ""
    except Exception as e:  # noqa: BLE001
        return False, name, (
            f"无法安装到系统色彩目录（{e}）。请把 {name} 复制到 "
            f"{COLOR_DIR} 再重试，或以管理员身份运行本程序。"
        )


#: 需要恢复旧行为（广播 WM_SETTINGCHANGE）时设成 1
NOTIFY_ENV = "DONGYU_ICC_NOTIFY"


def _notify():
    """通知系统「色彩设置变了」。

    ★ 第 78 轮：默认**不广播**。

    广播 WM_SETTINGCHANGE("ICM") 会让资源管理器重新加载色彩设置，并重绘
    桌面图标与鼠标光标。用户反馈「应用 ICC 后回桌面，图标和指针一直闪」——
    成因就是自动化反复触发同一个 ICC 动作，每次应用都广播一次，Explorer
    被反复叫去重载，桌面就一直抖。

    而广播本身**没有收益**：第 72 轮实测确认，运行中改关联表 Windows 不会
    重新加载显卡 LUT（读回仍是线性）。画面变化全部由我们自己写 LUT 完成，
    关联表只负责下次登录时生效（那是系统自己会读的，不需要广播）。

    想恢复旧行为：设置环境变量 DONGYU_ICC_NOTIFY=1。
    """
    if os.environ.get(NOTIFY_ENV, "").strip().lower() not in ("1", "true", "yes"):
        return
    try:
        user32 = ctypes.windll.user32
        result = ctypes.c_ulong()
        user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ICM", 0x0002, 2000,
                                   ctypes.byref(result))
    except Exception:  # noqa: BLE001
        pass


# ══════════════════════ 显卡 LUT ══════════════════════
#
# Windows 只在登录 / 设备连接时把 ICC 的 vcgt 加载进显卡 LUT。运行中改关联表
# 不会让 LUT 变化（第 72 轮实测：写完关联表，GetDeviceGammaRamp 仍是线性）。
# 所以「点了 ICC 屏幕没反应」的机器（尤其 GTX 750 这类不支持 ACM 色彩管线的
# 老卡）只能由我们自己把 vcgt 写进 LUT —— 这是唯一真正改变画面的通路。
#
# 第 68 轮在这里翻过车：vcgt 数据偏移算错（按 12 读，真实是 18），把错位的
# 垃圾当成曲线写进去 → 满屏绿条 + 频闪。现在三道闸：
#   1) 曲线必须三通道单调不减（垃圾数据几乎不可能单调）；
#   2) 写前把原 LUT 存盘（基线 + 上一次各一份）；
#   3) 写后逐值读回比对，偏差 > 3 立刻写回原值。

LUT_BACKUP_NAME = "icc_lut_backup.json"
LUT_LAST_NAME = "icc_lut_last.json"


def _gdi():
    """惰性声明 GDI 原型（重复声明是幂等的）。"""
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.GetDC.restype = ctypes.c_void_p
    user32.GetDC.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.GetDeviceGammaRamp.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.SetDeviceGammaRamp.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    return user32, gdi32


def read_lut():
    """读当前显卡 LUT（768 个 uint16）；读取失败返回 None。"""
    try:
        user32, gdi32 = _gdi()
        buf = (ctypes.c_uint16 * 768)()
        hdc = user32.GetDC(None)
        if not hdc:
            return None
        try:
            if not gdi32.GetDeviceGammaRamp(hdc, ctypes.byref(buf)):
                return None
        finally:
            user32.ReleaseDC(None, hdc)
        return [buf[i] for i in range(768)]
    except Exception:                          # noqa: BLE001
        return None


def _write_lut_raw(values):
    user32, gdi32 = _gdi()
    buf = (ctypes.c_uint16 * 768)(*values)
    hdc = user32.GetDC(None)
    if not hdc:
        return False
    try:
        return bool(gdi32.SetDeviceGammaRamp(hdc, ctypes.byref(buf)))
    finally:
        user32.ReleaseDC(None, hdc)


def lut_backup_path(name=LUT_BACKUP_NAME):
    d = Config.config_dir()
    return os.path.join(str(d), name) if d else ""


def _save_lut_file(path, values):
    if not path:
        return False
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(values), f)
        return True
    except Exception as e:                     # noqa: BLE001
        Logger.warn(f"LUT 备份写入失败：{e}")
        return False


def _load_lut_file(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and len(data) == 768:
            return [int(x) for x in data]
    except Exception:                          # noqa: BLE001
        pass
    return None


def load_lut_backup():
    return _load_lut_file(lut_backup_path())


def load_lut_last():
    return _load_lut_file(lut_backup_path(LUT_LAST_NAME))


#: 稳定性复检的等待时间。给驱动留出「暴露问题」的窗口：
#: 如果系统/驱动不接受这条曲线，通常在这段时间内就会把 LUT 改回去。
STABILITY_DELAY = 1.2


def _stability_delay():
    """测试里可以 patch 掉，避免全量测试被拖慢。"""
    time.sleep(STABILITY_DELAY)


def write_lut(values, save_backup=True, stability_check=True):
    """把曲线写进显卡 LUT，带回滚 + 稳定性复检。返回 (ok, msg)。

    调用方传入的必须是通过校验的真实曲线；这里再校验一次，绝不把垃圾写进去。

    ★ 第 79 轮：新增「稳定性复检」。
      用户反馈「应用 ICC 后回桌面，桌面图标和鼠标指针一直闪」。机制是：
      部分「高刷 + HDR/10bit」组合的驱动会周期性重载显卡 LUT——写入、被改回、
      再写、再改回，每一次都伴随桌面重绘。这种拉锯不会在写入瞬间暴露，
      所以写完只读回一次不够。
      现在写完等 1.2 秒再读一次：如果被系统改了回去，就说明这条曲线在这台
      机器上站不住，**自动回滚到原值**并如实报告。用户不会停留在坏状态里。
    """
    if _writes_blocked():
        return False, "测试进程：已跳过显卡 LUT 写入"
    if not values or len(values) != 768:
        return False, "曲线长度不是 768，拒绝写入"
    try:
        values = [max(0, min(65535, int(v))) for v in values]
    except (TypeError, ValueError):
        return False, "曲线含非法数值，拒绝写入"

    # 闸 1：三通道必须单调不减。错位的垃圾数据几乎不可能满足。
    for ch in range(3):
        c = values[ch * 256:(ch + 1) * 256]
        if any(c[i] > c[i + 1] for i in range(255)):
            return False, ("曲线不是单调递增（数据偏移或文件损坏），"
                           "为避免画面异常已拒绝写入")

    old = read_lut()
    if old is None:
        return False, "读不到当前显卡 LUT，为安全起见不做修改"

    if save_backup:
        # 基线只在不存在时写；上一次每次覆盖
        base = lut_backup_path()
        if base and not os.path.exists(base):
            _save_lut_file(base, old)
        _save_lut_file(lut_backup_path(LUT_LAST_NAME), old)

    if not _write_lut_raw(values):
        return False, "显卡驱动拒绝写入 LUT（可能被 HDR / 厂商软件独占）"

    # 闸 3：读回逐值比对
    now = read_lut()
    if now is None:
        _write_lut_raw(old)
        return False, "写入后读不回 LUT，已回滚"
    diff = max(abs(now[i] - values[i]) for i in range(768))
    if diff > 3:
        _write_lut_raw(old)
        Logger.warn(f"LUT 读回偏差 {diff}，已回滚到原值")
        return False, (f"写入后读回不一致（最大偏差 {diff}），"
                       "已自动回滚到原来的 LUT")

    # 闸 4：稳定性复检（写入 → 等 1.2 秒 → 再读）。
    # 立即读回只能证明驱动「收下了」，证明不了它「留着不改」。
    # 被系统改回去 = 拉锯，= 用户看到的闪烁。检测到就自动退回。
    if stability_check:
        _stability_delay()
        later = read_lut()
        if later is None:
            _write_lut_raw(old)
            return False, ("写入后系统状态异常（读不回 LUT），已自动还原"
                           "成原来的状态。")
        late_diff = max(abs(later[i] - values[i]) for i in range(768))
        if late_diff > 3:
            _write_lut_raw(old)
            Logger.warn(f"LUT 稳定性复检失败（偏差 {late_diff}），已自动还原")
            return False, (
                "这台机器的显卡/系统不接受这条曲线：写入后很快就被改了回去"
                "——这正是「桌面图标/光标一直闪」的机制。已自动还原成原来的"
                "状态。可以试试：关闭 HDR、把刷新率调低一档，或换用其他 ICC。"
            )

    return True, "已写入显卡 LUT"


def restore_lut():
    """把显卡 LUT 还原成基线（程序第一次写 LUT 之前的样子）。"""
    if _writes_blocked():
        return False, "测试进程：已跳过显卡 LUT 写入"
    base = load_lut_backup()
    if not base:
        return False, "没有 LUT 基线可还原"
    now = read_lut()
    if now is not None and max(abs(now[i] - base[i]) for i in range(768)) <= 3:
        return True, "显卡 LUT 已经是基线状态"      # 已一致就别再写一次
    if not _write_lut_raw(base):
        return False, "还原 LUT 被驱动拒绝"
    now = read_lut()
    if now is None or max(abs(now[i] - base[i]) for i in range(768)) > 3:
        return False, "还原后读回不一致，系统可能拒绝这次写入"
    return True, "已还原显卡 LUT"


def undo_last_lut():
    """把显卡 LUT 退回上一次写入之前（画面不对时一步回滚）。"""
    if _writes_blocked():
        return False, "测试进程：已跳过显卡 LUT 写入"
    last = load_lut_last()
    if not last:
        return False, "没有可撤销的 LUT 记录"
    now = read_lut()
    if now is not None and max(abs(now[i] - last[i]) for i in range(768)) <= 3:
        return True, "显卡 LUT 已经退回上一次的状态"
    if not _write_lut_raw(last):
        return False, "撤销 LUT 被驱动拒绝"
    now = read_lut()
    if now is None or max(abs(now[i] - last[i]) for i in range(768)) > 3:
        return False, "撤销后读回不一致"
    return True, "已撤销上一次 LUT 写入"


# ══════════════════════ 对外接口 ══════════════════════

def _writes_blocked():
    """测试进程一律不许写真实注册表 / 复制系统文件。

    ★ 不用 sys_settings.write_blocked_reason()：那条闸会被
    tests/test_sys_settings.py::_enter_production_like 主动解除（它要测生产分支）。
    ICC 关联是**开发机真实显示设置**，测试绝不能碰，所以这里用更硬的判定：
    只要 tests 包或 unittest 被加载过，就是测试进程。
    """
    import sys as _sys
    return ("tests" in _sys.modules) or ("unittest" in _sys.modules)


def _already_applied(before, name, ramp, ac_on):
    """关联表首位已是目标、且显卡 LUT 已是这条曲线 → 什么都不用做。

    ★ 第 78 轮：加这个是为了「重复触发不再扰动系统」。
      自动化每隔几秒命中一次同一档案时，旧实现每次都：写注册表两份列表、
      广播 WM_SETTINGCHANGE、重写 768 值 LUT —— Explorer 与 DWM 被反复叫去
      重载，桌面图标和光标就闪个不停。
    """
    key = VALUE_ADVANCED if ac_on else VALUE_STANDARD
    cur = [os.path.basename(str(x)) for x in (before or {}).get(key, [])]
    if not cur or cur[0].lower() != name.lower():
        return False
    if ramp:
        now = read_lut()
        if now is None:
            return False
        if max(abs(now[i] - ramp[i]) for i in range(768)) > 3:
            return False
    return True


def resolve_installed(path):
    """把「用户选的路径」解析成实际可用的 ICC 路径。

    原路径存在就用它；被移动/删除了，就用系统色彩目录里的同名副本
    （应用时 `_install_profile` 已经装进去了一份）。都没有返回 ""。

    第 86 轮：桌面上的 ICC 被清理后，关联表其实还指向色彩目录里的副本，
    只有「再次应用」会失败 —— 用户看到的就是「用着用着不能用了」。
    """
    if not path:
        return ""
    if os.path.exists(path):
        return path
    alt = os.path.join(COLOR_DIR, os.path.basename(str(path)))
    return alt if os.path.exists(alt) else ""


def apply_icc(path):
    """把指定 ICC 设为当前显示器的色彩配置。

    返回 (ok, 面向用户的说明)。绝不谎报成功：写完一定读回校验。
    """
    if _writes_blocked():
        return False, "测试进程：已跳过真实 ICC 关联写入（不修改开发机显示设置）"
    if not path:
        return False, "没有指定 ICC 文件。"
    ext = os.path.splitext(path)[1].lower()
    if ext not in VALID_EXTS:
        return False, f"不是 ICC / ICM 文件：{os.path.basename(path)}"
    resolved = resolve_installed(path)
    if not resolved:
        return False, (
            f"文件不存在：{path}（可能被移动或删除了）。"
            "重新「添加文件」选一次即可。"
        )
    if resolved != path:
        Logger.info(f"ICC 源文件不存在，改用色彩目录里的同名副本：{resolved}")
        path = resolved

    version_text = describe_version(path)
    device_class = read_device_class(path)
    if device_class and device_class != "mntr":
        return False, (
            f"这不是显示器用的 ICC（设备类别是「{device_class}」，"
            "显示器要求 mntr）。强行应用会让画面颜色错乱，已拒绝。"
        )

    before = _read_lists()
    if before is None:
        # 显示器实例换了 / 从没设置过 → 关联键不存在。建键后按「空关联」继续，
        # 而不是把用户挡在「找不到关联项」上（这正是「用着用着不能用了」的成因）
        ok_key, key_msg = _ensure_assoc_key()
        if not ok_key:
            return False, (
                f"{key_msg}。请确认显示器已连接，"
                "并在系统「颜色管理」里给这台显示器添加过配置文件。"
            )
        before = {VALUE_STANDARD: [], VALUE_ADVANCED: []}
        Logger.info(f"ICC 关联项不存在，已新建：{key_msg}")

    name = os.path.basename(path)

    # ── 幂等：已经一模一样就不再动系统 ──
    # 重复写注册表 + 广播 + 重写 LUT 会让桌面反复重绘（图标/光标闪烁）
    ac_on = advanced_color_enabled()
    ramp_probe = read_vcgt(path)
    if _already_applied(before, name, ramp_probe, ac_on):
        return True, f"{version_text} 已经是当前配置，无需重复应用。"

    ok_inst, name, why = _install_profile(path)
    if not ok_inst:
        return False, why

    # 上一次状态：每次覆盖，供「撤销本次应用」用（画面异常时一键退回）
    _save_last(before)
    # 最初基线：只在不存在时写，永不覆盖（这是「还原自己原来的 ICC」的依据）
    if not load_backup():
        save_backup(before)

    # 两份列表都放进目标：机器在 ACM / 标准模式之间切换时都不会丢
    new_standard = [name] + [x for x in before[VALUE_STANDARD]
                             if os.path.basename(str(x)).lower() != name.lower()]
    new_advanced = [name] + [x for x in before[VALUE_ADVANCED]
                             if os.path.basename(str(x)).lower() != name.lower()]
    payload = {VALUE_STANDARD: new_standard, VALUE_ADVANCED: new_advanced}

    ok, msg = _write_lists(payload)
    if not ok:
        return False, msg

    _notify()

    # ── 读回校验：列表里必须真的出现目标文件 ──
    after = _read_lists() or {}
    got_std = any(os.path.basename(str(x)).lower() == name.lower()
                  for x in after.get(VALUE_STANDARD, []))
    got_ac = any(os.path.basename(str(x)).lower() == name.lower()
                 for x in after.get(VALUE_ADVANCED, []))
    if not (got_std or got_ac):
        return False, ("ICC 没有写进系统关联表，系统未接受这次切换。"
                       "请用管理员身份运行，或在系统「颜色管理」里手动添加。")

    # ★ 第 72 轮：写完关联表还不够。
    #   实测这台机器（GTX 750 + Win11）写完 ICMProfileAC 之后，GetDeviceGammaRamp
    #   读回来仍然是**线性**——说明 Windows 只在登录/设备连接时加载 vcgt，运行中
    #   改关联表不会刷新 LUT，屏幕自然「点了没反应」。
    #   所以这里再把 ICC 自带的校准曲线直接写进显卡 LUT，画面才会真的变。
    #   write_lut 内部有三道闸（单调校验 / 原值存盘 / 读回比对失败即回滚）。
    mode = "高级颜色(ACM/HDR)" if ac_on else "标准"
    ramp = ramp_probe
    if not ramp:
        # 没有曲线就完全不动 LUT，但要记一份「此刻的 LUT」快照。
        # 否则「取消」会退到上一次写 LUT 时保存的旧值，跟关联表对不上：
        # 先应用 A（有曲线）再应用 B（无曲线），取消 B 会连 A 的曲线一起退回。
        cur_lut = read_lut()
        if cur_lut:
            _save_lut_file(lut_backup_path(LUT_LAST_NAME), cur_lut)
        return True, (f"{version_text} 已应用（{mode} 模式）。"
                      "这个 ICC 不含校准曲线（vcgt），显卡 LUT 未改动 —— "
                      "它只是一份色彩空间描述，画面本来就不会有变化。")
    dev, _per = lut_deviation(ramp)
    ok_lut, lut_msg = write_lut(ramp)
    if not ok_lut:
        Logger.warn(f"ICC 已写关联表，但 LUT 写入失败：{lut_msg}")
        return True, (f"{version_text} 已写入系统关联（{mode} 模式），"
                      f"但校准曲线没能写进显卡：{lut_msg}。"
                      "画面可能不变，可在本页点「还原原来的 ICC」退回。")
    msg = (f"{version_text} 已应用（{mode} 模式），校准曲线已写入显卡 LUT"
           f"（最大改动 {dev}%）。")
    # 高刷 + HDR/ACM 组合是「驱动周期性重载 LUT」的高发环境，
    # 提前告诉用户退路在哪，而不是等他遇到闪烁再来问。
    freq = display_refresh_rate()
    if freq >= 200:
        msg += (f"（当前刷新率 {freq}Hz。若桌面图标或光标出现闪烁，"
                "点「还原原来的 ICC」可立刻恢复。）")
    return True, msg


def _same_lists(a, b, key):
    """两份关联列表是否等价（按文件名、忽略大小写与顺序之外的内容）。"""
    def norm(src):
        return [os.path.basename(str(x)).lower() for x in (src.get(key) or [])]
    return norm(a) == norm(b)


def _write_back(values, label):
    """把一份关联快照写回系统，并读回校验。返回 (ok, msg)。

    ★ 第 78 轮：已经等于目标就**不写**。还原动作被自动化重复触发时，
      反复写注册表会带动 Explorer 重绘（桌面图标/光标闪烁）。
    """
    payload = {VALUE_STANDARD: list(values.get(VALUE_STANDARD, []) or []),
               VALUE_ADVANCED: list(values.get(VALUE_ADVANCED, []) or [])}
    cur = _read_lists() or {}
    if (_same_lists(cur, payload, VALUE_STANDARD)
            and _same_lists(cur, payload, VALUE_ADVANCED)):
        return True, ""
    ok, msg = _write_lists(payload)
    if not ok:
        return False, msg
    _notify()

    # 读回校验：每份列表里的每一格都要对上（顺序也算，关联表顺序＝优先级）
    after = _read_lists() or {}
    for key in (VALUE_STANDARD, VALUE_ADVANCED):
        want = [os.path.basename(str(x)) for x in payload[key]]
        got = [os.path.basename(str(x)) for x in after.get(key, [])]
        if want != got:
            return False, (
                f"{label}写回后读到的内容与预期不一致（期望 {want or '空'}，"
                f"实际 {got or '空'}）。系统可能拒绝或改写了这次写入。"
            )
    return True, ""


def restore_icc():
    """把显示器 ICC 关联还原成「最初基线」——用户自己原来的配置。

    返回 (ok, msg)。恢复后 msg 里会列出具体还原成哪些 profile，方便用户确认。
    """
    if _writes_blocked():
        return False, "测试进程：已跳过真实 ICC 关联写入（不修改开发机显示设置）"
    data = load_backup()
    if not data:
        return False, (
            "没有找到「原来的 ICC」记录。本程序第一次打开 ICC 页时才会记录基线；"
            "如果这台机器上从没打开过本页，或配置目录里的 icc_assoc_backup.json "
            "被删掉了，就无法还原。可到系统「颜色管理」里手动切回。"
        )

    names = _names_of(data)
    missing = _names_of(data, only_existing=True)
    gone = [n for n in names if n not in missing]

    ok, why = _write_back(data, "原来的 ICC ")
    if not ok:
        return False, why
    # 关联表回去了，显卡 LUT 也要回（否则画面还是被 LUT 拉着偏色）
    lut_ok, lut_msg = restore_lut()
    # 已回到基线，「撤销本次」不再有意义，清掉避免误点
    try:
        for p in (last_path(), lut_backup_path(LUT_LAST_NAME)):
            if p and os.path.exists(p):
                os.unlink(p)
    except Exception:  # noqa: BLE001
        pass

    restore_text = "、".join(missing) if missing else "系统默认（无）"
    if lut_ok:
        lut_part = "，显卡校准曲线也已还原"
    elif "没有 LUT 基线" in lut_msg:
        lut_part = ""
    else:
        lut_part = f"。显卡 LUT：{lut_msg}"
    if gone:
        return True, (f"已还原成：{restore_text}。"
                      f"另有 {len(gone)} 项历史残留（{', '.join(gone)}）"
                      f"的文件已不在色彩目录，系统会自动忽略，不影响显示{lut_part}。")
    return True, f"已还原成你原来的配置：{restore_text}{lut_part}"


def undo_last_apply():
    """撤销「上一次应用」，退回应用之前的状态。

    给「应用后画面不对」用：不用等找到基线，一步回到上一个状态。
    返回 (ok, msg)。
    """
    if _writes_blocked():
        return False, "测试进程：已跳过真实 ICC 关联写入（不修改开发机显示设置）"
    data = load_last()
    if not data:
        return False, "没有可撤销的记录（还没用本程序应用过 ICC，或已撤销过一次）。"
    cur = _read_lists() or {}
    # ★ 第 90 轮：上一次的「应用前状态」如果和现在一模一样，撤销等于什么都没做。
    #   旧实现照样返回成功，调用方（比如自动化「恢复 ICC」）就不会再回退到基线，
    #   用户看到的就是「点了恢复，画面/配置一点没变」。
    if (_same_lists(cur, data, VALUE_STANDARD)
            and _same_lists(cur, data, VALUE_ADVANCED)):
        return False, "当前已经是「上一次应用之前」的状态，无需撤销"
    ok, why = _write_back(data, "上一次的 ICC ")
    if not ok:
        return False, why
    lut_ok, lut_msg = undo_last_lut()
    names = _names_of(data)
    base = f"已撤销，退回：{'、'.join(names) if names else '系统默认（空）'}"
    if lut_ok:
        return True, base + "，显卡 LUT 也已退回上一个状态"
    return True, base


def current_profile_names():
    """当前关联表里的 profile 文件名列表，**真实存在的排前面**。

    注册表里常有死引用（用户删了文件但关联还在，比如卸载过的校色工具）。
    界面的「应用中」标记和「当前 ICC 文件」都取第一个，所以必须把能用的
    排到前面，否则会显示一个根本不存在的文件名。
    """
    names = _names_of(_read_lists())
    if not names:
        return []
    alive = [n for n in names
             if os.path.exists(os.path.join(COLOR_DIR, n))]
    dead = [n for n in names if n not in alive]
    return alive + dead
