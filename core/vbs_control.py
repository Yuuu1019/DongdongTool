"""
内核隔离 / 内存完整性 —— 应用内启用/禁用「控制层」

★ 安全红线（不可违反）：
  1. core/vbs_status.py 保持只读、无写入接口；本模块是唯一的「控制」入口。
  2. 真实写入路径（写 HKLM 注册表）必须经过：
       - 用户明确确认（confirmed=True；禁用须用户在 UI 二次确认「将降低防护」）
       - 权限可用：进程已是管理员，或能按需 UAC 提权（runas 单次子进程）
     两条任一不满足，绝不真实修改任何系统设置。主程序默认不提权
     （见 main.py），因此生产路径靠 win_elevate 按需提权，不要求用户
     手动「以管理员身份运行」。
  3. 绝不默认关闭：disable 不是默认动作，必须用户主动点击「禁用」并通过确认。
  4. 所有自动化测试一律把系统后端替换为 InMemoryBackend，绝不触碰真实
     注册表 / 内核隔离。

状态机（apply 结果 state 字段）：
  enabled                成功启用（即时生效）
  disabled               成功禁用
  pending_reboot         已写入，但需重启才生效（内核隔离/内存完整性固有特性）
  insufficient_permission 管理员权限不足，已拒绝
  policy_locked          组策略锁定，UI 不可改
  unknown                无法确定 / 已拒绝 / 写入失败
"""

import os
import sys

from core import vbs_status
from core import win_elevate
from core import win_settings


# 读写同址：写入位置与 vbs_status 读取位置完全一致，避免读到一个地址、写到另一个。
HKLM = win_settings.winreg.HKEY_LOCAL_MACHINE
VBS_SCENARIOS_PATH = vbs_status.VBS_SCENARIOS_PATH
HVCI_KEY = vbs_status.HVCI_KEY
HVCI_VALUE = vbs_status.HVCI_VALUE


# ── 状态机取值 ──
ST_ENABLED = "enabled"
ST_DISABLED = "disabled"
ST_PENDING_REBOOT = "pending_reboot"
ST_INSUFFICIENT = "insufficient_permission"
ST_POLICY_LOCKED = "policy_locked"
ST_UNKNOWN = "unknown"

STATE_LABELS = {
    ST_ENABLED: "已开启",
    ST_DISABLED: "已关闭",
    ST_PENDING_REBOOT: "待生效（需重启）",
    ST_INSUFFICIENT: "权限不足",
    ST_POLICY_LOCKED: "策略锁定",
    ST_UNKNOWN: "无法确定",
}


