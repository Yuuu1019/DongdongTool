"""
Windows 游戏相关系统设置的读写（注册表 / 电源计划）

每项的存储位置与类型都在本机只读核验过才提供写入：
    游戏模式        HKCU\\Software\\Microsoft\\GameBar : AutoGameModeEnabled   (DWORD)
    后台录制与捕获  HKCU\\System\\GameConfigStore : GameDVR_Enabled           (DWORD)
                    HKCU\\...\\CurrentVersion\\GameDVR : AppCaptureEnabled、
                    HistoricalCaptureEnabled                                 (DWORD)
    窗口化游戏优化  HKCU\\Software\\Microsoft\\DirectX\\UserGpuPreferences :
                    DirectXUserGlobalSettings（形如 "AutoHDREnable=1;SwapEffectUpgradeEnable=1;"）
    按游戏 GPU 偏好 同一键下以 exe 路径为值名（本层只做只读读取）
    电源计划        powercfg（本层只做只读读取）
    鼠标加速度      SystemParametersInfoW 的 SPI_GETMOUSE / SPI_SETMOUSE
                    （实时系统参数；「提高指针精确度」= 第三个参数速度非 0）

约定：读取失败返回 None，与「值不存在（exists=False）」严格区分，
调用方不得把读取失败当成默认值或已优化。
"""

import ctypes
import re
import subprocess
import sys
import winreg

# ★ 电源计划活动项优先走原生接口（与系统语言无关），失败再回退 powercfg
from core import power_native
from core import proc_text

HKCU = winreg.HKEY_CURRENT_USER

DIRECTX_KEY = r"Software\Microsoft\DirectX\UserGpuPreferences"
DIRECTX_GLOBAL_VALUE = "DirectXUserGlobalSettings"

# 按程序 GPU 偏好（值名 = exe 路径，内容是 "GpuPreference=2;" 这类字符串）
GPU_PREF_FLAG = "GpuPreference"
GPU_PREF_HIGH = "2"          # 高性能
GPU_PREF_POWER_SAVING = "1"  # 节能
GPU_PREF_DEFAULT = "0"       # 系统默认

GPU_PREF_LABELS = {
    GPU_PREF_HIGH: "高性能",
    GPU_PREF_POWER_SAVING: "节能",
    GPU_PREF_DEFAULT: "系统默认",
}


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


# ══════ 注册表读写 ══════
def read_value(path, name):
    """读取一个用户注册表值。

    返回 {'path','name','value','exists'}；读取失败（权限/异常）返回 None。
    """
    try:
        with winreg.OpenKey(HKCU, path, 0, winreg.KEY_READ) as key:
            try:
                value, _ = winreg.QueryValueEx(key, name)
                return {"path": path, "name": name, "value": value, "exists": True}
            except FileNotFoundError:
                return {"path": path, "name": name, "value": None, "exists": False}
    except FileNotFoundError:
        # 键不存在 → 该值也不存在（保持系统默认）
        return {"path": path, "name": name, "value": None, "exists": False}
    except Exception:
        return None


def write_value(path, name, value):
    """写入 DWORD（int）或字符串（str）；返回 (ok, msg)"""
    try:
        with winreg.CreateKeyEx(HKCU, path, 0, winreg.KEY_SET_VALUE) as key:
            if isinstance(value, int):
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(value))
        return True, "已写入"
    except Exception as e:
        return False, f"写入注册表失败：{e}"


