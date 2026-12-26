"""
导出「独立运行脚本」：生成 .bat 启动器 + 轻量运行器 + 规则文件

为什么不是单个 .bat：
  现有自动化动作（启动程序 / 结束进程 / 打开网页 / 等待）里，
  BAT 只能勉强做「启动程序」，做不了进程监控、防抖、冷却、托盘、单实例锁，
  更没法保证「同一触发条件不会重复执行危险动作」。
  所以采用 .bat（启动器，负责找解释器、隐藏控制台）+ Python 轻量运行器
  （真正干活）+ rule.json（规则数据）的组合，一次导出整套文件。

为什么要复制 core/actions.py：
  运行器必须和主程序执行**同一份**动作实现。导出时把当前源码原样复制进
  运行器包，而不是让运行器 import 主程序（用户可能只拿走导出目录）。

★ 复用导出目录的策略（第 36 轮，治本）：
  导出向导默认目标目录是桌面，且允许选择任意已存在目录。旧行为只在
  已存在目录上覆盖自身文件清单，会留下旧 bundle 的残留（旧名启动器、
  跨版本模块、运行时 STOP/锁文件），用户可能双击到旧启动器；向正在
  运行的部署覆写还会重置其待恢复的 ICC 原值记录。现在：
    1) has_existing_bundle 能识别「这套文件是我们导出的」；
    2) 默认拒绝静默覆写（build_bundle replace_existing=False），
       必须由向导拿到用户明确确认后才替换；
    3) 替换前干净重建：只删**能肯定是本软件生成**的文件
       （stale_bundle_files 按内容标记识别 .bat，绝不按扩展名猜），
       用户自己的文件不会误伤；runner/logs 日志一律保留；
    4) 锁文件里是活进程（监控正在运行）时直接拒绝，指路 /stop。
"""

import ctypes
import json
import os
import re
import shutil
import sys
from datetime import datetime

from core import actions as action_impl

BUNDLE_FORMAT = "dongyu.runner"
BUNDLE_VERSION = 1

MODE_ONCE = "once"
MODE_LOOP = "loop"
MODE_TRAY = "tray"
MODES = (MODE_ONCE, MODE_LOOP, MODE_TRAY)
MODE_TEXT = {
    MODE_ONCE: "执行一次后退出",
    MODE_LOOP: "持续监控（不驻留托盘）",
    MODE_TRAY: "持续监控并驻留托盘",
}
LOG_LEVELS = ("off", "error", "full")
LOG_TEXT = {"off": "不记录", "error": "只记录错误", "full": "完整运行日志"}

INTERVAL_MIN = 1
INTERVAL_MAX = 3600

RUNNER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner")
RUNNER_ENTRY = os.path.join(RUNNER_DIR, "dongyu_runner.py")
BUNDLED_MODULES = ("actions.py", "proc_text.py")

# ── bundle 目录结构约定（导出侧与运行侧共用，防漂移）──
BUNDLE_RUNNER_DIR = "runner"
BUNDLE_RUNNER_ENTRY_NAME = "dongyu_runner.py"
BUNDLE_RULE_NAME = "rule.json"
BUNDLE_STOP_NAME = "STOP"
BUNDLE_LOCK_NAME = ".runner.lock"
README_NAME = "使用说明.txt"
# 我们生成的 .bat 内容里一定含运行器路径（BAT 模板固定行）；
# 复用目录清理时**按内容标记**识别自家启动器，用户自己的 .bat 不含
# 该标记，绝不会被误删。
BAT_MARKER = "dongyu_runner.py"

EXISTING_BUNDLE_ERROR = (
    "这个目录里已经有一套本软件导出的监控文件。继续导出会覆盖同名文件"
    "并清理旧的启动器等残留文件，请在导出向导里确认「替换」后再试。"
)
RUNNING_BUNDLE_ERROR = (
    "这个目录里的监控似乎正在运行（检测到运行中的实例锁）。"
    "请先双击该目录里的启动器并加上 /stop 停止监控，再重新导出。"
)

_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ExportError(Exception):
    pass


