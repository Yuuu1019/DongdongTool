"""
Game DVR 组策略 —— 只读检测

★ 本模块刻意只提供读取，绝不提供任何写入接口，也绝不修改 HKLM。
   理由：
   1. 本项目「后台录制与捕获」(core/optimize.GameDvrItem) 只写两处 HKCU：
         System\\GameConfigStore : GameDVR_Enabled
         Software\\Microsoft\\Windows\\CurrentVersion\\GameDVR : AppCaptureEnabled / HistoricalCaptureEnabled
      缺 HKLM 的组策略项。若组策略已禁用 Xbox 游戏录制（AllowGameDVR=0），
      只改 HKCU 会「点了没反应」，用户误以为成功。
   2. 项目红线明确：不得为追求性能默认关闭系统安全/策略功能；
      读不到策略时不能把「不确定」伪装成「已受限」。
   因此这里只回答「是否被组策略限制」，把修改动作交还给组策略（官方路径）。

检测位置（只读）：
   HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\GameDVR : AllowGameDVR
     - 键 / 值不存在（未配置） → 不受组策略限制（用户可通过 HKCU 控制）
     - 值 == 1                → 允许（未限制）
     - 值 == 0                → 已被组策略禁用（HKCU 修改不会生效）
     - 读取失败（权限不足等）  → 未能确定（保守提示，不误判为限制）

状态约定：allowed / restricted / unknown

参考：dev/winhance_source_map.md（WinHance gaming-xbox-game-dvr 的 IsGroupPolicy 项）。
"""

import winreg

HKLM = winreg.HKEY_LOCAL_MACHINE

POLICY_PATH = r"SOFTWARE\Policies\Microsoft\Windows\GameDVR"
POLICY_VALUE = "AllowGameDVR"

ST_ALLOWED = "allowed"
ST_RESTRICTED = "restricted"
ST_UNKNOWN = "unknown"

STATE_LABELS = {
    ST_ALLOWED: "不受组策略限制",
    ST_RESTRICTED: "已被组策略限制",
    ST_UNKNOWN: "未能确定组策略状态",
}

# ★ 界面提示文案（单一事实来源，便于测试断言与界面复用）。
#   仅在 restricted 状态下返回非空，allowed / unknown 返回空字符串。
RESTRICTION_MESSAGE = (
    "已被组策略限制：系统策略已禁用 Xbox 游戏录制（AllowGameDVR=0）。\n"
    "本页的「后台录制与捕获」开关不会真正生效——即使显示已关闭，也只是改了\n"
    "当前用户的 HKCU，最终被组策略覆盖。\n"
    "如需启用，请到：组策略编辑器（gpedit.msc）→ 计算机配置 → 管理模板 →\n"
    "Windows 组件 → Windows 游戏录制和广播，关闭「关闭 Xbox Game Bar 录制」，\n"
    "或联系你的管理员解除该策略。"
)


def read_gamedvr_policy(reg=None):
    """
    只读检测 Game DVR 是否被组策略禁用。绝不写入 HKLM。

    参数：
      reg  注入的注册表对象（用于测试）。默认使用系统 winreg。
           需要支持 HKEY_LOCAL_MACHINE / KEY_READ / OpenKey()(上下文管理器) /
           QueryValueEx()；键或值不存在时抛 FileNotFoundError。

    返回 dict：
      state   allowed / restricted / unknown
      label   面向用户的中文状态
      message 受限时的完整提示；allowed / unknown 时为空字符串
    """
    if reg is None:
        reg = winreg
    try:
        with reg.OpenKey(reg.HKEY_LOCAL_MACHINE, POLICY_PATH, 0, reg.KEY_READ) as key:
            try:
                value, _ = reg.QueryValueEx(key, POLICY_VALUE)
            except FileNotFoundError:
                # 策略值未配置 → 不受限制
                return _result(ST_ALLOWED)
    except FileNotFoundError:
        # 策略键不存在 → 未配置 → 不受限制
        return _result(ST_ALLOWED)
    except (PermissionError, OSError):
        # 读不到（权限/锁定）→ 不确定，保守不误判为限制
        return _result(ST_UNKNOWN)
    except Exception:
        return _result(ST_UNKNOWN)

    if isinstance(value, int):
        if value == 0:
            return _result(ST_RESTRICTED)
        return _result(ST_ALLOWED)
    # 非预期类型（如字符串）→ 不确定，不误判
    return _result(ST_UNKNOWN)


def is_restricted(result):
    """给定 read_gamedvr_policy 的返回，是否确实被组策略限制。"""
    return bool(result) and result.get("state") == ST_RESTRICTED


def restriction_message():
    """返回受限提示文案常量（供界面直接复用）。"""
    return RESTRICTION_MESSAGE


def _result(state):
    return {
        "state": state,
        "label": STATE_LABELS.get(state, state),
        "message": RESTRICTION_MESSAGE if state == ST_RESTRICTED else "",
    }


# ★ 安全护栏：本模块不得出现任何写入能力。
#   若将来有人加了 enable/disable/set_*/write/apply，下面函数与对应测试会立刻报警。
def has_write_capability():
    """自检：模块是否意外暴露了写入接口。正常应恒为 False。"""
    banned = ("enable", "disable", "set_state", "write", "apply",
              "turn_on", "turn_off", "create", "delete")
    return any(hasattr(__import__("sys").modules[__name__], n) for n in banned)