def delete_value(path, name):
    """删除一个注册表值（恢复「原本不存在」的状态）"""
    try:
        with winreg.OpenKey(HKCU, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True, "已删除"
    except FileNotFoundError:
        return True, "值本来就不存在"
    except Exception as e:
        return False, f"删除注册表值失败：{e}"


def restore_value(spec):
    """按快照记录写回或删除，并读回校验；返回 (ok, msg)"""
    if not isinstance(spec, dict) or "path" not in spec or "name" not in spec:
        return False, "快照内容不完整，无法恢复"

    if spec.get("exists"):
        ok, msg = write_value(spec["path"], spec["name"], spec["value"])
    else:
        ok, msg = delete_value(spec["path"], spec["name"])
    if not ok:
        return False, msg

    check = read_value(spec["path"], spec["name"])
    if check is None:
        return False, "写入后无法读回校验"
    if bool(check["exists"]) != bool(spec.get("exists")):
        return False, "写入后状态与记录不一致"
    if spec.get("exists") and check["value"] != spec["value"]:
        return False, f"写入后读回 {check['value']}，与记录 {spec['value']} 不一致"
    return True, "已恢复并校验通过"


# ══════ DirectX 全局设置字符串（窗口化游戏优化 / Auto HDR / VRR） ══════
def parse_flags(text):
    """'a=1;b=0;' → {'a':'1','b':'0'}；无法解析的片段直接忽略"""
    flags = {}
    for part in (text or "").split(";"):
        if "=" in part:
            key, _, value = part.partition("=")
            key = key.strip()
            if key:
                flags[key] = value.strip()
    return flags


def merge_flag(text, key, value):
    """把 key=value 合并进原字符串，保留其它已有项（含无法解析的片段）"""
    parts = [p for p in (text or "").split(";") if p.strip()]
    out = []
    found = False
    for part in parts:
        name = part.split("=")[0].strip()
        if name == key:
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(part.strip())
    if not found:
        out.append(f"{key}={value}")
    return ";".join(out) + ";"


# ══════ 电源计划（只读读取 + 用户确认后的切换） ══════
def _run_powercfg_raw(args):
    """执行 powercfg 子命令，返回 (returncode, stdout, stderr)。

    测试可整体替换本函数，避免真实调用 powercfg。

    ★ 必须按字节捕获再解码（core/proc_text.py）：Python 3.14 默认 UTF-8 模式
    下 `text=True` 会用 UTF-8 解 powercfg 的 GBK 输出，解码在读取线程里失败、
    异常被吞，stdout 直接变成 None——现象就是「返回 0 但没有输出」，
    电源计划列表整列为空。
    """
    return proc_text.run_text(
        ["powercfg"] + args, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _run_powercfg(args):
    """只读命令：成功返回 stdout，否则返回空字符串（与历史行为一致）"""
    code, out, _ = _run_powercfg_raw(args)
    return out if code == 0 else ""


_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
)


def _is_valid_guid(guid):
    return bool(guid) and bool(_GUID_RE.match(str(guid).strip()))


def _parse_schemes(text):
    """从 powercfg 输出里提取 (guid, 名称)；不依赖输出语言"""
    schemes = []
    for line in (text or "").splitlines():
        match = re.search(r"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})", line)
        if not match:
            continue
        name = ""
        named = re.search(r"\(([^)]*)\)", line)
        if named:
            name = named.group(1).strip()
        schemes.append((match.group(1).lower(), name))
    return schemes


def list_power_schemes():
    """本机全部电源计划 [(guid, 名称)]；读取失败返回 []"""
    return _parse_schemes(_run_powercfg(["/list"]))


def get_active_power_scheme():
    """当前电源计划 (guid, 名称)；读取失败返回 (None, None)

    先按 powercfg 文本解析（保持既有行为），解析不到再用 PowrProf 原生接口
    兜底：文本解析依赖输出格式，换语言/换系统版本可能整段看不懂，那时原生
    接口能直接拿到 GUID，不至于把「看不懂」当成「没有计划」。
    名称仍按 GUID 在 /list 结果里匹配，不依赖「活动方案」的本地化标记文字。
    """
    schemes = _parse_schemes(_run_powercfg(["/getactivescheme"]))
    if schemes:
        guid = schemes[0][0]
        for g, name in list_power_schemes():
            if g.lower() == guid.lower():
                return guid, name
        return schemes[0]

    # ── 兜底：PowrProf 原生接口（与系统语言无关）──
    guid = power_native.get_active_scheme_guid()
    if not guid:
        return None, None
    for g, name in list_power_schemes():
        if g.lower() == guid.lower():
            return guid, name
    return guid, (power_native.get_friendly_name(guid) or "")


def _powercfg_error_hint(detail, code):
    """把 powercfg 的原始报错翻译成用户能照做的说明。

    ★ 第 64 轮：实测部分机器上 `powercfg /setactive` 返回 1，报
    「对于此电源方案或电源设置，存在多个组策略覆盖设置」—— 这是机器被
    组策略或厂商电源软件接管了，不是本软件的问题，但原文没人看得懂。
    """
    low = (detail or "").lower()
    if "组策略" in (detail or "") or "group policy" in low:
        return ("这台机器的电源计划被组策略锁住了，Windows 拒绝切换。"
                "常见来源：企业策略、系统优化工具、笔记本厂商的电源管理软件"
                "（联想/华硕/微星等）。可在「组策略编辑器 → 管理模板 → 系统 → "
                "电源管理」里检查，或先卸掉那类接管软件。")
    if "拒绝访问" in (detail or "") or "access is denied" in low or code == 5:
        return "没有权限切换电源计划，请以管理员身份运行本程序后重试。"
    if "不存在" in (detail or "") or "not exist" in low:
        return "本机没有这个电源计划（可能被删除或从没创建过），请换一个目标。"
    if code == 1 and not (detail or "").strip():
        return "powercfg 拒绝执行，且没给原因。多半是权限不足或电源计划被第三方软件占用。"
    return ""


def _native_fallback_allowed():
    """是否允许调原生电源接口。

    测试进程一律不许：那会真的改开发机的电源计划。用 sys.modules 判定，
    `_enter_production_like` 那套 argv 伪装绕不过去。
    """
    return ("tests" not in sys.modules) and ("unittest" not in sys.modules)


# ══════ 电源计划：系统级持久化 ══════
# 这两处注册表才是「重启后系统按什么计划启动」的答案，和本软件是否运行无关：
#   · HKLM\SYSTEM\...\Power\User\PowerSchemes:ActivePowerScheme  —— 系统启动时读取
#   · HKLM\SOFTWARE\Policies\...\Power\PowerSettings:ActivePowerScheme
#     —— 组策略强制项。存在时 powercfg /setactive 会被拒（"多个组策略覆盖设置"），
#        且每次策略刷新/开机都会把计划刷回它，这就是「重启后电源计划失效」的真凶。
POWER_POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Power\PowerSettings"
POWER_ACTIVE_KEY = r"SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes"
POWER_ACTIVE_VALUE = "ActivePowerScheme"


def _read_hklm_value(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as k:
            value, _type = winreg.QueryValueEx(k, name)
        return str(value).strip().lower()
    except Exception:                                  # noqa: BLE001
        return None


def read_policy_active_scheme():
    """组策略强制的活动计划 GUID；没有该策略返回 None。"""
    return _read_hklm_value(POWER_POLICY_KEY, POWER_ACTIVE_VALUE)


def read_system_active_scheme():
    """系统注册表记录的活动计划 GUID（开机就按它加载）。"""
    return _read_hklm_value(POWER_ACTIVE_KEY, POWER_ACTIVE_VALUE)


def scheme_exists(guid):
    """本机是否真的存在这个电源计划（注册表里有它的子树）。"""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            rf"{POWER_ACTIVE_KEY}\{str(guid).strip().lower()}",
            0, winreg.KEY_READ,
        ):
            return True
    except Exception:                                  # noqa: BLE001
        return False


def _system_write_allowed():
    """是否允许写 HKLM 电源注册表。测试进程一律不许（会改开发机真实设置）。"""
    return ("tests" not in sys.modules) and ("unittest" not in sys.modules)


def write_active_scheme_system(guid, elevate=False):
    """把活动计划直接写进系统注册表，返回 (ok, msg)。

    写两处：
      · 系统启动值 ActivePowerScheme（重启后 Windows 自己加载，不需要本软件）
      · 组策略强制项（仅当它原本存在时才改，不凭空新建一条策略）
    非管理员时：`elevate=True` 才弹 UAC 提权写（只在用户主动点「应用」时用；
    启动校验 / 自动化动作一律 False，绝不在后台弹 UAC）。
    """
    if not _is_valid_guid(guid):
        return False, "电源计划 GUID 格式无效，未写入系统"
    if not _system_write_allowed():
        return False, "测试环境禁止写入系统电源注册表"

    target = str(guid).strip().lower()
    if not scheme_exists(target):
        return False, "本机没有这个电源计划（可能已被删除），未写入系统"

    if not is_admin():
        # 普通用户最常见的情况：powercfg 已经让系统把启动值写好了，
        # 这时什么都不用做，更不能因此报「失败」或弹 UAC。
        if read_system_active_scheme() == target:
            return True, "系统启动值已是该计划，无需额外写入"
        # 确实没写进去（策略锁定 / powercfg 假成功）：只有用户主动操作
        # （elevate=True）才弹 UAC；后台调用如实返回需要管理员。
        if not elevate:
            return False, "需要管理员权限才能写系统电源计划（请以管理员身份运行本程序）"
        return _elevated_write_system(target)

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, POWER_ACTIVE_KEY, 0, winreg.KEY_SET_VALUE
        ) as k:
            winreg.SetValueEx(k, POWER_ACTIVE_VALUE, 0, winreg.REG_SZ, target)
    except Exception as e:                             # noqa: BLE001
        return False, f"写入系统活动计划失败：{e}"

    notes = ["系统活动计划已写入"]
    if read_policy_active_scheme() is not None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, POWER_POLICY_KEY, 0, winreg.KEY_SET_VALUE
            ) as k:
                winreg.SetValueEx(k, POWER_ACTIVE_VALUE, 0, winreg.REG_SZ, target)
            notes.append("组策略电源计划已同步")
        except Exception as e:                         # noqa: BLE001
            # 策略项改不了：系统启动值仍然写好了，但策略刷新可能又盖回去
            notes.append(f"组策略项改写失败（{e}）")

    now = read_system_active_scheme()
    if now != target:
        return False, f"写入后读回不一致（当前 {now}），未生效"
    return True, "；".join(notes)


