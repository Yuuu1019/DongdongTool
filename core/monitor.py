"""
监视器（显示器）一键全开 / 一键全关

- 通过 PowerShell 的 PnpDevice cmdlet 启用 / 禁用全部监视器设备
- 演练模式（DONGYU_DRY_RUN=1）下只模拟、不触碰系统：开发 / 测试期避免改到真实电脑
- 需管理员权限：非管理员直接返回失败提示，绝不静默降级或伪造成功
- 与 core.executor._do_monitor 的动作语义保持一致，作为 UI 与（未来的）自动化共用的单一入口

★ 命令设计要点（第 39 轮后修正）
- 启用：只针对「状态不是 OK」的监视器（`Status -ne 'OK'`）。
  已正常启用的显示器其状态是 OK，不会被匹配，也就不会去对它执行
  Enable-PnpDevice（否则 PowerShell 报「已启用」类错误，被误判为失败）。
  被禁用 / 异常的显示器状态是 Error/Unknown/Degraded，会被匹配并启用。
- 禁用：只针对「状态是 OK」的监视器。
- 两个分支都加 `-ErrorAction SilentlyContinue` 并把管道末尾 `exit 0`，
  保证「无需操作」（已全开 / 已全关）时返回码为 0、不残留 stderr，
  从而被判定为成功，而不是误报失败。
"""

import os
import subprocess
import ctypes

from ctypes.wintypes import BOOL, DWORD, HINSTANCE, HWND, LPWSTR, ULONG, HANDLE

from core.logger import Logger
from core import proc_text

DEVICE_CLASS = "Monitor"

# ── 按需提权（runas）执行 PowerShell：让监视器操作在普通权限主程序下也能用 ──
# 整程序若以管理员（高 IL）运行，会被 UIPI 拦截资源管理器投递的 OLE 文件拖放，
# 导致「拖 .icc 进窗口」完全没反应。所以主程序普通启动，仅监视器这种需要
# 管理员的操作在按下时临时 runas 提权一个 PowerShell 子进程执行。
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("fMask", ULONG),
        ("hwnd", HWND),
        ("lpVerb", LPWSTR),
        ("lpFile", LPWSTR),
        ("lpParameters", LPWSTR),
        ("lpDirectory", LPWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", LPWSTR),
        ("hKeyClass", ctypes.c_void_p),
        ("dwHotKey", DWORD),
        ("hIconOrMonitor", HANDLE),
        ("hProcess", HANDLE),
    ]