def write_blocked_reason():
    """测试进程/演练模式下返回拦截原因；None 表示允许真实写入。

    ★ 与 core/sys_settings 同一道硬闸：跑测试时任何调用方都不许碰开发机
      的内核隔离设置，也不能弹出 UAC 窗口把测试卡住。
    """
    argv0 = (sys.argv[0] or "").replace("\\", "/").lower()
    if "unittest" in argv0 or "pytest" in argv0 or "py.test" in argv0:
        return "测试进程"
    main_mod = sys.modules.get("__main__")
    main_file = (getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if "/tests/" in main_file or main_file.startswith("tests/"):
        return "测试进程"
    if os.environ.get("DONGYU_TEST_MODE") == "1":
        return "测试进程"
    if os.environ.get("DONGYU_DRY_RUN") == "1":
        return "演练模式"
    return None


# ══════ 后端抽象（依赖注入） ══════
class VBSBackend:
    """系统后端接口。测试用 InMemoryBackend 替换真实后端，避免触碰真实系统。"""

    def is_admin(self):
        raise NotImplementedError

    def can_elevate(self):
        """非管理员时能否按需 UAC 提权完成写入。

        默认 False：测试后端保持「非管理员 = 拒绝」的既有语义；只有生产
        后端 RealVBSBackend 声明自己能提权。
        """
        return False

    def policy_locked(self):
        raise NotImplementedError

    def read_state(self):
        raise NotImplementedError

    def set_hvci_enabled(self, value):
        """真实写 HKLM；返回 (ok, msg)。仅经权限+确认后由 apply 调用。"""
        raise NotImplementedError

    def reboot_required(self):
        raise NotImplementedError


class RealVBSBackend(VBSBackend):
    """生产后端：真实读写 HKLM 注册表。

    ★ 本类的任何写入方法都只在 apply_memory_integrity 通过权限与确认检查、
      且由用户主动点击后才可能被调用；自动化测试一律替换为 InMemoryBackend，
      绝不会走真实写入。
    """

    def __init__(self):
        # 记录「提权本身失败」（用户取消 UAC 等），供 apply 映射成权限不足状态
        self.elevation_failed = False

    def is_admin(self):
        return win_settings.is_admin()

    def can_elevate(self):
        # 主程序普通权限运行时，按一次按钮临时拉起管理员子进程完成写入
        return True

    def policy_locked(self):
        """组策略是否接管了 DeviceGuard 设置（锁定 UI 修改）。

        只读检测策略键；读取失败一律视为未锁定，避免误拦真实用户操作。
        """
        import winreg
        policy_path = r"SOFTWARE\Policies\Microsoft\Windows\DeviceGuard"
        lock_names = {
            "RequirePlatformSecurityFeatures",
            "EnableVirtualizationBasedSecurity",
            "HypervisorEnforcedCodeIntegrity",
            "LsaCfgFlags",
        }
        try:
            with winreg.OpenKey(HKLM, policy_path, 0, winreg.KEY_READ) as key:
                _, values, _ = winreg.QueryInfoKey(key)
                for i in range(values):
                    name, _, _ = winreg.EnumValue(key, i)
                    if name in lock_names:
                        return True
                return False
        except FileNotFoundError:
            return False
        except Exception:
            return False

    def read_state(self):
        return vbs_status.memory_integrity_state()

    def set_hvci_enabled(self, value):
        """写 HKLM 开关。管理员态直接写；普通权限态按需 UAC 提权写。

        绝不靠「提权进程退出码」谎报成功：写完立刻读回注册表核对。
        """
        import winreg

        blocked = write_blocked_reason()
        if blocked:
            return False, f"{blocked}：已跳过真实内存完整性写入"
        self.elevation_failed = False

        # 已是管理员：直接写，不弹 UAC，最快路径
        try:
            with winreg.CreateKeyEx(
                HKLM, rf"{VBS_SCENARIOS_PATH}\{HVCI_KEY}", 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(
                    key, HVCI_VALUE, 0, winreg.REG_DWORD, 1 if value else 0
                )
            ok, msg = self._verify_written(value)
            return (True, "已写入注册表并读回确认") if ok else (False, msg)
        except OSError:
            # 访问被拒 / 键不可写：普通权限主程序的正常情形，交给提权子进程
            pass

        rc, err = win_elevate.run_elevated_powershell(
            win_elevate.hvci_registry_script(value), timeout=30
        )
        if err is not None:
            self.elevation_failed = True
            return False, f"{err}；未能修改内存完整性"
        if rc != 0:
            return False, "提权进程执行失败（写入被系统拒绝），未修改内存完整性"
        ok, msg = self._verify_written(value)
        if not ok:
            return False, msg
        return True, "已通过管理员权限写入注册表并读回确认"

    def _verify_written(self, value):
        """读回刚写下的值，避免把「没写进去」当成成功。"""
        import winreg
        expect = 1 if value else 0
        try:
            with winreg.OpenKey(
                HKLM, rf"{VBS_SCENARIOS_PATH}\{HVCI_KEY}", 0, winreg.KEY_READ
            ) as key:
                got, _ = winreg.QueryValueEx(key, HVCI_VALUE)
            if int(got) == expect:
                return True, ""
            return False, f"写入后读回的值不符（期望 {expect}，实际 {got!r}）"
        except Exception as e:  # noqa: BLE001
            return False, f"写入后读回失败：{e}"

    def reboot_required(self):
        # 内核隔离 / 内存完整性变更需要重启才能生效
        return True


class InMemoryBackend(VBSBackend):
    """测试 / 演示用：完全内存态，不触碰真实系统。

    可配置：current（初始状态）、admin、policy_locked、write_ok、reboot。
    记录 last_write 供测试断言真实写入目标值。
    """

    def __init__(self, current=vbs_status.ST_OFF, admin=True,
                 policy_locked=False, write_ok=True, reboot=True):
        self.current = current
        self.admin = admin
        self._policy_locked = policy_locked
        self.write_ok = write_ok
        self.reboot = reboot
        self.last_write = None

    def is_admin(self):
        return self.admin

    def policy_locked(self):
        return self._policy_locked

    def read_state(self):
        return vbs_status._result(
            self.current,
            "" if self.current != vbs_status.ST_OFF else "当前处于关闭状态。",
            vbs_status.RISK_TEXT, vbs_status.ADVICE_TEXT,
        )

    def set_hvci_enabled(self, value):
        if not self.write_ok:
            return False, "模拟写入失败（权限或路径不可写）"
        self.last_write = value
        self.current = vbs_status.ST_ON if value else vbs_status.ST_OFF
        return True, "已写入（模拟）"

    def reboot_required(self):
        return self.reboot


# ══════ 对外接口 ══════
def action_label(target):
    """面向 UI 的中文动作词：启用 / 禁用。"""
    return "启用" if target else "禁用"


def warning_for(target):
    """确认前的警告文案。禁用须明确提示「将降低系统安全防护」。"""
    if target:
        return ("启用内存完整性将加强系统防护（基于虚拟化的代码完整性）。"
                "执行时会自动申请管理员权限（UAC 弹窗），并在重启后生效。")
    return ("⚠ 禁用内存完整性将降低系统安全防护，使内存中的恶意代码更易执行；"
            "执行时会自动申请管理员权限（UAC 弹窗），需重启电脑才生效，"
            "且可能违反组织安全策略。")


def _mk(ok, state, detail, needs_reboot, changed):
    return {
        "ok": ok,
        "state": state,
        "label": STATE_LABELS.get(state, state),
        "detail": detail,
        "needs_reboot": needs_reboot,
        "changed": changed,
    }


def apply_memory_integrity(target, confirmed, backend=None):
    """启用（target=True）或禁用（target=False）内存完整性。

    参数：
      target    bool        True=启用，False=禁用
      confirmed bool        是否获得用户明确确认（禁用需 UI 二次确认）
      backend   VBSBackend  注入的系统后端；默认 RealVBSBackend()

    返回 dict：
      ok            bool   是否成功执行了写入动作
      state         str    状态机取值（见模块 docstring）
      label         str    面向用户的中文标签
      detail        str    补充说明
      needs_reboot  bool   是否需要重启才生效
      changed       bool   是否实际改变了设置

    安全护栏（违反任一条 → 拒绝，绝不改动系统安全设置）：
      - 系统不支持 → unsupported
      - 已是目标状态 → 直接返回，不改
      - 未明确确认 → 拒绝
      - 既非管理员、又不能按需提权 → 拒绝
      - 组策略锁定 → 拒绝
    只有全部通过，才调用 backend.set_hvci_enabled 真实写入。
    """
    backend = backend or RealVBSBackend()

    # 0. 系统支持性（先判，避免无意义后续流程）
    if not vbs_status.is_supported():
        return _mk(False, ST_UNKNOWN,
                   "当前系统不支持内存完整性（需 Windows 10 1703 及以上），无法操作。",
                   False, False)

    # 1. 当前状态
    state_info = backend.read_state()
    current = state_info.get("state")

    # 2. 是否已是目标状态（无需改动）
    if target and current == vbs_status.ST_ON:
        return _mk(True, ST_ENABLED,
                   "内存完整性已处于开启状态，无需改动。", False, False)
    if (not target) and current == vbs_status.ST_OFF:
        return _mk(True, ST_DISABLED,
                   "内存完整性已处于关闭状态，无需改动。", False, False)

    # 3. 必须明确确认（安全默认：未确认绝不改系统安全设置）
    if not confirmed:
        return _mk(False, ST_UNKNOWN,
                   "未获得明确确认，已拒绝修改（安全默认：不改动系统安全设置）。",
                   False, False)

    # 4. 权限可用性：主程序默认不提权，能按需 UAC 提权即可，不再要求用户
    #    手动「以管理员身份运行」。测试后端 can_elevate() 恒 False，保留
    #    「非管理员 → 权限不足」的既有护栏语义。
    if not backend.is_admin() and not backend.can_elevate():
        return _mk(False, ST_INSUFFICIENT,
                   "当前进程没有管理员权限，且无法按需提权；请以管理员身份运行本软件。",
                   False, False)

    # 5. 组策略锁定
    if backend.policy_locked():
        return _mk(False, ST_POLICY_LOCKED,
                   "该设置已被组策略锁定，无法通过本软件修改；"
                   "请改由管理员 / 域策略处理。",
                   False, False)

    # 6. 执行写入（真实后端会写 HKLM；测试后端为内存模拟）
    ok, msg = backend.set_hvci_enabled(target)
    if not ok:
        # 用户取消 UAC / 提权起不来 → 权限不足；其它写入失败 → 无法确定
        state = (ST_INSUFFICIENT if getattr(backend, "elevation_failed", False)
                 else ST_UNKNOWN)
        return _mk(False, state, msg, False, False)

    # 7. 写入后重测真实状态（底层走 vbs_status，绝不把写失败当成功）
    backend.read_state()

    # 8. 是否需要重启才生效（内核隔离/内存完整性的固有特性）
    if backend.reboot_required():
        if target:
            return _mk(True, ST_PENDING_REBOOT,
                       "已写入开启指令，需重启电脑后内存完整性才会真正生效。",
                       True, True)
        return _mk(True, ST_PENDING_REBOOT,
                   "已写入关闭指令，需重启电脑后内存完整性才会真正关闭"
                   "（系统防护将减弱）。",
                   True, True)

    # 9. 不需要重启的兜底情形（理论上内核隔离变更都需重启）
    final_state = ST_ENABLED if target else ST_DISABLED
    return _mk(True, final_state, msg, False, True)
