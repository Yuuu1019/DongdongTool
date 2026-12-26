"""开机自启动。

★ 第 92 轮：改走「计划任务」，不再只写 HKCU\\...\\Run。
为什么必须换：Run 项是普通权限启动，Windows 不允许启动项静默提权 ——
需要管理员的自动化动作（关闭显示器、写系统电源计划）每次都要现弹 UAC。
计划任务用 /RL HIGHEST + /SC ONLOGON 创建后，登录时由任务计划程序直接以
管理员启动，不弹 UAC，这才是「开机就是管理员」。

创建最高权限任务需要管理员权限，所以：
  * 以管理员运行本程序时 → 建任务（首选），并清掉旧的 Run 项避免双开；
  * 普通权限下勾选 → 建任务失败，退回 Run 项，并如实告诉用户
    「这次是普通权限自启，要以管理员自启请先以管理员重启再勾选一次」。

关闭时任务与 Run 项都删（只删自己名字的那个）。
测试进程一律拒绝真实写入（`_writes_blocked`）。
"""

import os
import re
import subprocess
import sys
import tempfile

try:
    import winreg
except ImportError:                                  # 非 Windows：整个模块降级为不可用
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: 注册表值名。历史版本用过 `DongyuTool`，保持不变以兼容老用户的启动项。
VALUE_NAME = "DongyuTool"
#: 计划任务名（固定，便于查询/删除）
TASK_NAME = "DongyuTool_AutoStart"


def set_task_name(name: str) -> None:
    """plus 用独立任务名（DongyuTool_AutoStart_plus），与 lite 互斥。"""
    global TASK_NAME
    TASK_NAME = name


def _lite_name() -> str:
    return "DongyuTool_AutoStart"


def other_task_present() -> str:
    """另一个版本的自启任务是否存在；存在返回任务名，否则空串。"""
    name = _lite_name() if TASK_NAME != _lite_name() else "DongyuTool_AutoStart_plus"
    try:
        rc, _out, _err = _run_schtasks(["/Query", "/TN", name])
        return name if rc == 0 else ""
    except Exception:                          # noqa: BLE001
        return ""


def delete_task_named(name: str):
    """删除指定名字的计划任务（用于 plus 替换 lite 自启）。返回 (ok, msg)。"""
    if _writes_blocked():
        return False, "测试进程：已跳过自启动写入"
    rc, _out, err = _run_schtasks(["/Delete", "/TN", name, "/F"])
    if rc != 0:
        return False, err or f"删除 {name} 失败"
    return True, f"已删除 {name}"


def looks_blocked(msg: str) -> bool:
    """schtasks 被安全策略/权限挡住的特征串。"""
    text = (msg or "").lower()
    return any(k in text for k in ("access is denied", "拒绝访问", "blocked",
                                   "安全策略", "无法启动", "cannot start"))
#: 自启动专用参数：带这个参数启动时只进托盘，不弹主界面
AUTOSTART_FLAG = "--autostart"


def _decode(data):
    if not data:
        return ""
    if isinstance(data, bytes):
        # schtasks /XML 的输出是 UTF-16（带 BOM），先按 BOM 判，别用 mbcs 硬解
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                return data.decode("utf-16").strip()
            except Exception:                        # noqa: BLE001
                pass
        for enc in ("mbcs", "gbk", "utf-8"):
            try:
                return data.decode(enc).strip()
            except Exception:                        # noqa: BLE001
                continue
        return data.decode("utf-8", "replace").strip()
    return str(data).strip()


def _run_schtasks(args, timeout=15):
    """调 schtasks；返回 (rc, out, err)。打包后无控制台，必须隐藏窗口。"""
    try:
        p = subprocess.run(
            ["schtasks"] + list(args),
            capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return p.returncode, _decode(p.stdout), _decode(p.stderr)
    except Exception as e:                           # noqa: BLE001
        return -1, "", str(e)


def task_enabled():
    """计划任务是否已存在。"""
    if _writes_blocked() or not available():
        return False
    rc, _out, _err = _run_schtasks(["/Query", "/TN", TASK_NAME])
    return rc == 0


def _exec_parts():
    """拆成任务 XML 需要的 (Command, Arguments)。"""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable), AUTOSTART_FLAG
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(exe_dir, "pythonw.exe")
    runner = pyw if os.path.exists(pyw) else sys.executable
    return runner, f'"{os.path.join(_app_root(), "main.py")}" {AUTOSTART_FLAG}'