def _run_elevated_powershell(cmd, timeout=25):
    """以管理员（UAC 提权）同步执行 PowerShell 命令，等待结束返回 (rc, error)。

    返回 (exit_code, None) 表示执行完毕；返回 (None, msg) 表示提权本身失败
    （用户取消 UAC / ShellExecuteEx 出错 / 超时）。子进程是管理员，不会因
    权限不足失败，故用返回码即可判断成败。
    """
    try:
        sei = SHELLEXECUTEINFO()
        sei.cbSize = ctypes.sizeof(sei)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = "powershell"
        sei.lpParameters = (
            '-NoProfile -ExecutionPolicy Bypass -Command "%s"' % cmd
        )
        sei.nShow = SW_HIDE
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            err = ctypes.windll.kernel32.GetLastError()
            if err == 1223:  # ERROR_CANCELLED：用户在 UAC 弹窗取消
                return None, "已取消提权（UAC）"
            return None, "提权启动失败（错误码 %d）" % err
        hproc = sei.hProcess
        if not hproc:
            return None, "提权启动未返回进程句柄"
        rc = ctypes.windll.kernel32.WaitForSingleObject(hproc, timeout * 1000)
        if rc != 0:  # WAIT_OBJECT_0 == 0；非 0 即超时（或异常唤醒）
            ctypes.windll.kernel32.TerminateProcess(hproc, 1)
            ctypes.windll.kernel32.CloseHandle(hproc)
            return None, "提权操作超时"
        exit_code = DWORD(0)
        ctypes.windll.kernel32.GetExitCodeProcess(hproc, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(hproc)
        return int(exit_code.value), None
    except Exception as e:  # noqa: BLE001
        Logger.error(f"提权执行 PowerShell 异常：{e}")
        return None, "提权执行出错：%s" % e


def _is_dry_run():
    """演练模式：DONGYU_DRY_RUN=1 时不执行任何真实显示设置。"""
    return os.environ.get("DONGYU_DRY_RUN") == "1"


def _is_admin():
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:  # noqa: BLE001 - 取不到权限就当非管理员，拒绝执行
        return False


def _looks_denied(stderr):
    """stderr 是否表达「拒绝访问 / 权限不足」。

    即使 returncode==0（被 -ErrorAction SilentlyContinue 压成 0），
    这类 stderr 也代表操作实际没生效，绝不能谎报成功。
    """
    s = (stderr or "").lower()
    keywords = ("拒绝访问", "access is denied", "权限", "特权",
                "administrator", "elevat", "require")
    return any(k in s for k in keywords)


def _enable_cmd():
    return (
        "Get-PnpDevice -Class %s -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Status -ne 'OK' } | "
        "ForEach-Object { Enable-PnpDevice -InstanceId $_.InstanceId "
        "-Confirm:$false -ErrorAction SilentlyContinue }; exit 0"
        % DEVICE_CLASS
    )


def _disable_cmd():
    return (
        "Get-PnpDevice -Class %s -Status OK -ErrorAction SilentlyContinue | "
        "ForEach-Object { Disable-PnpDevice -InstanceId $_.InstanceId "
        "-Confirm:$false -ErrorAction SilentlyContinue }; exit 0"
        % DEVICE_CLASS
    )


def toggle_all_monitors(enable: bool):
    """一键启用 / 禁用全部监视器设备。

    enable=True  → 「一键全开」（启用所有状态非 OK 的监视器）
    enable=False → 「一键全关」（禁用所有状态为 OK 的监视器）

    返回 (ok: bool, msg: str)。演练模式或失败都不会抛异常。
    """
    if _is_dry_run():
        # 演练模式：开发/测试期只模拟，不碰真实硬件（避免改到用户电脑）
        Logger.info(
            "演练模式（DONGYU_DRY_RUN=1）：跳过真实的监视器%s（未修改系统）"
            % ("启用" if enable else "禁用")
        )
        return True, ("演练模式：已模拟%s全部监视器（未修改系统）"
                      % ("启用" if enable else "禁用"))

    cmd = _enable_cmd() if enable else _disable_cmd()

    if not _is_admin():
        # 普通权限运行：监视器操作需管理员，按下时按需 runas 提权单次执行，
        # 而不是把整个程序提权（否则高 IL 会被 UIPI 拦截文件拖放）。
        rc, err = _run_elevated_powershell(cmd, timeout=25)
        if err:
            return False, err
        if rc != 0:
            return False, ("切换监视器状态失败（提权子进程返回 %d）" % rc)
        return True, ("监视器已启用" if enable else "监视器已禁用")

    try:
        rc, _, stderr = proc_text.run_text(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", cmd],
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "切换监视器状态超时，请稍后重试。"
    except Exception as e:  # noqa: BLE001 - 异常归一为用户可读提示
        Logger.error(f"monitor 动作异常：{e}")
        return False, "切换监视器状态时出错。请查看日志了解详情，或重试。"

    stderr = (stderr or "").strip()

    # 返回码非 0（含 run_text 把超时/异常归一成的 -1）：真实失败
    if rc != 0:
        Logger.error(f"monitor PowerShell 失败（rc={rc}）：{stderr[:500]}")
        if "timed out" in stderr.lower():
            return False, "切换监视器状态超时，请稍后重试。"
        if _looks_denied(stderr):
            return False, ("这个操作需要管理员权限。请关闭本软件，右键选择"
                           "「以管理员身份运行」后重试。")
        return False, "切换监视器状态时出错。请查看日志了解详情，或重试。"

    # 返回码 0：命令层成功。仍防「拒绝访问」类 stderr，避免无管理员时谎报成功
    if _looks_denied(stderr):
        Logger.error(f"monitor PowerShell 返回 0 但 stderr 疑似拒绝访问："
                     f"{stderr[:500]}")
        return False, ("这个操作需要管理员权限。请关闭本软件，右键选择"
                       "「以管理员身份运行」后重试。")

    return True, "监视器已启用" if enable else "监视器已禁用"
