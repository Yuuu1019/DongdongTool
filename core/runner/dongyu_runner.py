#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DongyuTool 独立监控运行器（无界面）

由主程序「自动化 → 导出脚本」生成。双击同目录的 .bat 即可运行，
**不会启动完整的 DongyuTool 主界面**，也不会加载任何页面或视觉资源。

三种运行方式（写在 rule.json 里，导出时由用户选择）：
  once  检查一次，满足条件就执行动作，然后退出
  loop  按扫描间隔持续监控（不驻留托盘，用 .bat /stop 或 STOP 文件停止）
  tray  按扫描间隔持续监控，并在系统托盘提供暂停 / 退出入口

约束：
- 只执行 rule.json 里声明的动作，动作实现与主程序同源（core/actions.py）。
- 配置里的字符串永远不会被拼进命令行执行（不用 shell=True）。
- 需要 PySide6 的只有 tray 模式；once / loop 模式完全不导入 Qt。
"""

import ctypes
import json
import os
import sys
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

RUNNER_VERSION = 1
RULE_FILE = "rule.json"
STOP_FILE = "STOP"
LOCK_FILE = ".runner.lock"

MODE_ONCE = "once"
MODE_LOOP = "loop"
MODE_TRAY = "tray"
MODES = (MODE_ONCE, MODE_LOOP, MODE_TRAY)

LOG_LEVELS = ("off", "error", "full")

INTERVAL_MIN = 1
INTERVAL_MAX = 3600

EXIT_OK = 0
EXIT_RULE_ERROR = 2
EXIT_NO_TRAY = 3
EXIT_ALREADY_RUNNING = 4
EXIT_STOPPED = 0


# ══════════════════════ 基础工具 ══════════════════════
def _timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log_dir():
    """日志目录：优先放在运行器旁边，不可写时退到 %LOCALAPPDATA%"""
    candidate = os.path.join(HERE, "logs")
    try:
        os.makedirs(candidate, exist_ok=True)
        probe = os.path.join(candidate, ".w")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return candidate
    except Exception:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        fallback = os.path.join(base, "DongyuTool", "runner")
        os.makedirs(fallback, exist_ok=True)
        return fallback


class Logger:
    """极简日志：默认只记错误，用户可开完整日志；关闭时不写文件。"""

    def __init__(self, level="error", name="runner"):
        self.level = level if level in LOG_LEVELS else "error"
        self.path = ""
        if self.level == "off":
            return
        try:
            self.path = os.path.join(_log_dir(), f"{name}.log")
        except Exception:
            self.path = ""

    def _write(self, tag, msg):
        line = f"[{_timestamp()}] [{tag}] {msg}"
        if self.level == "full" or tag == "ERROR":
            print(line, flush=True)
        if not self.path:
            return
        try:
            # 单条 >1MB 时轮转一次，避免无限增长
            if os.path.exists(self.path) and os.path.getsize(self.path) > 1024 * 1024:
                os.replace(self.path, self.path + ".1")
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def info(self, msg):
        if self.level == "full":
            self._write("INFO", msg)

    def warn(self, msg):
        if self.level in ("full", "error"):
            self._write("WARN", msg)

    def error(self, msg):
        if self.level in ("full", "error"):
            self._write("ERROR", msg)


# ══════════════════════ 进程枚举（纯标准库） ══════════════════════
def _iter_process_names_ctypes():
    """用 Toolhelp32 枚举进程名（不依赖 psutil）"""
    TH32CS_SNAPPROCESS = 0x00000002
    MAX_PATH = 260

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * MAX_PATH),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    names = set()
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return names
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile
            if name:
                names.add(str(name).lower())
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return names


def running_process_names():
    """当前运行中的进程名集合（小写）。psutil 可用则优先用它，保证与主程序一致。"""
    try:
        import psutil  # noqa: PLC0415 - 可选加速，缺失时走 ctypes
    except Exception:
        return _iter_process_names_ctypes()
    names = set()
    try:
        for proc in psutil.process_iter(["name"]):
            try:
                info = getattr(proc, "info", None)
                name = info.get("name") if isinstance(info, dict) else None
                if not name:
                    name = proc.name()
            except Exception:
                continue
            if name:
                names.add(str(name).lower())
    except Exception:
        return _iter_process_names_ctypes()
    return names


def is_any_running(targets, running=None):
    """目标进程是否有一个在运行（与主程序一致的 .exe 补全规则）"""
    if not targets:
        return False
    names = running if running is not None else running_process_names()
    for raw in targets:
        target = str(raw).strip().lower()
        if not target:
            continue
        if target in names:
            return True
        if not target.endswith(".exe") and (target + ".exe") in names:
            return True
    return False


# ══════════════════════ 状态机（边沿触发 + 防抖 + 冷却） ══════════════════════
class EdgeDetector:
    """只在「状态稳定变化」时触发一次，避免每轮扫描都重复执行危险动作。

    - 防抖：连续 N 次扫描结果一致才认账（默认 2 次，与主程序一致）
    - 冷却：两次触发之间至少间隔 min_gap 秒，防止程序闪退闪进时反复执行
    """

    def __init__(self, initial_running, condition, debounce_samples=2, min_gap=30.0):
        self.state = "running" if initial_running else "stopped"
        self.condition = condition
        self.debounce = max(1, int(debounce_samples))
        self.min_gap = max(0.0, float(min_gap))
        self._pending_count = 0
        self._last_fire = 0.0

    def feed(self, now_running, now_ts):
        """返回 "start"/"close" 表示应当触发；None 表示不触发"""
        now_state = "running" if now_running else "stopped"
        if now_state == self.state:
            self._pending_count = 0
            return None

        self._pending_count += 1
        if self._pending_count < self.debounce:
            return None

        self._pending_count = 0
        self.state = now_state

        if self.condition == "start" and now_state != "running":
            return None
        if self.condition == "close" and now_state != "stopped":
            return None

        if self.min_gap and (now_ts - self._last_fire) < self.min_gap:
            return None
        self._last_fire = now_ts
        return "start" if now_state == "running" else "close"


# ══════════════════════ 规则 ══════════════════════
class RuleError(Exception):
    pass


def load_rule(path):
    """读取并校验 rule.json；任何不合规都抛 RuleError（绝不含糊地跑）"""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            rule = json.load(f)
    except FileNotFoundError:
        raise RuleError(f"找不到规则文件：{path}")
    except Exception as e:
        raise RuleError(f"规则文件无法解析：{e}")

    if not isinstance(rule, dict):
        raise RuleError("规则文件根节点不是对象")
    if rule.get("kind") != "dongyu.runner":
        raise RuleError("这不是 DongyuTool 导出的运行规则")
    version = rule.get("format_version")
    if version != RUNNER_VERSION:
        raise RuleError(f"规则格式版本不支持：{version}（运行器支持 {RUNNER_VERSION}）")

    targets = rule.get("targets")
    if not isinstance(targets, list) or not targets:
        raise RuleError("规则没有配置监控目标")
    targets = [str(t).strip() for t in targets if str(t).strip()]
    if not targets:
        raise RuleError("规则没有配置监控目标")
    rule["targets"] = targets

    condition = rule.get("condition", "start")
    if condition not in ("start", "close"):
        raise RuleError(f"触发条件不合法：{condition}")
    rule["condition"] = condition

    mode = rule.get("mode", MODE_ONCE)
    if mode not in MODES:
        raise RuleError(f"运行方式不合法：{mode}")
    rule["mode"] = mode

    try:
        interval = int(rule.get("interval", 5))
    except Exception:
        raise RuleError("扫描间隔必须是整数秒")
    if interval < INTERVAL_MIN or interval > INTERVAL_MAX:
        raise RuleError(
            f"扫描间隔超出范围：{interval}（允许 {INTERVAL_MIN}~{INTERVAL_MAX} 秒）"
        )
    rule["interval"] = interval

    log_level = rule.get("log_level", "error")
    if log_level not in LOG_LEVELS:
        log_level = "error"
    rule["log_level"] = log_level

    actions = rule.get("actions") or []
    if not isinstance(actions, list):
        raise RuleError("动作列表格式不对")
    from core import actions as action_impl  # 与主程序同源的动作实现

    blocked = action_impl.runner_unsupported(actions)
    if blocked:
        detail = "、".join(f"{b['type']}（{b['reason']}）" for b in blocked)
        raise RuleError(f"以下动作独立运行器无法执行，已停止：{detail}")
    for action in actions:
        if not isinstance(action.get("type"), str):
            raise RuleError("动作缺少类型")
    rule["actions"] = actions

    rule.setdefault("name", "未命名监控")
    rule.setdefault("debounce_samples", 2)
    rule.setdefault("min_trigger_gap", 30)
    return rule


# ══════════════════════ 单实例锁 ══════════════════════
def _pid_alive(pid):
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


class InstanceLock:
    """防止同一个规则被同时跑多份（两份同时跑会重复执行危险动作）"""

    def __init__(self, path):
        self.path = path
        self.acquired = False

    def acquire(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    old = int((f.read() or "0").strip() or 0)
            except Exception:
                old = 0
            if old and old != os.getpid() and _pid_alive(old):
                return False
            # 残留锁（进程已退出）→ 接管
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            self.acquired = True
            return True
        except Exception:
            return False

    def release(self):
        if not self.acquired:
            return
        for _ in range(3):
            try:
                if os.path.exists(self.path):
                    with open(self.path, "r", encoding="utf-8") as f:
                        owner = (f.read() or "").strip()
                    if owner == str(os.getpid()):
                        os.remove(self.path)
                break
            except Exception:
                time.sleep(0.05)
        else:
            # 删除被占用时把锁内容清零：后续启动会把「0」当作陈旧锁接管，
            # 不会因为一次删除失败就永久挡住监控
            try:
                with open(self.path, "w", encoding="utf-8") as f:
                    f.write("0")
            except Exception:
                pass
        self.acquired = False


# ══════════════════════ 运行器 ══════════════════════
class RunnerContext:
    """把运行器的状态适配成 core.actions.ActionContext"""

    def __init__(self, runner):
        self._r = runner

    @property
    def dry_run(self):
        return os.environ.get("DONGYU_DRY_RUN") == "1"

    def cancelled(self):
        return self._r.stopping

    def log(self, level, msg):
        if level == "error":
            self._r.log.error(msg)
        elif level == "warn":
            self._r.log.warn(msg)
        else:
            self._r.log.info(msg)

    def request_exit(self):
        # 动作「结束本脚本」：本次监控到此为止
        self._r.stopping = True


class Runner:
    def __init__(self, rule, logger, stop_event=None):
        self.rule = rule
        self.log = logger
        self.name = rule.get("name", "监控")
        self.targets = rule["targets"]
        self.interval = rule["interval"]
        self.mode = rule["mode"]
        self.condition = rule["condition"]
        self.actions = rule.get("actions") or []
        self.stop_event = stop_event or threading.Event()
        self.stopping = False
        self.status = "启动中"
        self.executed = 0
        self.last_result = ""
        self.last_check = ""
        self.paused = False
        self._lock = threading.Lock()

    # ── 状态（给托盘读）──
    def set_status(self, text):
        with self._lock:
            self.status = text

    def snapshot_status(self):
        with self._lock:
            return {
                "text": self.status,
                "executed": self.executed,
                "last_result": self.last_result,
                "last_check": self.last_check,
                "paused": self.paused,
            }

    # ── 停止 ──
    def request_stop(self):
        self.stopping = True
        self.stop_event.set()

    def should_stop(self):
        if self.stopping or self.stop_event.is_set():
            return True
        # 约定的「安全退出」通道：删除或创建 STOP 文件都能让监控结束
        return os.path.exists(os.path.join(HERE, STOP_FILE))

    # ── 执行动作 ──
    def run_actions(self, reason):
        from core import actions as action_impl

        ctx = RunnerContext(self)
        self.log.info(f"触发（{reason}），开始执行 {len(self.actions)} 个动作")
        self.set_status(f"执行动作中（{reason}）")
        ok_count = 0
        for i, action in enumerate(self.actions, 1):
            if ctx.cancelled():
                self.log.warn("执行前收到停止请求，剩余动作跳过")
                break
            ok, msg = action_impl.dispatch(ctx, action.get("type", ""), action.get("param", ""))
            if ok:
                ok_count += 1
            self.log.info(f"  [{i}/{len(self.actions)}] {action.get('type')}：{msg}")
            self.last_result = msg
        self.executed += 1
        summary = f"{ok_count}/{len(self.actions)} 个动作成功"
        self.log.info(f"本轮执行结束：{summary}")
        self.set_status(f"监控中（上次：{summary}）")
        return ok_count

    # ── 一次模式 ──
    def run_once(self):
        running = is_any_running(self.targets)
        matched = (running and self.condition == "start") or (
            (not running) and self.condition == "close"
        )
        self.last_check = _timestamp()
        state_text = "正在运行" if running else "未运行"
        self.log.info(f"检查一次：目标{state_text}，条件={self.condition}")
        if not matched:
            msg = f"目标{state_text}，不满足触发条件（{self.condition}），未执行动作"
            print(msg, flush=True)
            self.set_status(msg)
            return EXIT_OK
        self.run_actions("执行一次")
        self.set_status("已执行一次并结束")
        return EXIT_OK

    # ── 持续监控 ──
    def run_loop(self, on_tick=None):
        initial = is_any_running(self.targets)
        detector = EdgeDetector(
            initial,
            self.condition,
            debounce_samples=self.rule.get("debounce_samples", 2),
            min_gap=self.rule.get("min_trigger_gap", 30),
        )
        self.log.info(
            f"开始持续监控：目标 {', '.join(self.targets)}，"
            f"条件={self.condition}，间隔={self.interval}s，"
            f"初始状态={'运行中' if initial else '未运行'}"
        )
        self.set_status(f"监控中（每 {self.interval} 秒检查一次）")
        try:
            while not self.should_stop():
                tick_start = time.time()
                if not self.paused:
                    try:
                        running = is_any_running(self.targets)
                        self.last_check = _timestamp()
                        reason = detector.feed(running, time.time())
                        if reason:
                            self.log.info(f"检测到目标状态变化：{reason}")
                            self.run_actions(reason)
                    except Exception as e:  # noqa: BLE001 - 单轮失败不能让监控挂掉
                        self.log.error(f"本轮检查失败：{e}")
                        self.set_status(f"检查出错：{e}")
                # 分片睡眠，保证能及时响应退出（轮询间隔是「最多等这么久」，
                # 不是硬实时保证）
                deadline = tick_start + self.interval
                while time.time() < deadline and not self.should_stop():
                    if on_tick is not None:
                        on_tick()
                    time.sleep(min(0.2, max(0.0, deadline - time.time())))
                if on_tick is not None:
                    on_tick()
        finally:
            self.set_status("已停止")
            self.log.info("监控已退出")
        return EXIT_STOPPED


# ══════════════════════ 托盘模式 ══════════════════════
def _make_icon():
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#0EA5E9"))
    painter.drawEllipse(QRectF(4, 4, 56, 56))
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QRectF(18, 18, 28, 28))
    painter.end()
    return QIcon(pix)


def run_tray(runner):
    """托盘模式：只有这一种模式会导入 Qt，且只创建托盘图标，不创建主窗口"""
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
    except Exception as e:  # noqa: BLE001
        msg = (
            "当前电脑没有可用的 PySide6，无法提供托盘图标。\n"
            "请改用「持续监控（不驻留托盘）」方式导出，或用 <脚本名>.bat /stop 停止监控。\n"
            f"（详细信息：{e}）"
        )
        print(msg, flush=True)
        runner.log.error(msg.replace("\n", " "))
        return EXIT_NO_TRAY

    # ★ 必须先有 QApplication 才能查询托盘可用性，否则 Qt 会直接崩掉
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    # offscreen / 无界面环境下没有真实的系统托盘：isSystemTrayAvailable()
    # 会误报可用，强行创建托盘会在退出时触发 Qt 原生崩溃（0xC0000005）。
    # 这种环境本就不该进托盘模式，直接拒绝并干净退出。
    if app.platformName() == "offscreen":
        msg = (
            "当前运行在无界面（offscreen）环境下，没有可用的系统托盘，已停止监控。\n"
            "请改用「持续监控（不驻留托盘）」方式导出。"
        )
        print(msg, flush=True)
        runner.log.error("offscreen 环境无系统托盘，拒绝进入托盘模式")
        return EXIT_NO_TRAY

    if not QSystemTrayIcon.isSystemTrayAvailable():
        msg = (
            "系统托盘不可用（可能被系统设置禁用），已停止监控。\n"
            "请改用「持续监控（不驻留托盘）」方式导出。"
        )
        print(msg, flush=True)
        runner.log.error("系统托盘不可用，拒绝进入无法退出的后台循环")
        return EXIT_NO_TRAY

    tray = QSystemTrayIcon(_make_icon())
    tray.setToolTip(runner.name)

    menu = QMenu()
    act_status = QAction("状态：启动中", menu)
    act_status.setEnabled(False)
    menu.addAction(act_status)
    menu.addSeparator()

    act_pause = QAction("暂停监控", menu)
    act_log = QAction("打开日志文件夹", menu)
    act_stop = QAction("退出监控", menu)

    menu.addAction(act_pause)
    menu.addAction(act_log)
    menu.addSeparator()
    menu.addAction(act_stop)
    tray.setContextMenu(menu)
    tray.show()

    state = {"thread": None, "quitting": False}

    def toggle_pause():
        runner.paused = not runner.paused
        act_pause.setText("继续监控" if runner.paused else "暂停监控")
        runner.set_status("已暂停" if runner.paused else "监控中")

    def open_logs():
        try:
            os.startfile(_log_dir())  # noqa: S606 - 只是打开资源管理器
        except Exception as e:  # noqa: BLE001
            runner.log.warn(f"打开日志文件夹失败：{e}")

    def quit_app():
        if state["quitting"]:
            return
        state["quitting"] = True
        act_status.setText("状态：正在退出…")
        runner.request_stop()
        thread = state["thread"]
        if thread is not None:
            thread.join(timeout=5)
        tray.hide()
        app.quit()

    act_pause.triggered.connect(toggle_pause)
    act_log.triggered.connect(open_logs)
    act_stop.triggered.connect(quit_app)
    tray.activated.connect(
        lambda reason: toggle_pause()
        if reason == QSystemTrayIcon.ActivationReason.Trigger else None
    )

    def refresh():
        info = runner.snapshot_status()
        text = info["text"]
        act_status.setText(f"状态：{text}")
        act_pause.setText("继续监控" if info["paused"] else "暂停监控")
        tray.setToolTip(f"{runner.name}\n{text}")
        if state["thread"] is not None and not state["thread"].is_alive() \
                and not state["quitting"]:
            quit_app()

    timer = QTimer()
    timer.timeout.connect(refresh)
    timer.start(400)

    thread = threading.Thread(target=runner.run_loop, name="dongyu-monitor", daemon=True)
    state["thread"] = thread
    thread.start()

    if os.environ.get("DONGYU_RUNNER_SELFTEST") == "1":
        # 自检模式：不进入事件循环，直接退出（供自动化测试验证托盘可创建）
        runner.request_stop()
        thread.join(timeout=3)
        tray.hide()
        print("SELFTEST_OK tray_created", flush=True)
        return EXIT_OK

    try:
        code = app.exec()
    finally:
        runner.request_stop()
        thread.join(timeout=3)
        tray.hide()
    return EXIT_OK if code == 0 else code


# ══════════════════════ 入口 ══════════════════════
def _print_banner(rule, mode_text):
    print("=" * 52, flush=True)
    print(f" DongyuTool 独立监控 · {rule.get('name', '')}", flush=True)
    print(f" 目标：{'、'.join(rule['targets'])}", flush=True)
    print(f" 方式：{mode_text}", flush=True)
    print("=" * 52, flush=True)


def _stop_via_flag():
    """`xxx.bat /stop`：创建 STOP 文件，让正在跑的监控安全退出"""
    path = os.path.join(HERE, STOP_FILE)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(_timestamp())
        print(f"已请求停止：{path}")
        print("正在运行的监控器会在下一轮检查时退出。")
        return EXIT_OK
    except Exception as e:  # noqa: BLE001
        print(f"无法创建停止标记：{e}")
        return 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    if "/stop" in argv or "--stop" in argv:
        return _stop_via_flag()

    rule_path = os.path.join(HERE, RULE_FILE)
    for arg in argv:
        if arg.lower().endswith(".json"):
            rule_path = arg if os.path.isabs(arg) else os.path.join(HERE, arg)

    try:
        rule = load_rule(rule_path)
    except RuleError as e:
        print(f"[规则错误] {e}", flush=True)
        return EXIT_RULE_ERROR

    logger = Logger(rule["log_level"], name=str(rule.get("name") or "runner"))
    mode = rule["mode"]
    mode_text = {
        MODE_ONCE: "执行一次后退出",
        MODE_LOOP: "持续监控（不驻留托盘）",
        MODE_TRAY: "持续监控并驻留托盘",
    }[mode]
    _print_banner(rule, mode_text)

    lock = InstanceLock(os.path.join(HERE, LOCK_FILE))
    if not lock.acquire():
        msg = "已经有一个同样的监控在运行了，本次不再启动（避免重复执行动作）。"
        print(msg, flush=True)
        logger.warn(msg)
        return EXIT_ALREADY_RUNNING

    # 清掉上一次遗留的停止标记，否则新启动会立刻退出
    try:
        stale = os.path.join(HERE, STOP_FILE)
        if os.path.exists(stale):
            os.remove(stale)
    except Exception:
        pass

    runner = Runner(rule, logger)
    try:
        if mode == MODE_ONCE:
            return runner.run_once()
        if mode == MODE_TRAY:
            return run_tray(runner)
        # 无托盘持续监控：Ctrl+C 或 STOP 文件退出
        try:
            return runner.run_loop()
        except KeyboardInterrupt:
            runner.request_stop()
            print("已停止监控。", flush=True)
            return EXIT_OK
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
