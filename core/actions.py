"""
动作执行核心（无 GUI 依赖）

★ 为什么单独抽出来：
  主程序的 `ActionExecutor`（QThread）和导出的「独立监控运行器」必须执行
  **完全一致**的动作逻辑。如果把逻辑留在 QThread 里，导出的脚本要么必须
  拉起 PySide6，要么就得另写一套实现——后者迟早会和主程序行为不一致。
  所以这里只依赖标准库，由调用方提供上下文（日志、快照、退出回调、取消信号）。

  依赖约束：**本文件不得引入 PySide6**，因为它会被原样复制进导出的
  运行器包（见 core/runner_export.py）。

  覆盖范围：「独立运行器也能完整执行」的动作（启动程序 / 打开网页 /
  结束进程 / 等待 / 结束脚本 / ICC 色彩配置）。改分辨率、监视器、清理内存
  这三类动作依赖主程序的系统模块与快照恢复链路，仍留在 core/executor.py 里，
  并在此登记为「运行器不支持」，导出时会被拦截而不是被替换成空操作。

  ★ ICC 为什么能放行（第 31 轮评估结论）：
    第 28 轮起 icc 动作已改为「选择具体 .icc/.icm 文件」的路径参数，
    不再依赖 dispwin / Config。应用/恢复本身只是 user32/gdi32 的
    GetDC + SetICMProfileW/GetICMProfileW 调用（core.sys_settings 同款），
    纯标准库 ctypes 即可完成，因此本文件内置等价实现（_get_current_icc /
    _set_icc），并把「应用前的原值」记录到运行器包内的 icc_previous.json，
    配合「restore」参数在独立环境完成恢复闭环。绝不写 HKLM。
"""

import ctypes
import json
import os
import subprocess
import time
import webbrowser

from core import proc_text

# ── 动作能力矩阵 ──
# runner=True  导出后可由独立运行器完整执行
# runner=False 导出时必须拦截（并给出原因），绝不降级成空操作
ACTION_CAPABILITIES = {
    "run": {"runner": True, "reason": ""},
    "openurl": {"runner": True, "reason": ""},
    "kill": {"runner": True, "reason": ""},
    "sleep": {"runner": True, "reason": ""},
    "exit": {"runner": True, "reason": ""},
    # icc：第 31 轮评估后放行。应用/恢复由本文件自包含实现（纯 ctypes），
    # 原值记录在运行器包内 icc_previous.json，可用 param="restore" 恢复。
    "icc": {"runner": True, "reason": ""},
    "resolution": {
        "runner": False,
        "reason": "需要读取显示器模式并依赖主程序的快照/恢复模块",
    },
    "monitor": {
        "runner": False,
        "reason": "需要管理员权限操作 PnP 设备，且依赖主程序快照",
    },
    "cleanmem": {
        "runner": False,
        "reason": "依赖主程序的内存清理模块（含 GUI 线程）",
    },
    "clipboard": {
        "runner": False,
        "reason": "依赖主程序的剪贴板内容库（导出脚本里没有这份数据）",
    },
}

# 独立运行器原生支持的动作品种（顺序与 UI 展示一致）。
# ★ 注意：icc 虽然 runner=True，但**不在**这个元组里——主程序
#   ActionExecutor 对 icc 有自己的实现（core/executor._do_icc，带
#   SnapshotStore 档案级快照），_dispatch 据此把 icc 路由到 executor 侧；
#   独立运行器则始终走下面的 dispatch("icc", ...) → do_icc。
RUNNER_ACTIONS = ("run", "openurl", "kill", "sleep", "exit")


def dry_run_enabled():
    """演练模式：DONGYU_DRY_RUN=1 时，所有会真正写系统设置的动作一律不执行。

    ★ 为什么需要它（真实事故）：自动化测试跑的是真的执行线程，
      一旦 mock 的生命周期没盖住线程，分辨率/ICC/监视器开关就会打到
      **开发者真实的显示器**上。2026-10-17 就是这么把显示器改成
      1920x1080@60Hz 的。
    """
    return os.environ.get("DONGYU_DRY_RUN") == "1"


class ActionContext:
    """动作执行上下文的最小接口（默认实现：不写快照、不退出、不记日志）。"""

    dry_run = False

    def cancelled(self) -> bool:
        """调用方是否要求中止"""
        return False

    def log(self, level: str, msg: str):
        """level: info / warn / error"""

    def request_exit(self):
        """动作要求结束本进程"""