# ══════════════════════ 校验 ══════════════════════
def sanitize_base_name(name):
    """去掉 Windows 文件名非法字符；空名回落到默认名"""
    cleaned = _BAD_NAME_CHARS.sub("_", str(name or "")).strip().strip(".")
    cleaned = cleaned[:60].strip()
    return cleaned or "dongyu-monitor"


ICC_LEGACY_PARAM_ERROR = (
    "动作「ICC 滤镜」还是旧的「开启/关闭」设置，独立运行器无法执行。"
    "请在 DongyuTool 里把它改成「选择 ICC 文件」或「恢复 ICC 滤镜」后重试。"
)


def legacy_icc_actions(actions):
    """返回仍是旧「开启/关闭」参数的 icc 动作（无法导出的那一批）。

    第 31 轮起 icc 放行进导出运行器（参数 = 文件路径 / "restore"），
    但旧 on/off 参数运行器解析不了。导出向导（UI 预校验）与
    validate_settings（build_bundle 兜底）共用本函数，避免两边口径漂移。
    """
    legacy = []
    for action in actions or []:
        if not isinstance(action, dict) or action.get("type") != "icc":
            continue
        param = action.get("param", "")
        if isinstance(param, str) and param.strip() in ("on", "off"):
            legacy.append(action)
    return legacy


def export_unsupported_names():
    """独立运行器暂不支持的动作显示名列表（单一事实来源，UI 直接用）。

    第 36 轮：自动化页导出卡原本把清单写死成「改分辨率 / 监视器 / ICC /
    清理内存」，第 31 轮 icc 放行后该文案过期=反向不诚实（对用户宣称
    不支持其实已支持的功能）。改为从 ACTION_CAPABILITIES 动态生成，
    能力矩阵变了文案自动跟着变，杜绝再次过期。
    """
    return [action_impl.display_name(t)
            for t, cap in action_impl.ACTION_CAPABILITIES.items()
            if not cap.get("runner")]


def validate_settings(targets, actions, interval, mode, log_level,
                      base_name=None):
    """返回错误列表（空列表=可导出）"""
    errors = []

    if not targets:
        errors.append("还没有选择监控目标程序，无法导出")
    else:
        for target in targets:
            if not str(target).strip():
                errors.append("监控目标里有空项")

    if not actions:
        errors.append("这条规则没有可执行的动作，导出的脚本什么都不会做")

    blocked = action_impl.runner_unsupported(actions)
    if blocked:
        for item in blocked:
            errors.append(
                f"动作「{action_impl.display_name(item['type'])}」独立运行器无法执行："
                f"{item['reason']}"
            )

    # ICC 已放行（第 31 轮），但旧「开启/关闭」参数运行器解析不了，
    # 导出时就拦下来，避免用户导出一个必然失败的脚本
    if legacy_icc_actions(actions):
        errors.append(ICC_LEGACY_PARAM_ERROR)

    try:
        value = int(interval)
    except Exception:
        value = None
    if value is None or not (INTERVAL_MIN <= value <= INTERVAL_MAX):
        errors.append(f"扫描间隔必须是 {INTERVAL_MIN}~{INTERVAL_MAX} 之间的整数秒")

    if mode not in MODES:
        errors.append(f"运行方式不合法：{mode}")

    if log_level not in LOG_LEVELS:
        errors.append(f"日志选项不合法：{log_level}")

    if base_name is not None:
        cleaned = sanitize_base_name(base_name)
        if len(cleaned) < 1:
            errors.append("文件名不能为空")

    return errors