#: 任务 XML 模板。用 str.format 填 Command / Arguments / UserId。
#: ★ 第 142 轮改成 XML 建任务，而不是 `/SC ONLOGON` 命令行：
#:   1) 触发器延迟显式为 0，登录瞬间就跑；
#:   2) Priority=4（0 最高）比默认 7 更早拿到 CPU；
#:   3) 电池/空闲判断全关，笔记本插不插电都启动。
_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Dongyu Game Helper - silent autostart, tray only</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>"""


def _task_user():
    """任务 XML 里的 UserId：域\用户名；取不到就交给系统当前用户。"""
    domain = os.environ.get("USERDOMAIN", "").strip()
    name = os.environ.get("USERNAME", "").strip()
    if domain and name:
        return f"{domain}\\{name}"
    return name or "INTERACTIVE"


def _task_xml():
    command, arguments = _exec_parts()
    return _TASK_XML.format(command=command, arguments=arguments,
                            user=_task_user())


def task_command():
    """任务里实际登记的命令行（查 XML，避开本地化的字段名）。"""
    if _writes_blocked() or not available():
        return ""
    rc, out, _err = _run_schtasks(["/Query", "/TN", TASK_NAME, "/XML"])
    if rc != 0 or not out:
        return ""
    cmd = re.search(r"<Command>(.*?)</Command>", out, re.S)
    args = re.search(r"<Arguments>(.*?)</Arguments>", out, re.S)
    if not cmd:
        return ""
    tail = args.group(1).strip() if args else ""
    return f"{cmd.group(1).strip()} {tail}".strip()


def _create_task():
    """创建「登录时以最高权限运行」的计划任务；返回 (ok, msg)。"""
    cmd = build_command()
    fd, path = tempfile.mkstemp(suffix=".xml", prefix="dongyu_task_")
    os.close(fd)
    err = ""
    try:
        # schtasks 只认 UTF-16 的 XML，写成 utf-8 会报「文件格式无效」
        with open(path, "w", encoding="utf-16") as f:
            f.write(_task_xml())
        rc, _out, err = _run_schtasks([
            "/Create", "/TN", TASK_NAME, "/XML", path, "/F",
        ])
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    if rc != 0:
        # XML 被拒（老系统 / 组策略限制）→ 退回命令行建任务
        rc, _out, err = _run_schtasks([
            "/Create", "/TN", TASK_NAME, "/TR", cmd,
            "/SC", "ONLOGON", "/RL", "HIGHEST", "/F",
        ])
        if rc != 0:
            return False, err or f"schtasks 返回 {rc}"
    if not task_enabled():
        return False, "计划任务创建后查询不到，系统可能拒绝了该修改"
    return True, cmd


def _delete_task():
    if not task_enabled():
        return True, ""
    rc, _out, err = _run_schtasks(["/Delete", "/TN", TASK_NAME, "/F"])
    if rc != 0:
        return False, err or f"schtasks 返回 {rc}"
    return True, ""


def _writes_blocked():
    """测试进程不许写真实注册表。"""
    return ("tests" in sys.modules) or ("unittest" in sys.modules)


def available():
    return winreg is not None


def _app_root():
    """项目根（源码运行时）或 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.dirname(os.path.abspath(__file__))          # core/
    return os.path.dirname(here)                               # 项目根


def build_command():
    """自启动命令行。

    打包后：`"<exe 全路径>"`
    源码运行：`"<pythonw.exe>" "<main.py>"` —— 用 pythonw 才不会弹黑框。
    """
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" {AUTOSTART_FLAG}'
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(exe_dir, "pythonw.exe")
    runner = pyw if os.path.exists(pyw) else sys.executable
    return f'"{runner}" "{os.path.join(_app_root(), "main.py")}" {AUTOSTART_FLAG}'