def runner_unsupported(actions) -> list:
    """返回独立运行器无法完整执行的动作（供导出向导拦截）"""
    blocked = []
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        action_type = action.get("type", "")
        cap = ACTION_CAPABILITIES.get(action_type)
        if cap is None:
            blocked.append({"type": action_type, "reason": "未识别的动作类型"})
        elif not cap["runner"]:
            blocked.append({"type": action_type, "reason": cap["reason"]})
    return blocked


def dispatch(ctx, action_type, param):
    """执行一个「独立运行器可支持」的动作，返回 (ok, 面向用户的说明)"""
    try:
        if action_type == "run":
            return do_run(ctx, param)
        if action_type == "openurl":
            return do_openurl(ctx, param)
        if action_type == "kill":
            return do_kill(ctx, param)
        if action_type == "sleep":
            return do_sleep(ctx, param)
        if action_type == "exit":
            return do_exit(ctx)
        if action_type == "icc":
            return do_icc(ctx, param)
        cap = ACTION_CAPABILITIES.get(action_type)
        if cap is not None and not cap["runner"]:
            # 明确告知「不支持」而不是假装成功，避免导出的脚本静默少做事
            return False, f"独立运行器不支持「{action_type}」动作：{cap['reason']}"
        return False, f"这个动作类型无法识别（{action_type}）。请检查该动作的设置是否正确。"
    except Exception as e:  # noqa: BLE001 - 单个动作失败不得中断整个序列
        ctx.log("error", f"dispatch {action_type} 处理异常：{e}")
        return False, "处理这个动作时程序出错，已跳过。请查看日志了解详情，或重试该档案。"


def do_run(ctx, path):
    if not path:
        return False, "未指定程序路径"
    if not os.path.exists(path):
        return False, (
            f"找不到这个程序：{os.path.basename(path)}。"
            "请检查档案里「启动程序」的路径是否填写正确。"
        )
    try:
        # ★ 不用 shell=True：路径含空格/中文/括号都能正确处理，
        #   配置里的字符串**永远不会被当成命令**执行（注入防线）
        subprocess.Popen([path])
        return True, f"已启动：{os.path.basename(path)}"
    except Exception as e:  # noqa: BLE001
        ctx.log("error", f"启动程序失败：{path}（{e}）")
        return False, (
            f"无法启动这个程序：{os.path.basename(path)}。"
            "请确认它没有被占用或损坏，详见日志。"
        )


def do_openurl(ctx, url):
    if not url:
        return False, "未指定网址"
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        webbrowser.open(url)
        return True, f"已打开：{url}"
    except Exception as e:  # noqa: BLE001
        ctx.log("error", f"打开网页失败：{url}（{e}）")
        return False, "无法打开这个网页，请检查网络或网址后重试。详见日志。"