def build_rule(name, targets, condition, actions, interval, mode,
               log_level, created_at=None):
    """构造 rule.json 的内容（运行器启动时会再校验一次）"""
    return {
        "kind": BUNDLE_FORMAT,
        "format_version": BUNDLE_VERSION,
        "created_by": "DongyuTool",
        "created_at": (created_at or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"),
        "name": str(name or "独立监控"),
        "targets": [str(t).strip() for t in targets if str(t).strip()],
        "condition": "close" if condition == "close" else "start",
        "actions": [
            {"type": a.get("type", ""), "param": a.get("param", "")}
            for a in actions if isinstance(a, dict)
        ],
        "interval": int(interval),
        "mode": mode,
        "log_level": log_level,
        # 连续 2 次扫描一致才算状态变化（与主程序一致）；
        # 两次触发至少隔 30 秒，避免程序闪退闪进时反复执行
        "debounce_samples": 2,
        "min_trigger_gap": 30,
    }


# ══════════════════════ BAT 模板 ══════════════════════
_BAT_TEMPLATE = r"""@echo off
setlocal
chcp 65001 >nul
set "HERE=%~dp0"

if /I "%~1"=="/stop" goto :dongyu_stop
if /I "%~1"=="/log" goto :dongyu_log

set "PY="
if exist "%HERE%runtime\{runtime_name}" set "PY=%HERE%runtime\{runtime_name}"
if not defined PY if exist "{recorded_py}" set "PY={recorded_py}"
if not defined PY call :dongyu_find {runtime_name}
{fallback_line}if not defined PY goto :dongyu_nopython

"%PY%" "%HERE%runner\dongyu_runner.py" %*
set "RC=%ERRORLEVEL%"
if "%RC%"=="2" pause
exit /b %RC%

:dongyu_find
for %%I in (%1) do if not defined PY set "PY=%%~$PATH:I"
exit /b 0

:dongyu_stop
> "%HERE%runner\STOP" echo stop
echo Stop flag created. A running monitor will exit within one check interval.
exit /b 0

:dongyu_log
if exist "%HERE%runner\logs" start "" "%HERE%runner\logs"
exit /b 0

:dongyu_nopython
echo.
echo Python was not found on this computer.
echo.
echo This monitor needs Python 3.8+ to run. Options:
echo   1. Install Python from https://www.python.org/downloads/
echo      (tick "Add python.exe to PATH" during install), then run this file again.
echo   2. Or copy a portable Python folder into "%HERE%runtime"
echo      so that "%HERE%runtime\{runtime_name}" exists.
echo.
pause
exit /b 3
"""


def _valid_recorded_python(path):
    """录制下来的解释器路径要能安全写进 BAT（不含会破坏语法的字符）"""
    if not path:
        return ""
    if any(ch in path for ch in ('"', "%", "\n", "\r", "&", "|", "<", ">", "^")):
        return ""
    return path


def render_bat(mode, python_exe=None):
    """生成启动器内容。once 模式用 python.exe（能看到结果），
    后台/托盘模式用 pythonw.exe（不弹控制台窗口）。"""
    python_exe = python_exe or sys.executable or ""
    want_windowless = mode in (MODE_LOOP, MODE_TRAY)

    runtime_name = "pythonw.exe" if want_windowless else "python.exe"

    recorded = ""
    if python_exe:
        candidate = python_exe
        if want_windowless:
            alt = os.path.join(os.path.dirname(python_exe), "pythonw.exe")
            if os.path.isfile(alt):
                candidate = alt
        if os.path.isfile(candidate):
            recorded = _valid_recorded_python(candidate)

    return _BAT_TEMPLATE.format(
        runtime_name=runtime_name,
        recorded_py=recorded,
        # 已经是 python.exe 时不必再找一遍，避免 BAT 里出现重复行
        fallback_line=(
            "" if runtime_name.lower() == "python.exe"
            else "if not defined PY call :dongyu_find python.exe\n"
        ),
    ).replace("\n", "\r\n")


# ══════════════════════ 生成整套文件 ══════════════════════
def _readme_text(rule, base_name, mode, log_level):
    mode_hint = {
        MODE_ONCE: (
            f"双击 {base_name}.bat：检查一次目标程序，满足条件就执行动作，"
            "执行完自动退出。"
        ),
        MODE_LOOP: (
            f"双击 {base_name}.bat：后台按 {rule['interval']} 秒间隔持续监控，"
            "不显示任何窗口。\n"
            f"停止方法：双击 {base_name}.bat /stop（或新建一个名为 STOP 的空文件放在 runner 目录）。"
        ),
        MODE_TRAY: (
            f"双击 {base_name}.bat：按 {rule['interval']} 秒间隔持续监控，"
            "并在系统托盘显示图标。\n"
            "托盘菜单可查看状态、暂停/继续监控、打开日志、退出监控。"
        ),
    }[mode]

    return "\n".join([
        f"DongyuTool 独立监控 · {rule['name']}",
        "=" * 46,
        "",
        f"监控目标：{'、'.join(rule['targets'])}",
        f"触发条件：{'目标启动时' if rule['condition'] == 'start' else '目标关闭时'}",
        f"扫描间隔：{rule['interval']} 秒（轮询间隔，不是硬实时保证）",
        f"运行方式：{MODE_TEXT[mode]}",
        f"日志：{LOG_TEXT.get(log_level, log_level)}",
        "",
        "怎么用",
        "------",
        mode_hint,
        "",
        "运行依赖",
        "--------",
        "需要 Python 3.8 或更高版本（本机已安装过 DongyuTool 的话通常已有）。",
        "如果提示找不到 Python，可以装一个官方的 Python，或者把一个便携版",
        "Python 放进本目录下的 runtime 文件夹（里面要有 pythonw.exe）。",
        "",
        "文件说明",
        "--------",
        f"  {base_name}.bat        启动器（双击运行；支持 /stop、/log 参数）",
        "  runner\\dongyu_runner.py   轻量运行器（不加载主界面）",
        "  runner\\rule.json          这条监控的规则（可用记事本查看）",
        "  runner\\core\\             与主程序同源的动作实现",
        "  runner\\core\\" + action_impl.ICC_STATE_FILENAME
        + "  ICC 应用前的原值记录（每次导出时重置，运行器自动维护）",
        "  runner\\logs\\             日志（仅在开启日志时生成）",
        "",
        "安全说明",
        "--------",
        "· 规则文件里的内容只会被当作数据使用，不会被当作命令执行。",
        "· 不会请求管理员权限、不会关闭安全功能。",
        "· 如果规则里含有「ICC 滤镜」动作，运行器会按设置切换显示器色彩配置；",
        "  应用前的原值会被自动记录，可再用「恢复 ICC 滤镜」动作还原。",
        "· 同一个规则同时只允许运行一份，避免重复执行动作。",
        "· 重新导出到同一目录时会覆盖同名文件，并清理本软件生成的旧启动器；",
        "  runner\\logs\\ 里的日志会保留。",
        "",
    ])


# ══════════════════════ 复用目录检测与干净重建（第 36 轮）══════════════════════
def _bundle_paths(out_dir):
    """返回 (runner 目录, runner/core 目录)（不创建，仅拼路径）"""
    runner_dir = os.path.join(out_dir, BUNDLE_RUNNER_DIR)
    return runner_dir, os.path.join(runner_dir, "core")


def has_existing_bundle(out_dir):
    """out_dir 里是否已有一套本软件导出的监控文件。

    判定标记（满足其一）：
      - runner\\dongyu_runner.py 存在（导出时复制进去的运行器入口）；
      - runner\\rule.json 存在且 kind 是本软件的 bundle 格式。
    损坏/不可解析的 rule.json 也按「已有 bundle」保守处理——宁可多问
    用户一次，也不静默覆写。
    """
    if not out_dir or not os.path.isdir(out_dir):
        return False
    runner_dir, _ = _bundle_paths(out_dir)
    if os.path.isfile(os.path.join(runner_dir, BUNDLE_RUNNER_ENTRY_NAME)):
        return True
    rule_path = os.path.join(runner_dir, BUNDLE_RULE_NAME)
    if os.path.isfile(rule_path):
        try:
            with open(rule_path, "r", encoding="utf-8") as f:
                return json.load(f).get("kind") == BUNDLE_FORMAT
        except Exception:
            return True
    return False


def _read_lock_pid(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return int((f.read() or "0").strip() or 0)
    except Exception:
        return 0


def _pid_alive(pid):
    """探测进程是否存活（与运行器 InstanceLock 同款逻辑，Windows ctypes）。"""
    if pid <= 0:
        return False
    if not sys.platform.startswith("win"):
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, 0, int(pid))  # 有限查询权限
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True
    except Exception:
        return False


def bundle_running(out_dir):
    """目标目录里的监控是否正在运行（实例锁里记录着活进程）。

    正在运行的部署不能被覆写：替换文件会打断它，且会重置其待恢复的
    ICC 原值记录（第 34 轮语义：导出即新部署）。
    """
    if not out_dir or not os.path.isdir(out_dir):
        return False
    lock = os.path.join(out_dir, BUNDLE_RUNNER_DIR, BUNDLE_LOCK_NAME)
    pid = _read_lock_pid(lock)
    return bool(pid and pid != os.getpid() and _pid_alive(pid))


def stale_bundle_files(out_dir):
    """干净重建时要清理的旧 bundle 残留（绝对路径，排序稳定）。

    只列**能肯定是本软件生成**的文件：
      - 顶层内容含 BAT_MARKER 的 .bat（我们生成的启动器；按内容识别，
        用户自己的 .bat 不含该标记，绝不会被误删）；
      - runner\\STOP、runner\\.runner.lock（运行时文件：旧部署残留会让
        新监控立刻退出或误判「已在运行」，运行器自身虽有容忍逻辑，
        导出侧同样清掉更干净）；
      - runner\\core\\ 里不在本次导出清单内的文件（跨版本残留模块）。
    runner\\logs\\ 下的日志一律保留（历史证据，用户可能要查）。
    """
    if not out_dir or not os.path.isdir(out_dir):
        return []
    stale = []
    runner_dir, core_dir = _bundle_paths(out_dir)

    try:
        top_names = os.listdir(out_dir)
    except Exception:
        top_names = []
    for name in top_names:
        path = os.path.join(out_dir, name)
        if not name.lower().endswith(".bat") or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                if BAT_MARKER in f.read(8192):
                    stale.append(path)
        except Exception:
            continue

    for name in (BUNDLE_STOP_NAME, BUNDLE_LOCK_NAME):
        path = os.path.join(runner_dir, name)
        if os.path.isfile(path):
            stale.append(path)

    keep = {"__init__.py"} | set(BUNDLED_MODULES) | {action_impl.ICC_STATE_FILENAME}
    try:
        core_names = os.listdir(core_dir)
    except Exception:
        core_names = []
    for name in core_names:
        if name in keep:
            continue
        path = os.path.join(core_dir, name)
        if os.path.isfile(path):
            stale.append(path)

    return sorted(stale)


def clean_stale_bundle(out_dir):
    """删除旧 bundle 残留，返回实际删掉的路径列表（尽力而为，不抛异常）。"""
    removed = []
    for path in stale_bundle_files(out_dir):
        try:
            os.remove(path)
            removed.append(path)
        except Exception:
            pass
    return removed


def build_bundle(out_dir, rule, base_name=None, python_exe=None,
                 replace_existing=False):
    """把整套文件写到 out_dir，返回清单。

    out_dir: 导出目录（会被创建）
    rule: build_rule() 的结果
    replace_existing: 目录里已有一套导出文件时是否允许替换。
        False（默认）= 拒绝并提示去向导确认——绝不静默覆写；
        True = 先干净重建（清理旧启动器等残留）再写入。
    返回 {"ok", "errors", "bat", "files", "dir", "cleaned"}
    """
    errors = validate_settings(
        rule.get("targets"), rule.get("actions"), rule.get("interval", 0),
        rule.get("mode", ""), rule.get("log_level", ""), base_name or rule.get("name")
    )
    if errors:
        return {"ok": False, "errors": errors, "files": [], "bat": "",
                "dir": out_dir, "cleaned": []}

    if not os.path.isfile(RUNNER_ENTRY):
        return {
            "ok": False,
            "errors": [f"运行器模板缺失：{RUNNER_ENTRY}"],
            "files": [], "bat": "", "dir": out_dir, "cleaned": [],
        }

    # 复用已存在 bundle 的目录：默认拒绝；显式替换才干净重建；
    # 监控正在运行（锁文件里是活 PID）时直接拒绝并指路 /stop。
    cleaned = []
    if has_existing_bundle(out_dir):
        if not replace_existing:
            return {"ok": False, "errors": [EXISTING_BUNDLE_ERROR],
                    "files": [], "bat": "", "dir": out_dir, "cleaned": []}
        if bundle_running(out_dir):
            return {"ok": False, "errors": [RUNNING_BUNDLE_ERROR],
                    "files": [], "bat": "", "dir": out_dir, "cleaned": []}
        cleaned = clean_stale_bundle(out_dir)

    base_name = sanitize_base_name(base_name or rule.get("name"))
    mode = rule["mode"]
    log_level = rule.get("log_level", "error")

    try:
        os.makedirs(out_dir, exist_ok=True)
        runner_dir = os.path.join(out_dir, "runner")
        core_dir = os.path.join(runner_dir, "core")
        os.makedirs(core_dir, exist_ok=True)

        files = []

        # 1) 运行器 + 同源动作实现
        shutil.copyfile(RUNNER_ENTRY, os.path.join(runner_dir, "dongyu_runner.py"))
        files.append(os.path.join(runner_dir, "dongyu_runner.py"))

        core_init = os.path.join(core_dir, "__init__.py")
        with open(core_init, "w", encoding="utf-8", newline="\n") as f:
            f.write('"""导出运行器自带的动作实现（与主程序同源）。"""\n')
        files.append(core_init)

        for module in BUNDLED_MODULES:
            src = os.path.join(os.path.dirname(os.path.abspath(__file__)), module)
            dst = os.path.join(core_dir, module)
            shutil.copyfile(src, dst)
            files.append(dst)

        # 1.5) ICC 原值记录：随每次导出重置为明确的「无记录」初始态（第 34 轮）
        #   运行器把「应用前的原值」写在 actions.py 旁边的 icc_previous.json
        #   （core/actions.py::_icc_state_path 按模块位置解析，运行器包里即
        #   runner/core/）。导出向导允许选择任意已存在目录（默认桌面），
        #   复用目录时旧 bundle/旧规则运行后留下的记录不会自动清掉——残留的
        #   previous 会让「恢复 ICC 滤镜」恢复出错误的色彩配置。导出即新部署，
        #   状态文件必须回到确定性空态：apply/restore 的记录只在本 bundle
        #   自己的生命周期内有效。文件名与 actions.py 共用常量，避免漂移。
        icc_state_path = os.path.join(core_dir, action_impl.ICC_STATE_FILENAME)
        with open(icc_state_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"previous": ""}, f, ensure_ascii=False)
        files.append(icc_state_path)

        # 2) 规则
        rule_path = os.path.join(runner_dir, BUNDLE_RULE_NAME)
        with open(rule_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(rule, f, ensure_ascii=False, indent=2)
        files.append(rule_path)

        # 3) 启动器（内容全是固定模板，不含用户文本）
        bat_path = os.path.join(out_dir, f"{base_name}.bat")
        with open(bat_path, "w", encoding="utf-8", newline="") as f:
            f.write(render_bat(mode, python_exe=python_exe))
        files.append(bat_path)

        # 4) 说明
        readme = os.path.join(out_dir, README_NAME)
        with open(readme, "w", encoding="utf-8", newline="\r\n") as f:
            f.write(_readme_text(rule, base_name, mode, log_level))
        files.append(readme)

        # 5) 日志目录（放在 runner 下，与运行器约定一致）
        os.makedirs(os.path.join(runner_dir, "logs"), exist_ok=True)

        return {"ok": True, "errors": [], "files": files,
                "bat": bat_path, "dir": out_dir, "cleaned": cleaned}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errors": [f"写入文件失败：{e}"],
                "files": [], "bat": "", "dir": out_dir, "cleaned": cleaned}


def bundle_summary(mode, log_level):
    """导出向导底部那句「导出文件」说明"""
    parts = ["后台监控运行器"]
    if mode == MODE_TRAY:
        parts.append("托盘控制")
    if mode == MODE_ONCE:
        parts = ["一次性执行器"]
    return " + ".join(parts)