def current_command():
    """注册表里现有的启动命令行；没有返回空串。"""
    if not available():
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            value, _type = winreg.QueryValueEx(k, VALUE_NAME)
            return str(value or "")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def is_enabled():
    """计划任务或旧 Run 项任一存在就算已开启。"""
    return task_enabled() or bool(current_command())


def _command_target_exists(cmd):
    """启动命令行指向的文件还在不在（用户挪过 exe 就不在了）。"""
    if not cmd:
        return False
    cmd = cmd.strip()
    if cmd.startswith('"'):
        parts = [p.strip('"') for p in cmd.split('"') if p.strip('"')]
        target = parts[0] if parts else ""
    else:
        # 无引号（任务 XML 里的 Command 就是裸路径）→ 取第一个空白前的 token
        target = cmd.split(" ", 1)[0]
    return bool(target) and os.path.exists(target)


def _enable_run_key():
    """旧方式：写 HKCU Run（普通权限启动）。返回 (ok, msg)。"""
    cmd = build_command()
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, cmd)
    except OSError as e:
        return False, f"写入自启动项失败：{e}"
    # 读回校验：注册表没接受就不能说成功
    if current_command() != cmd:
        return False, "自启动项写入后读回不一致，系统可能拒绝了这个修改"
    return True, cmd


def _remove_run_key():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def enable():
    """开启开机自启；优先建「最高权限计划任务」。

    返回 (ok, msg)。msg 面向用户，会说明这次是管理员自启还是普通自启。
    """
    if _writes_blocked():
        return False, "测试进程：已跳过自启动写入"
    if not available():
        return False, "当前系统不支持开机自启"

    ok, detail = _create_task()
    if ok:
        # 有任务就够了，删掉 Run 项避免开机启动两个实例
        _remove_run_key()
        return True, "已设为开机自启（管理员权限，登录即静默启动，只在托盘里）"

    # 建任务失败（最常见：当前不是管理员）→ 退回 Run 项，但说清差别
    ok_run, msg_run = _enable_run_key()
    if ok_run:
        return True, (
            "已设为开机自启（普通权限，登录即静默启动，只在托盘里）。"
            "要让开机启动直接是管理员，请点「以管理员重启」后再勾选一次。"
        )
    return False, f"创建计划任务失败：{detail}；写启动项也失败：{msg_run}"


def disable():
    """关闭开机自启：任务和 Run 项都清掉。返回 (ok, msg)。"""
    if _writes_blocked():
        return False, "测试进程：已跳过自启动写入"
    if not available():
        return False, "当前系统不支持开机自启"

    ok_task, msg_task = _delete_task()
    if not ok_task:
        return False, f"删除计划任务失败：{msg_task}（可到「任务计划程序」里手动删除 {TASK_NAME}）"
    _remove_run_key()
    if is_enabled():
        return False, "删除后读回仍存在，系统可能拒绝了这个修改"
    return True, "已关闭开机自启动"


def sync(enabled):
    """按目标状态开或关。返回 (ok, msg)。"""
    return enable() if enabled else disable()


def repair_if_needed():
    """启动时调用：已启用但指向的文件不在了（用户挪了 exe）→ 自动修正。

    静默执行，只写日志，不弹窗。返回 (changed, msg)。
    """
    if not is_enabled():
        return False, ""
    old = task_command() or current_command()
    if not old:
        return False, ""
    missing_flag = AUTOSTART_FLAG not in old
    if _command_target_exists(old) and not missing_flag:
        return False, ""
    if _writes_blocked():
        return False, ""
    ok, msg = enable()
    if not ok:
        return False, f"自启动项需要更新，但修正失败：{msg}"
    reason = ("原路径已失效" if not _command_target_exists(old)
              else "缺少静默启动参数（旧版本遗留）")
    return True, f"自启动项{reason}（{old}），已更新为：{msg}"
