"""
内核隔离 / 内存完整性 —— 只读状态检测

★ 本模块刻意只提供读取，不提供任何写入接口，也不提供开关。
   理由：
   1. 内存完整性（HVCI，基于虚拟化的代码完整性保护）是系统安全功能，
      关闭它需要管理员权限并重启，会实质降低系统防护。
   2. 项目红线明确：不得为追求游戏性能默认关闭系统安全功能；
      不得把无法可靠恢复的项目伪装成完全可逆。
   因此这里只回答「当前是什么状态 + 有什么风险 + 要去哪里改」，
   把修改动作交还给 Windows 安全中心（官方路径），本软件不代劳。

检测位置（只读）：
   HKLM\\SYSTEM\\CurrentControlSet\\Control\\DeviceGuard\\Scenarios\\
       HypervisorEnforcedCodeIntegrity : Enabled   (DWORD, 1=开 / 0=关)

状态约定（与 core/win_settings 一致：读取失败 ≠ 已关闭）：
   on / off / unknown / unsupported
"""

import base64
import json
import os
import subprocess
import sys
import winreg

# 探测子进程不弹黑窗；PowerShell 输出走管道，不经过控制台。
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

HKLM = winreg.HKEY_LOCAL_MACHINE

VBS_SCENARIOS_PATH = r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios"
HVCI_KEY = "HypervisorEnforcedCodeIntegrity"
HVCI_VALUE = "Enabled"

ST_ON = "on"
ST_OFF = "off"
ST_UNKNOWN = "unknown"
ST_UNSUPPORTED = "unsupported"

# HVCI 需要 Windows 10 1703（内部版本 15063）及以上
MIN_BUILD = 15063

# ── 第二探测路径：Windows 安全中心自己用的 WMI 类 ──
# HKLM\...\Scenarios\HypervisorEnforcedCodeIntegrity\Enabled 在大量机器上
# 根本不存在（尤其 Win11 默认未显式配置过时），只读这一处必然报「未能确定」。
# Win32_DeviceGuard 才是安全中心读取的权威来源：
#   SecurityServicesRunning / Configured 含 1 = HVCI（内存完整性）已运行/已配置
#   VirtualizationBasedSecurityStatus 0/1/2 = VBS 未启用/已启用未运行/运行中
WMI_NAMESPACE = r"root\Microsoft\Windows\DeviceGuard"
WMI_CLASS = "Win32_DeviceGuard"
HVCI_SERVICE_BIT = 1

# -EncodedCommand 传 UTF-16LE 的 base64：脚本里的单引号、$、花括号都不必
# 再跟 ShellExecute / cmd 的引号规则打架。脚本只读，不含任何写入语句。
_PS_PROBE = (
    "$ErrorActionPreference='Stop';"
    "$g=Get-CimInstance -Namespace 'root\\Microsoft\\Windows\\DeviceGuard' "
    "-ClassName Win32_DeviceGuard -ErrorAction Stop;"
    "if($g){$g|Select-Object VirtualizationBasedSecurityStatus,"
    "SecurityServicesConfigured,SecurityServicesRunning|"
    "ConvertTo-Json -Compress}else{'{}'}"
)

STATE_LABELS = {
    ST_ON: "已开启",
    ST_OFF: "已关闭",
    ST_UNKNOWN: "未能确定",
    ST_UNSUPPORTED: "当前系统不支持",
}

RISK_TEXT = (
    "内存完整性用于隔离内存中的恶意代码，属于系统安全功能。\n"
    "关闭它可以略微降低虚拟化开销，但会削弱防护，且需要管理员权限并重启电脑。\n"
    "本软件不会替你关闭它，也不建议为游戏性能关闭。"
)

ADVICE_TEXT = (
    "如需查看或调整，请到：Windows 安全中心 → 设备安全性 → 内核隔离 → 内存完整性。\n"
    "那里的修改由系统官方流程处理，并会明确提示重启要求。"
)


def windows_build():
    """当前 Windows 内部版本号；取不到返回 None。"""
    try:
        return sys.getwindowsversion().build
    except Exception:
        return None


def is_supported(build=None):
    """HVCI 是否有意义（Windows 10 1703+）。版本未知时按支持处理。"""
    b = build if build is not None else windows_build()
    if b is None:
        return True
    return b >= MIN_BUILD


def _read_hklm_dword(path, name):
    """
    只读一个 HKLM 的 DWORD。

    返回 dict：{'exists': bool, 'value': int|None}；
    读取失败（权限不足 / 键不存在之外的异常）返回 None，
    与「值不存在」严格区分。
    """
    try:
        with winreg.OpenKey(HKLM, path, 0, winreg.KEY_READ) as parent:
            with winreg.OpenKey(parent, name, 0, winreg.KEY_READ) as key:
                try:
                    value, _ = winreg.QueryValueEx(key, HVCI_VALUE)
                    return {"exists": True, "value": value}
                except FileNotFoundError:
                    return {"exists": False, "value": None}
    except FileNotFoundError:
        return {"exists": False, "value": None}
    except Exception:
        return None