def _elevated_write_system(target):
    """UAC 提权一次性写两处注册表（非管理员 + 组策略锁定时用）。"""
    from core.monitor import _run_elevated_powershell  # 复用既有提权通路

    cmd = (
        "$p='HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Power\\User\\PowerSchemes';"
        f"Set-ItemProperty -Path $p -Name ActivePowerScheme -Value '{target}' -Type String;"
        "$q='HKLM:\\SOFTWARE\\Policies\\Microsoft\\Power\\PowerSettings';"
        "if (Test-Path $q) { Set-ItemProperty -Path $q -Name ActivePowerScheme "
        f"-Value '{target}' -Type String }}"
    )
    rc, err = _run_elevated_powershell(cmd, timeout=30)
    if err:
        return False, f"写系统电源计划需要管理员授权：{err}"
    if rc != 0:
        return False, f"提权写入系统电源计划失败（PowerShell 返回 {rc}）"
    now = read_system_active_scheme()
    if now != target:
        return False, f"提权写入后读回不一致（当前 {now}），未生效"
    return True, "已通过管理员授权写入系统电源计划（含组策略项）"


def set_active_power_scheme(guid, elevate=False):
    """切换当前电源计划并写进系统（重启后保持），返回 (ok, msg)。

    三条通路叠加：
      1. powercfg /setactive —— 常规机器一次搞定；
      2. PowrProf 原生接口 —— powercfg 被拦时的备用通路；
      3. 直接写 HKLM 注册表 —— 让**重启后系统自己**加载这个计划，
         不依赖本软件运行；组策略强制项存在时同步改掉，否则每次策略刷新
         都会把计划刷回去（这是「重启后电源计划失效」的真凶）。
    `elevate=True`：非管理员且被策略锁定时允许弹一次 UAC（仅用户主动应用时）。
    """
    if not _is_valid_guid(guid):
        return False, "电源计划 GUID 格式无效，未切换"
    target = str(guid).strip().lower()

    code, out, err = _run_powercfg_raw(["/setactive", target])
    detail = (err or out or "").strip() or "powercfg 未返回错误信息"
    in_session = code == 0
    native_used = False
    native_msg = ""

    if not in_session and _native_fallback_allowed():
        # 回退原生接口：某些机器 powercfg 被策略拦，PowerSetActiveScheme 能过。
        try:
            ok_native, native_msg = power_native.set_active_scheme(target)
            if ok_native:
                in_session = True
                native_used = True
        except Exception as e:                         # noqa: BLE001
            native_msg = f"原生接口异常：{e}"

    # 系统级持久化：先看系统启动值。powercfg 在普通权限下本来就会把它写好，
    # 已经是目标就什么都不做（普通用户绝不该因为「没管理员」被误报失败）；
    # 只有真的没写进去（策略锁定 / powercfg 假成功）才补写注册表。
    persisted, persist_msg = False, ""
    try:
        sys_now = read_system_active_scheme()
        if sys_now == target:
            persisted, persist_msg = True, "系统启动值已同步"
        elif in_session and read_policy_active_scheme() is None:
            # 标准通路（powercfg）成功 + 本机没有组策略强制：
            # Windows 自己负责把启动值落盘，不能因为一次读回时序差就弹 UAC
            persisted, persist_msg = True, "powercfg 已写入系统启动值"
        elif sys_now is None and in_session:
            persisted, persist_msg = True, "powercfg 已写入系统启动值"
        else:
            persisted, persist_msg = write_active_scheme_system(
                target, elevate=elevate)
    except Exception as e:                             # noqa: BLE001
        persist_msg = f"写系统注册表异常：{e}"

    via = "（原生接口）" if native_used else ""
    if in_session and persisted:
        return True, f"已切换电源计划{via}并写入系统，重启后仍然生效"
    if in_session:
        return True, (
            f"已切换电源计划{via}（当前已生效）；"
            f"{persist_msg or '未能写入系统'}，重启后可能回到原计划"
        )
    if persisted:
        return True, (
            "已写入系统电源计划，重启后自动生效"
            f"（当前会话可能仍是旧计划）：{persist_msg}"
        )

    hint = _powercfg_error_hint(detail, code)
    msg = f"切换电源计划失败（powercfg 返回 {code}）：{detail}"
    if native_msg:
        msg = f"{msg}\n原生接口：{native_msg}"
    if hint:
        msg = f"{msg}\n{hint}"
    if persist_msg:
        msg = f"{msg}\n系统写入失败：{persist_msg}"
    return False, msg


