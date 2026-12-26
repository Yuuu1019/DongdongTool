"""停止 / 恢复 Windows 自动更新。

在任意 Windows 10/11 上都有效的做法是两条并用：

1. **服务**：把 `wuauserv`（Windows Update）、`UsoSvc`（更新协调器）、
   `WaaSMedicSvc`（更新医生）设为「禁用」并停掉。只停不设，系统会自己拉起来；
   只设不停，当前这次检查还会跑完。
2. **组策略**：写 `NoAutoUpdate=1` 与 `SetDisableUXWUAccess=1`。
   只靠服务禁用，WaaSMedicSvc 有机会把它们改回去；只靠策略，部分家用版
   对功能更新不完全生效。

恢复时按**操作前快照**原样写回（服务启动类型 + 策略值原来是否存在）。
没有快照就退回 Windows 默认值（wuauserv 手动、UsoSvc 自动、WaaSMedicSvc 手动），
所以即使用户换了台机器来恢复，也不会把系统改成奇怪状态。

只做本机、可逆的改动：不删文件、不清更新缓存、不碰 BITS（别的软件也在用）。
需要管理员权限；没有权限时返回 `need_admin`，由界面提示用户重启到管理员。
"""

import json
import os
import subprocess
import sys
from datetime import datetime

from core import elevate

#: 需要停用 / 恢复的更新相关服务。UsoSvc 与 WaaSMedicSvc 在旧版本上可能不存在。
SERVICES = ("wuauserv", "UsoSvc", "WaaSMedicSvc")

#: Windows 默认启动类型（2=自动 3=手动 4=禁用），用于没有快照时恢复
DEFAULT_START = {"wuauserv": 3, "UsoSvc": 2, "WaaSMedicSvc": 3}

#: 启动类型数字 → sc config 的参数
_START_ARG = {2: "auto", 3: "demand", 4: "disabled"}

#: 策略项：(注册表子键, 值名)
POLICY_VALUES = (
    (r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU", "NoAutoUpdate"),
    (r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate", "SetDisableUXWUAccess"),
)

SNAPSHOT_NAME = "windows_update_snapshot.json"


# ─────────────────────────── 基础读写 ───────────────────────────
def _sc(*args):
    """调用 sc.exe，返回 (退出码, 输出)。永远不弹控制台窗口。"""
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                       "System32", "sc.exe")
    if not os.path.isfile(exe):
        exe = "sc"
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except Exception as e:                             # noqa: BLE001
        return -1, str(e)


def _read_service_start(name):
    """从注册表读服务启动类型；服务不存在返回 None。

    读注册表而不是解析 `sc qc` 输出：后者随系统语言变，中文 Windows 上
    标签是「启动类型」，解析必然出错。
    """
    try:
        import winreg
        path = rf"SYSTEM\CurrentControlSet\Services\{name}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            value, _ = winreg.QueryValueEx(key, "Start")
            return int(value)
    except FileNotFoundError:
        return None
    except Exception:                                  # noqa: BLE001
        return None


def _set_service_start(name, start_type):
    arg = _START_ARG.get(int(start_type))
    if arg is None:
        return False
    code, _ = _sc("config", name, "start=", arg)
    return code == 0


def _stop_service(name):
    code, out = _sc("stop", name)
    # 1062 = 服务未启动；1051/1060 = 服务不存在，都算「已经不在跑」
    return code in (0, 1062, 1051, 1060) or "1062" in out


def _read_policy(path, name):
    """返回策略值；值或键不存在返回 None。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return int(value)
    except Exception:                                  # noqa: BLE001
        return None


def _write_policy(path, name, value):
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, path, 0,
                                winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))
        return True
    except Exception:                                  # noqa: BLE001
        return False


def _delete_policy(path, name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
            winreg.DeleteValue(key, name)
        return True
    except Exception:                                  # noqa: BLE001
        return False


# ─────────────────────────── 快照 ───────────────────────────
def snapshot_path():
    from core.config import resolve_data_dir
    return os.path.join(str(resolve_data_dir()), SNAPSHOT_NAME)


def _load_snapshot():
    try:
        with open(snapshot_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:                                  # noqa: BLE001
        return None


def _save_snapshot(data):
    try:
        path = snapshot_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:                                  # noqa: BLE001
        return False


def _drop_snapshot():
    try:
        os.unlink(snapshot_path())
    except Exception:                                  # noqa: BLE001
        pass


# ─────────────────────────── 状态 ───────────────────────────
def read_status():
    """读取当前状态。

    stopped：策略已写且所有存在的服务都是「禁用」；
    partial：只做了一半（例如策略在、服务被系统改回去了）。
    """
    starts = {name: _read_service_start(name) for name in SERVICES}
    policy = all(_read_policy(path, name) == 1 for path, name in POLICY_VALUES)
    present = {k: v for k, v in starts.items() if v is not None}
    all_disabled = bool(present) and all(v == 4 for v in present.values())

    if policy and all_disabled:
        state = "stopped"
    elif policy or any(v == 4 for v in present.values()):
        state = "partial"
    else:
        state = "on"

    return {
        "state": state,
        "stopped": state == "stopped",
        "policy": policy,
        "services": starts,
        "elevated": elevate.is_admin(),
        "has_snapshot": _load_snapshot() is not None,
    }


# ─────────────────────────── 停止 / 恢复 ───────────────────────────
def stop_updates():
    """停止自动更新。返回 (ok, code, 明细字符串)。"""
    if not elevate.is_admin():
        return False, "need_admin", ""

    status = read_status()
    if status["state"] == "stopped":
        return True, "already", ""

    # 只有在「还没停」的时候才拍快照，避免把「已停止」的状态当成原始状态存下来
    snapshot = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "services": {name: _read_service_start(name) for name in SERVICES},
        "policy": {f"{path}|{name}": _read_policy(path, name)
                   for path, name in POLICY_VALUES},
    }
    _save_snapshot(snapshot)

    failed = []
    for name in SERVICES:
        if _read_service_start(name) is None:
            continue                                   # 这台机器没这个服务
        _stop_service(name)
        if not _set_service_start(name, 4):
            failed.append(name)

    for path, name in POLICY_VALUES:
        if not _write_policy(path, name, 1):
            failed.append(name)

    status = read_status()
    if status["state"] == "stopped":
        return True, "ok", ""
    if failed:
        return False, "partial", "、".join(failed)
    return False, "unknown", ""


def resume_updates():
    """恢复自动更新。有快照就原样写回，没有就退回 Windows 默认值。"""
    if not elevate.is_admin():
        return False, "need_admin", ""

    snapshot = _load_snapshot() or {}
    saved_services = snapshot.get("services") or {}
    saved_policy = snapshot.get("policy") or {}

    failed = []
    for name in SERVICES:
        saved = saved_services.get(name)
        target = saved if isinstance(saved, int) else DEFAULT_START.get(name, 3)
        if _read_service_start(name) is None:
            continue
        if not _set_service_start(name, target):
            failed.append(name)

    for path, name in POLICY_VALUES:
        key = f"{path}|{name}"
        if key in saved_policy:
            old = saved_policy[key]
            if old is None:
                _delete_policy(path, name)
            else:
                if not _write_policy(path, name, int(old)):
                    failed.append(name)
        else:
            _delete_policy(path, name)                 # 没有快照：删掉策略即恢复默认

    # 让更新服务立刻可用（是否真的起来由系统决定，失败不影响结果）
    _sc("start", "wuauserv")
    _drop_snapshot()

    status = read_status()
    if status["state"] == "on":
        return True, "ok", ""
    if failed:
        return False, "partial", "、".join(failed)
    return False, "unknown", ""
