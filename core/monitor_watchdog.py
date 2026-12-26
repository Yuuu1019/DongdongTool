"""显示器禁用看门狗。

**为什么需要这个东西**
`禁用监视器` 是整套功能里唯一可能让人「看不见任何东西、连重启都救不回来」的操作：
它禁用的是监视器的 PnP 设备，重启后设备仍处于禁用状态，屏幕可能直接黑掉。

所以规则改成：
1. 禁用**之前**先把要禁用的设备清单落盘（`monitor_pending.json`）；
2. 禁用成功后立刻起一个**独立进程**当看门狗，默认 90 秒后无条件把显示器启用回来；
3. 主程序正常「启用显示器」时删掉清单，看门狗醒来发现清单没了就什么都不做；
4. 程序启动时如果发现清单还在，说明上次是崩溃/强杀，先自动启用再继续。

三层兜底，任意一层生效都不会把用户锁在黑屏里。

看门狗子进程通过 `咚咚游戏助手.exe --monitor-watchdog` 启动，
在 `main.py` 里最前面拦截，不加载 Qt。
"""

import json
import os
import subprocess
import sys
import time

from core.config import Config
from core.logger import Logger

PENDING_NAME = "monitor_pending.json"
DEFAULT_DELAY = 90

#: 启用「真正被禁用」的监视器（Problem=22 = CM_PROB_DISABLED）。
#:
#: ★ 第 89 轮：旧命令把 `Status=Error/Unknown/Degraded` 全塞给 Enable-PnpDevice，
#:   在装了虚拟显示器驱动的机器上必然报「常规故障」——那些设备不是「被禁用」，
#:   而是驱动异常/幽灵设备，压根不能启用。用户看到的就是「监视器启用失败」。
#:   现在只处理 Problem=22，并且逐个 try/catch，一台失败不影响其它台。
ENABLE_SCRIPT = (
    "$devs = Get-PnpDevice -Class Monitor | "
    "Where-Object { $_.Status -eq 'Error' -and $_.Problem -eq 22 }; "
    "foreach ($d in $devs) { "
    "try { Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false "
    "-ErrorAction Stop } catch { } }; exit 0"
)
#: 列出被禁用的监视器 InstanceId（只读，普通权限即可）
_PS_LIST_DISABLED = (
    "Get-PnpDevice -Class Monitor | "
    "Where-Object { $_.Status -eq 'Error' -and $_.Problem -eq 22 } | "
    "Select-Object -ExpandProperty InstanceId"
)
#: 列出状态正常的监视器（状态正常 = OK）
_PS_LIST_OK = (
    "Get-PnpDevice -Class Monitor -Status OK | "
    "Select-Object -ExpandProperty InstanceId"
)
#: 关闭所有状态正常的监视器（逐个 try/catch，虚拟设备失败不拖累真显示器）
DISABLE_SCRIPT = (
    "Get-PnpDevice -Class Monitor -Status OK | "
    "ForEach-Object { try { Disable-PnpDevice -InstanceId $_.InstanceId "
    "-Confirm:$false -ErrorAction Stop } catch { } }; exit 0"
)


def _path():
    d = Config.config_dir()
    if not d:
        return ""
    return os.path.join(str(d), PENDING_NAME)


def load_pending():
    p = _path()
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:                                  # noqa: BLE001
        return None


def mark_pending(instance_ids):
    """禁用前落盘：记下这次要关掉哪些设备。失败返回 False（调用方应放弃禁用）。"""
    p = _path()
    if not p:
        return False
    try:
        payload = {
            "token": f"{os.getpid()}-{int(time.time())}",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "instance_ids": list(instance_ids or []),
        }
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except Exception as e:                             # noqa: BLE001
        Logger.error(f"监视器禁用清单写入失败：{e}")
        return False


def clear_pending():
    p = _path()
    if not p:
        return
    try:
        if os.path.exists(p):
            os.remove(p)
    except Exception as e:                             # noqa: BLE001
        Logger.warn(f"监视器禁用清单删除失败：{e}")