# ══════ 按游戏的 GPU 偏好（只读） ══════
def list_gpu_preferences():
    """列出已设置 GPU 偏好的程序 {值名: 内容}；读取失败返回 None"""
    prefs = {}
    try:
        with winreg.OpenKey(HKCU, DIRECTX_KEY, 0, winreg.KEY_READ) as key:
            count = winreg.QueryInfoKey(key)[1]
            for i in range(count):
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                if name != DIRECTX_GLOBAL_VALUE:
                    prefs[name] = value
    except FileNotFoundError:
        return prefs
    except Exception:
        return None
    return prefs


def get_gpu_preference(exe_path):
    """读取某个程序的 GPU 偏好；返回状态 dict，读取失败返回 None。

    state 取值：
        high         高性能
        power_saving 节能
        default      系统默认（值不存在，或 GpuPreference=0）
        unknown      值存在但无法识别
    返回结构：{"state": ..., "spec": read_value 的结果}。
    """
    spec = read_value(DIRECTX_KEY, exe_path)
    if spec is None:
        return None
    if not spec["exists"]:
        return {"state": "default", "spec": spec}

    pref = parse_flags(spec["value"]).get(GPU_PREF_FLAG)
    state = {
        GPU_PREF_HIGH: "high",
        GPU_PREF_POWER_SAVING: "power_saving",
        GPU_PREF_DEFAULT: "default",
    }.get(pref, "unknown")
    return {"state": state, "spec": spec}


