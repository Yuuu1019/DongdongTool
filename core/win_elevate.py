"""按需 UAC 提权执行一段 PowerShell 脚本（单次、同步、无窗口）。

为什么需要这个模块：
主程序默认不提权（main.py：以管理员高 IL 运行时 UIPI 会拦截资源管理器
投递的 OLE 文件拖放，拖 .icc 进窗口会完全没反应）。写 HKLM 这类动作
只在用户明确确认后，临时拉起一个管理员子进程执行一次，结束即退出。

脚本用 -EncodedCommand 传 UTF-16LE base64：单引号、$、花括号都不必再跟
ShellExecute / cmd 的引号规则打架。调用方负责保证脚本内容可信、且只在
用户确认后调用。
"""

import base64
import ctypes
from ctypes.wintypes import DWORD, HANDLE, HINSTANCE, HWND, LPWSTR, ULONG

SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0
WAIT_OBJECT_0 = 0
ERROR_CANCELLED = 1223


class SHELLEXECUTEINFO(ctypes.Structure):
    """ShellExecuteExW 的入参结构；字段顺序与 Win32 定义严格一致。

    64 位下句柄必须按指针宽度声明（HANDLE / c_void_p），用 c_int 会截断。
    """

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


def run_elevated_powershell(script, timeout=25):
    """以管理员权限同步执行 script，返回 (exit_code, None) 或 (None, 错误说明)。

    exit_code 为 0 表示脚本自己报告成功；非 0 由调用方按脚本语义解释。
    返回 (None, msg) 一律表示「提权本身没跑起来」：用户取消 UAC、启动失败、
    超时或异常，绝不把它当成功。
    """
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    params = ("-NoProfile -NonInteractive -ExecutionPolicy Bypass "
              "-EncodedCommand " + encoded)
    try:
        sei = SHELLEXECUTEINFO()
        sei.cbSize = ctypes.sizeof(sei)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = "powershell.exe"
        sei.lpParameters = params
        sei.nShow = SW_HIDE
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            err = ctypes.windll.kernel32.GetLastError()
            if err == ERROR_CANCELLED:
                return None, "已取消提权（UAC）"
            return None, f"提权启动失败（错误码 {err}）"
        hproc = sei.hProcess
        if not hproc:
            return None, "提权启动未返回进程句柄"
        rc = ctypes.windll.kernel32.WaitForSingleObject(hproc, timeout * 1000)
        if rc != WAIT_OBJECT_0:
            ctypes.windll.kernel32.TerminateProcess(hproc, 1)
            ctypes.windll.kernel32.CloseHandle(hproc)
            return None, "提权操作超时"
        code = DWORD(0)
        ctypes.windll.kernel32.GetExitCodeProcess(hproc, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(hproc)
        return int(code.value), None
    except Exception as e:  # noqa: BLE001 - 提权链路异常必须转成可读失败，不外抛
        return None, f"提权执行出错：{e}"


def hvci_registry_script(enabled):
    """生成写 HKLM HVCI 开关的 PowerShell 脚本（供提权子进程执行）。

    成功退出 0，任何失败退出 1；不吞异常。路径与 vbs_status 的读取位置
    严格一致，避免「写一处、读另一处」。
    """
    value = 1 if enabled else 0
    path = ("HKLM:\\SYSTEM\\CurrentControlSet\\Control\\DeviceGuard"
            "\\Scenarios\\HypervisorEnforcedCodeIntegrity")
    return (
        "$ErrorActionPreference='Stop';"
        "try {"
        f"$p='{path}';"
        "if (-not (Test-Path $p)) { New-Item -Path $p -Force | Out-Null };"
        f"New-ItemProperty -Path $p -Name 'Enabled' -Value {value} "
        "-PropertyType DWord -Force -ErrorAction Stop | Out-Null;"
        "exit 0"
        "} catch { Write-Error $_; exit 1 }"
    )