def do_kill(ctx, proc_name):
    if not proc_name:
        return False, "未指定进程名"
    # ★ 第 69 轮：拒绝结束关键系统进程。这几种一旦被强杀就是蓝屏/强制重启，
    #   不可能是用户的真实意图（多半是填错 / 从别处抄来的配置）。
    protected = {
        "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
        "lsass.exe", "smss.exe", "system", "registry",
        "memory compression", "system idle process",
    }
    if str(proc_name).strip().lower() in protected:
        return False, (f"「{proc_name}」是系统关键进程，结束它会导致蓝屏或强制重启，"
                       "已拒绝执行。请检查动作配置是否填错。")
    try:
        rc, stdout, stderr = proc_text.run_text(
            ["taskkill", "/F", "/IM", proc_name],
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, f"结束「{proc_name}」超时。请稍后重试，或手动在任务管理器里结束它。"
    except Exception as e:  # noqa: BLE001
        ctx.log("error", f"结束进程异常：{proc_name}（{e}）")
        return False, "结束进程时出错，请重试。详见日志。"
    if rc == 0:
        return True, f"已结束：{proc_name}"
    if rc == -1:
        stderr = stderr or ""
        if "timed out" in stderr.lower():
            return False, f"结束「{proc_name}」超时。请稍后重试，或手动在任务管理器里结束它。"
        ctx.log("error", f"结束进程异常：{proc_name}（{stderr}）")
        return False, "结束进程时出错，请重试。详见日志。"
    detail = (stdout or stderr or "").strip()
    ctx.log("error", f"taskkill {proc_name} 未找到进程：{detail[:200]}")
    return False, (
        f"没有找到名为「{proc_name}」的进程。"
        "它可能已经关闭了，或者你没有足够权限看到它"
        "（可尝试「以管理员身份运行」本软件）。"
    )


def do_sleep(ctx, param):
    try:
        ms = int(param)
    except Exception:  # noqa: BLE001
        return False, "等待时间必须是一个数字（单位毫秒）。请检查该动作的参数。"
    total = ms / 1000.0
    elapsed = 0.0
    step = 0.1
    while elapsed < total and not ctx.cancelled():
        time.sleep(min(step, total - elapsed))
        elapsed += step
    return True, f"已等待 {ms / 1000:g} 秒"


def do_exit(ctx):
    ctx.request_exit()
    return True, "已退出"


# ══════════════════════ ICC 色彩配置（自包含实现） ══════════════════════
# 与 core/sys_settings.py 的 get_current_icc/set_icc 等价，但**不 import
# 主程序任何模块**（本文件会被原样复制进导出运行器包，运行器包里只有
# actions.py + proc_text.py）。只用标准库 ctypes 调用 user32/gdi32。
#
# 恢复闭环：应用前先把当前 ICC 路径写进运行器包内的 icc_previous.json；
# 之后执行 param="restore" 的 icc 动作即可恢复（无记录则恢复系统默认）。
ICC_VALID_EXTS = (".icc", ".icm")
ICC_RESTORE = "restore"
ICC_STATE_FILENAME = "icc_previous.json"


def _icc_state_path():
    """原值记录文件：放在本模块（运行器包里是 runner/core/）旁边。

    ★ 打包后（PyInstaller onefile）`__file__` 在临时解包目录里，写进去的原值
    会随退出一起消失——「下次启动恢复 ICC」就失效了。改放 exe 旁边。
    导出运行器本身是源码运行（不是 frozen），路径行为不变。
    """
    import sys as _sys

    if getattr(_sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(_sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, ICC_STATE_FILENAME)


def _read_icc_state():
    """读取之前记录的「应用前原值」；没有/损坏都返回空串（当作无记录）。"""
    try:
        with open(_icc_state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        prev = data.get("previous") if isinstance(data, dict) else None
        return prev if isinstance(prev, str) else ""
    except Exception:
        return ""


def _write_icc_state(previous):
    """记录「应用前原值」。写失败不影响本次应用，只影响日后恢复。"""
    try:
        with open(_icc_state_path(), "w", encoding="utf-8") as f:
            json.dump({"previous": previous or ""}, f, ensure_ascii=False)
        return True
    except Exception:
        return False


def _icc_api_ready():
    """声明 Win32 原型（64 位下句柄必须按指针宽度，避免截断）。"""
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.PostMessageW.restype = ctypes.c_bool
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p
        ]
        gdi32.GetICMProfileW.restype = ctypes.c_bool
        gdi32.GetICMProfileW.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_wchar_p
        ]
        gdi32.SetICMProfileW.restype = ctypes.c_bool
        gdi32.SetICMProfileW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        return True
    except Exception:
        return False


def _get_current_icc():
    """当前显示器 ICC 配置文件路径；读取失败返回空字符串（与主程序一致）。"""
    try:
        if not _icc_api_ready():
            return ""
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        if not hdc:
            return ""
        try:
            size = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(1024)
            ok = gdi32.GetICMProfileW(hdc, ctypes.byref(size), buf)
            return buf.value if ok else ""
        finally:
            user32.ReleaseDC(0, hdc)
    except Exception:
        return ""


def _set_icc(path):
    """应用 ICC 配置文件；path 为空字符串时恢复系统默认。

    返回 (ok, 面向用户的说明)。与 core.sys_settings.set_icc 同行为。
    """
    try:
        if not _icc_api_ready():
            return False, "当前系统不支持色彩配置接口，无法应用 ICC 文件。"
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        if not hdc:
            return False, "无法连接显示器以修改色彩设置。请确认屏幕正常连接并稍后重试。"
        try:
            result = gdi32.SetICMProfileW(hdc, path or "")
        finally:
            user32.ReleaseDC(0, hdc)

        if result:
            # 广播 WM_SETTINGCHANGE，让系统刷新色彩设置
            user32.PostMessageW(0xFFFF, 0x001A, 0, 0)
            # ★ SetICMProfileW 在 Win11 24H2 上对显示器是假成功：返回 TRUE，
            #   但系统当前配置不变（只改了临时 DC 的关联）。必须读回校验，
            #   否则运行器会一路报「已应用」，用户看到的却是什么都没发生。
            if path:
                cur = _get_current_icc()
                if cur and os.path.basename(cur).lower() != os.path.basename(path).lower():
                    return False, (
                        f"ICC 没有生效：系统当前仍是「{os.path.basename(cur)}」。"
                        "Windows 没有接受这次切换（旧色彩接口在当前系统版本上已失效）。"
                    )
            return True, "ICC 已应用"
        return False, "调色文件（ICC）加载失败。请确认文件有效且未被占用，然后重试。"
    except Exception:
        return False, "应用调色文件时出错，请重试。详见日志。"


def do_icc(ctx, param):
    """独立运行器的 ICC 动作：应用指定文件 / 恢复原值。

    参数（与主程序第 28 轮起的序列化格式一致）：
      - ".icc/.icm 绝对路径" 字符串      → 应用该文件，并记录应用前原值
      - {"path": "..."} 字典            → 同上（导入兼容结构）
      - "restore"                       → 恢复上次应用前的原值（无记录则恢复系统默认）
    旧 "on"/"off" 依赖主程序 Config（icc_profile/dispwin），独立运行器没有，
    如实拒绝并提示回主程序改配置——绝不假装成功。
    """
    if getattr(ctx, "dry_run", False):
        ctx.log("info", "演练模式：跳过 ICC 应用（未修改系统）")
        return True, "演练模式：已跳过 ICC 色彩应用（未修改系统）"

    if isinstance(param, dict):
        target = (param.get("path") or "").strip()
        mode = "path"
    else:
        raw = (param or "").strip()
        if raw == ICC_RESTORE:
            mode = "restore"
            target = ""
        elif raw in ("on", "off"):
            ctx.log("warn", f"icc 动作仍是旧的「{raw}」参数，独立运行器无法解析")
            return False, (
                "这个 ICC 动作还是旧的「开启/关闭」设置，独立运行器看不懂。"
                "请在 DongyuTool 的自动化编辑器里把它改成「选择 ICC 文件」"
                "或「恢复 ICC 滤镜」，然后重新导出。"
            )
        else:
            mode = "path"
            target = raw

    # ── 恢复：回到上次应用前的 ICC ──
    if mode == "restore":
        prev = _read_icc_state()
        target_path = prev or ""
        ok, msg = _set_icc(target_path)
        if not ok:
            ctx.log("error", f"icc 恢复失败：{msg}")
            return False, "恢复原来的 ICC 色彩配置失败，请重试。详见日志。"
        _write_icc_state("")
        if prev:
            return True, f"已恢复：{os.path.basename(prev)}"
        return True, "已恢复系统默认色彩配置"

    # ── 应用：校验 → 记原值 → 应用 → 落状态 ──
    if not target:
        return False, "未指定要应用的 ICC 文件"
    if not os.path.exists(target):
        return False, (
            f"找不到这个 ICC 文件：{os.path.basename(target)}。"
            "请确认导出后文件位置没有变化，然后重试。"
        )
    ext = os.path.splitext(target)[1].lower()
    if ext not in ICC_VALID_EXTS:
        return False, (
            f"不支持的配置文件格式：{ext or '（无扩展名）'}，"
            f"仅支持 {' / '.join(ICC_VALID_EXTS)}"
        )

    before = _get_current_icc()
    ok, msg = _set_icc(target)
    if not ok:
        ctx.log("error", f"icc 应用失败：{target}（{msg}）")
        return False, msg
    if os.path.normcase(before) != os.path.normcase(target):
        if not _write_icc_state(before):
            ctx.log("warn", "icc 原值记录写入失败，日后可能无法自动恢复")
    return True, f"已应用：{os.path.basename(target)}"


DISPLAY_NAMES = {
    "resolution": "改分辨率",
    "monitor": "监视器",
    "icc": "ICC 滤镜",
    "clipboard": "剪贴板",
    "cleanmem": "清理内存",
    "run": "启动程序",
    "openurl": "打开网页",
    "kill": "结束进程",
    "sleep": "等待",
    "exit": "结束本脚本",
}


def display_name(action_type):
    return DISPLAY_NAMES.get(action_type, action_type)