# ══════ 已核验的设置位置（供优化项目引用） ══════
GAME_MODE_PATH = r"Software\Microsoft\GameBar"
GAME_MODE_VALUE = "AutoGameModeEnabled"

GAMEDVR_STORE_PATH = r"System\GameConfigStore"
GAMEDVR_STORE_VALUE = "GameDVR_Enabled"

GAMEDVR_PATH = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"
GAMEDVR_CAPTURE_VALUE = "AppCaptureEnabled"
GAMEDVR_HISTORY_VALUE = "HistoricalCaptureEnabled"

WINDOWED_OPT_FLAG = "SwapEffectUpgradeEnable"


# ══════ 鼠标加速度（「提高指针精确度」） ══════
# Windows 正式 API SystemParametersInfoW：
#     SPI_GETMOUSE 把 [阈值1, 阈值2, 速度] 三个 int 写进 pvParam；
#     SPI_SETMOUSE 按同样结构设置。速度（第 3 个值）非 0 表示加速度开启。
# 写入时带 SPIF_UPDATEINIFILE | SPIF_SENDCHANGE：同时落盘并广播设置变更，
# 不需要再手动改注册表。恢复时按快照原样写回全部三个参数。
SPI_GETMOUSE = 0x0003
SPI_SETMOUSE = 0x0004
SPIF_UPDATEINIFILE = 0x0001
SPIF_SENDCHANGE = 0x0002