def list_active_monitors():
    """当前状态正常的监视器 InstanceId 列表；失败返回空列表。"""
    code, out, _err = _run_ps(_PS_LIST_OK, timeout=15)
    if code != 0 or not out:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def disabled_monitor_ids():
    """当前处于「已禁用」状态的监视器 InstanceId；读不到返回 []。"""
    code, out, _err = _run_ps(_PS_LIST_DISABLED, timeout=15)
    if code != 0 or not out:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def enable_all_monitors():
    """启用所有被禁用的监视器。返回 (ok, 说明)。

    判定看**最终状态**，不看 PowerShell 的 stderr：Enable-PnpDevice 对
    单台设备报错时会把错误写进 stderr，但其它设备可能已经启用成功；
    旧实现一律当失败（还提示「启用失败」），用户会以为整条动作废了。
    """
    before = disabled_monitor_ids()
    if not before:
        return True, "没有需要启用的显示器"
    code, out, err = _run_ps(ENABLE_SCRIPT, timeout=30)
    after = disabled_monitor_ids()
    if not after:
        Logger.info(f"显示器已启用：{len(before)} 台")
        return True, f"已启用 {len(before)} 个显示器"
    detail = (err or out or "").strip()[:200]
    Logger.warn(
        f"仍有 {len(after)} 个显示器未启用（rc={code}）：{'、'.join(after)}"
        + (f" | {detail}" if detail else "")
    )
    return False, (
        f"还有 {len(after)} 个显示器未能启用。可能是虚拟显示器或驱动异常"
        "（这类设备本来就无法启用），可以到设备管理器里手动处理。"
    )


def _run_ps(command, timeout=20):
    """跑一段 PowerShell，返回 (rc, stdout, stderr)。"""
    try:
        from core import proc_text
        return proc_text.run_text(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", command],
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:                             # noqa: BLE001
        return -1, "", str(e)


def _watchdog_cmd():
    """拼出看门狗子进程的启动命令（打包后是 exe 自身，源码运行是 python main.py）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--monitor-watchdog"]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, os.path.join(root, "main.py"), "--monitor-watchdog"]


def start_watchdog(delay=DEFAULT_DELAY):
    """起一个独立看门狗进程；失败只记日志（不阻断禁用动作）。

    用 DETACHED_PROCESS 让它脱离本进程，主程序崩了它照样活着。
    """
    try:
        flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            _watchdog_cmd(),
            creationflags=flags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        Logger.info(f"显示器看门狗已启动（{delay} 秒后自动恢复）")
        return True
    except Exception as e:                             # noqa: BLE001
        Logger.error(f"显示器看门狗启动失败：{e}（屏幕可能保持黑屏，请手动重启电脑）")
        return False


def run_watchdog_cli(argv):
    """看门狗子进程入口。返回进程退出码。"""
    delay = DEFAULT_DELAY
    for i, arg in enumerate(argv):
        if arg == "--monitor-watchdog" and i + 1 < len(argv):
            try:
                delay = int(argv[i + 1])
            except ValueError:
                pass
    # 子进程没有走 main()，日志模块要自己初始化
    try:
        Logger.init()
    except Exception:                                  # noqa: BLE001
        pass

    data = load_pending()
    if not data:
        return 0
    token = data.get("token")
    Logger.warn(f"显示器看门狗待命：{delay} 秒后若仍未恢复就自动启用")

    time.sleep(max(5, delay))

    current = load_pending()
    if not current or current.get("token") != token:
        # 主程序已经正常恢复并清掉了清单
        Logger.info("显示器已由主程序恢复，看门狗退出")
        return 0

    ok, msg = enable_all_monitors()
    if ok:
        clear_pending()
        Logger.warn("显示器看门狗已自动启用显示器（主程序未在时限内恢复）")
        return 0
    Logger.error(f"显示器看门狗恢复失败：{msg}")
    return 1


def recover_on_startup():
    """程序启动时调用：上次禁用后没恢复（崩溃/强杀），这里补一刀。

    返回 (did_recover, message)。
    """
    data = load_pending()
    if not data:
        return False, ""
    Logger.warn("检测到上次禁用显示器后没有恢复，正在自动启用…")
    ok, msg = enable_all_monitors()
    if ok:
        clear_pending()
        return True, "上次禁用显示器后程序没有正常退出，已自动把显示器恢复回来。"
    Logger.error(f"启动时恢复显示器失败：{msg}")
    return False, ""