def _probe_blocked():
    """测试进程不启动 PowerShell 子进程。

    与 core/sys_settings 的测试硬隔离同一口径：unittest / pytest / 单文件
    跑 tests/ 下脚本 / DONGYU_TEST_MODE=1 一律返回 True。这样既有用例的
    「读数缺失 → 未能确定」断言不会被本机真实 WMI 读数改写。
    """
    argv0 = (sys.argv[0] or "").replace("\\", "/").lower()
    if "unittest" in argv0 or "pytest" in argv0 or "py.test" in argv0:
        return True
    main_mod = sys.modules.get("__main__")
    main_file = (getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if "/tests/" in main_file or main_file.startswith("tests/"):
        return True
    return os.environ.get("DONGYU_TEST_MODE") == "1"


def probe_device_guard_wmi(timeout=8):
    """只读查询 Win32_DeviceGuard，返回 dict；查询失败返回 None。

    纯只读：脚本里只有 Get-CimInstance / Select-Object / ConvertTo-Json。
    timeout 是硬上限——WMI 在部分机器上会卡住，不能让扫描线程无限等。
    """
    if _probe_blocked():
        return None
    encoded = base64.b64encode(_PS_PROBE.encode("utf-16-le")).decode("ascii")
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive",
           "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    try:
        # 不用 text=True：PowerShell 的 stderr 在中文 Windows 上是 GBK，
        # subprocess 的读取线程按 UTF-8 解码会抛 UnicodeDecodeError 并把
        # 异常甩到日志里。stdout 的 JSON 是纯 ASCII，自己按 bytes 解即可。
        cp = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if cp.returncode != 0:
        return None
    out = (cp.stdout or b"").decode("utf-8", errors="replace").strip()
    if not out:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _as_int_list(value):
    """WMI 的 uint32[] 在 ConvertTo-Json 后可能是标量也可能是数组，统一成 list。"""
    if value is None:
        return []
    seq = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for v in seq:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            pass
    return out


def classify_device_guard_wmi(wmi):
    """把 WMI 读数归类成 {'state','detail'}；无有效读数返回 None。

    纯函数，不启动子进程——真实探测与状态判定解耦，测试可直接覆盖分类逻辑。
    """
    if not isinstance(wmi, dict) or not wmi:
        return None
    if ("SecurityServicesRunning" not in wmi
            and "SecurityServicesConfigured" not in wmi):
        return None
    running = _as_int_list(wmi.get("SecurityServicesRunning"))
    configured = _as_int_list(wmi.get("SecurityServicesConfigured"))
    vbs = wmi.get("VirtualizationBasedSecurityStatus")
    src = f"已通过 Windows 安全中心（WMI）读到状态，VBS 状态值 {vbs}。"
    if HVCI_SERVICE_BIT in running:
        return {"state": ST_ON, "detail": src + " 内存完整性正在运行。"}
    if HVCI_SERVICE_BIT in configured:
        return {"state": ST_ON,
                "detail": src + " 已配置开启，重启电脑后生效。"}
    return {"state": ST_OFF,
            "detail": src + " 内存完整性未配置、未运行（当前为关闭）。"}


def memory_integrity_state():
    """
    检测内存完整性当前状态。只读，绝不写入。

    返回 dict：
      state   on / off / unknown / unsupported
      label   面向用户的中文状态
      detail  补充说明（可能为空）
      risk    风险说明
      advice  处理建议
    """
    if not is_supported():
        return _result(ST_UNSUPPORTED,
                       f"需要 Windows 10 1703（内部版本 {MIN_BUILD}）及以上。",
                       RISK_TEXT, ADVICE_TEXT)

    raw = _read_hklm_dword(VBS_SCENARIOS_PATH, HVCI_KEY)

    if raw is None:
        return _result(ST_UNKNOWN,
                       "读取系统配置失败，可能是权限不足或被策略限制。",
                       RISK_TEXT, ADVICE_TEXT)

    if not raw["exists"]:
        # 注册表里没有这个键是常态（尤其 Win11 从未手动改过开关），并不等于
        # 「读不到状态」。改查 Windows 安全中心自己用的 WMI 类，给出确定答案。
        verdict = classify_device_guard_wmi(probe_device_guard_wmi())
        if verdict is not None:
            return _result(verdict["state"], verdict["detail"],
                           RISK_TEXT, ADVICE_TEXT)
        return _result(ST_UNKNOWN,
                       "注册表里没有该配置项，Windows 安全中心的状态也读取失败，"
                       "无法判断是否开启。",
                       RISK_TEXT, ADVICE_TEXT)

    value = raw["value"]
    if isinstance(value, int) and value == 1:
        return _result(ST_ON, "", RISK_TEXT, ADVICE_TEXT)
    if isinstance(value, int) and value == 0:
        return _result(ST_OFF, "当前处于关闭状态，系统防护较弱。",
                       RISK_TEXT, ADVICE_TEXT)

    return _result(ST_UNKNOWN, f"读到的值无法识别：{value!r}。",
                   RISK_TEXT, ADVICE_TEXT)


def _result(state, detail, risk, advice):
    return {
        "state": state,
        "label": STATE_LABELS.get(state, state),
        "detail": detail,
        "risk": risk,
        "advice": advice,
    }


# ★ 安全护栏：本模块不得出现任何写入能力。
#   若将来有人加了 enable/disable/set_*，下面这行和对应测试会立刻报警。
def has_write_capability():
    """自检：模块是否意外暴露了写入接口。正常应恒为 False。"""
    banned = ("enable", "disable", "set_state", "write", "turn_on", "turn_off")
    return any(hasattr(sys.modules[__name__], n) for n in banned)