def _user32():
    """user32 的取用入口（供测试替换，避免真实系统调用）"""
    return ctypes.windll.user32


def read_mouse_params():
    """读取当前 [阈值1, 阈值2, 速度]；读取失败返回 None。"""
    try:
        buf = (ctypes.c_int * 3)()
        if not _user32().SystemParametersInfoW(SPI_GETMOUSE, 0, buf, 0):
            return None
        return [int(buf[0]), int(buf[1]), int(buf[2])]
    except Exception:
        return None


def mouse_acceleration_enabled():
    """当前鼠标加速度状态：True 开启 / False 关闭 / None 无法检测。"""
    params = read_mouse_params()
    if params is None:
        return None
    return params[2] != 0


def write_mouse_params(params):
    """写入 [阈值1, 阈值2, 速度] 三个参数（实时生效并落盘）；返回 (ok, msg)。"""
    if not isinstance(params, (list, tuple)) or len(params) != 3:
        return False, "鼠标参数不完整，未写入"
    try:
        buf = (ctypes.c_int * 3)(*[int(v) for v in params])
        if not _user32().SystemParametersInfoW(
            SPI_SETMOUSE, 0, buf, SPIF_UPDATEINIFILE | SPIF_SENDCHANGE
        ):
            return False, "SystemParametersInfoW 写入鼠标设置失败"
        return True, "已写入"
    except Exception as e:
        return False, f"写入鼠标设置失败：{e}"


def restore_mouse_params(spec):
    """按快照记录精确还原三个鼠标参数并读回校验；返回 (ok, msg)。

    只写回快照里的三个原参数，不触碰鼠标速度滑块等其他任何设置。
    """
    params = spec.get("params") if isinstance(spec, dict) else None
    if not isinstance(params, (list, tuple)) or len(params) != 3:
        return False, "快照内容不完整，无法恢复"

    ok, msg = write_mouse_params(list(params))
    if not ok:
        return False, msg

    check = read_mouse_params()
    if check is None:
        return False, "写入后无法读回校验"
    if [int(v) for v in check] != [int(v) for v in params]:
        return False, f"写入后读回 {check}，与记录 {list(params)} 不一致"
    return True, "已恢复并校验通过"
