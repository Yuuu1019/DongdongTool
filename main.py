"""
咚咚游戏助手 - Python 版
入口
"""

import sys
import os
import ctypes
import signal

# ★ 启动计时（只写日志）：T0 取在模块最早处
from core import boot_trace as _bt
_bt.mark("模块开始")

# ★ 显示器看门狗子进程：不加载 Qt，干完活直接退。
#   判断必须放在 import PySide6 之前，否则子进程会白白拉起整个 GUI 栈。
if "--monitor-watchdog" in sys.argv:
    from core.monitor_watchdog import run_watchdog_cli
    sys.exit(run_watchdog_cli(sys.argv))

# ★ 极早启动画面：只依赖 ctypes，不加载 Qt。
#   启动最慢的是「解包 + 导入 PySide6 + 构建主界面」，这段空窗期最容易让人
#   以为没点上、于是连点好几下。这里在 PySide6 导入之前就把画面放上屏。
def _will_relaunch_as_admin():
    """这一次启动会不会马上提权重启？

    会的话就不能先显示启动画面：UAC 拉起新进程后旧进程退出，画面会
    「消失一秒再出现」。这种情况让 UAC 自己当第一反馈，提权后的进程
    再显示画面。
    """
    if os.environ.get("DONGYU_NO_ELEVATE") == "1" or "--no-autoelevate" in sys.argv:
        return False
    if "tests" in sys.modules or "unittest" in sys.modules:
        return False
    try:
        from core.config import Config
        # 主题/语言在更早处已经 require 过配置（提权判断），这里只补一次「没初始化」的情况，
        # 绝不再重载：重载会把前面已经读到内存里的设置（以及刚写入的主题）冲回默认。
        Config.ensure_init()
        if not bool(Config.get("always_admin", True)):
            return False
        from core.elevate import is_admin
        return not is_admin()
    except Exception:                          # noqa: BLE001
        return False


_EARLY_SPLASH = None
_SPLASH_SHOWN_AT = None
if (__name__ == "__main__" and os.environ.get("DONGYU_NO_SPLASH") != "1"
        and not _will_relaunch_as_admin()):
    try:
        from core.pre_qt_splash import show_early_splash
        import time as _time
        _t_splash = _time.perf_counter()
        _EARLY_SPLASH = show_early_splash()
        if _EARLY_SPLASH is not None:
            _SPLASH_SHOWN_AT = _t_splash
    except Exception:                          # noqa: BLE001 - 绝不阻断启动
        _EARLY_SPLASH = None


_ACTIVE_SPLASH = None

#: 计划任务 / 启动项带过来的参数：开机自启时只进托盘，不弹主界面
_AUTOSTART = "--autostart" in sys.argv

#: 事件派发定时器（必须保留引用，否则被回收后队列没人排空）
_EVENT_PUMP = None


def _stage(text, percent):
    """阶段文案/进度：早期画面原地画进度条，Qt 画面走原接口。"""
    if _ACTIVE_SPLASH is None:
        return
    if hasattr(_ACTIVE_SPLASH, "set_progress"):
        _ACTIVE_SPLASH.set_progress(percent)
    else:
        _ACTIVE_SPLASH.set_stage(text, percent)


#: 卡片最短显示时长（毫秒）。机器太快时卡片会一闪而过，用户以为「没出卡片」。
SPLASH_MIN_MS = 900


def _splash_min_ms():
    raw = os.environ.get("DONGYU_SPLASH_MIN_MS")
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return SPLASH_MIN_MS


def _schedule_splash_close():
    """按最短显示时长安排关闭；窗口好了也不能立刻撤卡片。

    remaining = 900 - 已显示时长，用 QTimer.singleShot 延后，绝不直接 close。
    """
    global _SPLASH_SHOWN_AT
    if _EARLY_SPLASH is None:
        return
    import time as _time
    shown_at = _SPLASH_SHOWN_AT or _time.perf_counter()
    elapsed = (_time.perf_counter() - shown_at) * 1000
    remaining = int(max(0, _splash_min_ms() - elapsed))
    Logger.info(f"启动卡片：已显示 {elapsed:.0f} ms，再等 {remaining} ms 关闭")
    if remaining <= 0:
        _close_early_splash()
        return
    QTimer.singleShot(remaining, _close_early_splash)


def _close_early_splash():
    global _EARLY_SPLASH, _SPLASH_SHOWN_AT
    if _EARLY_SPLASH is not None:
        try:
            _EARLY_SPLASH.close()
        except Exception:                      # noqa: BLE001
            pass
        _EARLY_SPLASH = None


def _ensure_early_splash():
    """补上启动卡片。

    ★ 模块顶部会跳过卡片（预判「马上要提权重启，卡片会闪一下」）。但提权可能
      没成：用户点了 UAC 的「否」、系统策略拦住 ShellExecuteW、或 shell 返回
      <=32。这时当前进程会继续往下跑，而顶部已经决定不显示卡片 —— 别人的机器
      上就出现「启动没有那个带 logo 的卡片」，开发机上（本来就管理员）反而正常。
      这里在提权尝试之后再补一次，保证只要还在跑就一定有卡片。
    """
    global _EARLY_SPLASH, _SPLASH_SHOWN_AT
    if _EARLY_SPLASH is not None:
        return
    if os.environ.get("DONGYU_NO_SPLASH") == "1":
        return
    try:
        from core.pre_qt_splash import show_early_splash
        import time as _time
        _t = _time.perf_counter()
        _EARLY_SPLASH = show_early_splash()
        if _EARLY_SPLASH is not None:
            _SPLASH_SHOWN_AT = _t
            Logger.info("启动卡片：提权未发生，已在主流程补显示")
    except Exception as e:                     # noqa: BLE001 - 卡片失败不阻断启动
        Logger.warn(f"补显示启动卡片失败：{e}")
        _EARLY_SPLASH = None


from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtGui import QFont
from PySide6.QtCore import QTimer
_bt.mark("import PySide6 完成")

from core.app_icon import load_app_icon, set_app_user_model_id
from PySide6.QtCore import QLockFile, QDir, QTimer, qInstallMessageHandler, QtMsgType

from core.config import Config
from core.logger import Logger
from core.snapshot import SnapshotStore
from core.tools import load_record

LOCK_PATH = QDir.tempPath() + "/dongyu_tool_single.lock"

# ★ 中文 Windows 控制台默认 GBK，print 输出 ✓/●/「」等符号会崩溃，
#   统一改用 UTF-8（控制台显示乱码也比崩溃好）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def ensure_admin():
    if is_admin():
        return True

    # 带上「别再自动提权」标记：极端情况下 IsUserAnAdmin 判定异常也不会来回踢皮球
    flag = "--no-autoelevate"
    if getattr(sys, 'frozen', False):
        exe = sys.executable
        params = flag
    else:
        exe_dir = os.path.dirname(sys.executable)
        pythonw = os.path.join(exe_dir, "pythonw.exe")
        if not os.path.exists(pythonw):
            pythonw = sys.executable
        exe = pythonw
        params = f'"{os.path.abspath(sys.argv[0])}" {flag}'

    try:
        # ShellExecuteW 返回值 > 32 表示已成功发起提权（UAC 通过 / 已管理员）；
        # <= 32 表示失败（如用户取消 UAC、无权限），此时不要退出，
        # 放行非管理员运行，让用户在界面里看到「需要管理员权限」的明确提示，
        # 而不是程序直接消失。
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, None, 1
        )
        if ret > 32:
            sys.exit(0)
        print(f"提权未成功（ShellExecuteW 返回 {ret}），将以普通权限运行；"
              f"需要管理员的功能会提示权限不足。")
    except Exception as e:
        print(f"提权失败：{e}，将以普通权限运行。")


def _find_pythonw():
    """定位同版本的无控制台解释器 pythonw.exe（GUI 子系统，双击启动无黑窗）。"""
    candidates = []
    if getattr(sys, "prefix", None):
        candidates.append(os.path.join(sys.prefix, "pythonw.exe"))
    if getattr(sys, "base_prefix", None):
        candidates.append(os.path.join(sys.base_prefix, "pythonw.exe"))
    candidates.append(os.path.join(os.path.dirname(sys.executable), "pythonw.exe"))
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def _relaunch_with_pythonw():
    """双击 .py（经 py.exe / python.exe 控制台解释器）启动时，改用 pythonw.exe
    重新拉起自身，彻底消除黑窗口。

    ★ 为什么 FreeConsole 不行：控制台属于启动器 py.exe 进程，当前 python 子进程
       FreeConsole 后，py.exe 仍持有控制台窗口，不会消失。
    ★ 用 ShellExecuteW 以「open」启动 pythonw 新进程（GUI 子系统，无控制台），
      随后退出当前控制台进程，控制台随之关闭。
    ★ 仅在「控制台方式启动且未显式要求保留控制台」时触发。本就是 GUI 程序，
      普通启动即无控制台体验最佳；调试需要看日志时设 DONGYU_CONSOLE=1 启动。
    """
    if sys.executable.lower().endswith("pythonw.exe"):
        return  # 已经在无控制台解释器下，无需重拉
    if os.environ.get("DONGYU_CONSOLE") == "1":
        return  # 显式要求保留控制台（调试用）

    pythonw = _find_pythonw()
    if not pythonw:
        return  # 找不到 pythonw 就只能保留当前控制台

    script = os.path.abspath(sys.argv[0])
    params = f'"{script}"'
    for a in sys.argv[1:]:
        params += f' "{a}"'
    try:
        # 0x8000 = SEE_MASK_NO_CONSOLE 不需要；用 "open" + nShowCmd=1(SW_SHOWNORMAL)
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "open", pythonw, params, None, 1
        )
        if ret > 32:
            # 新 GUI 进程已起，退出当前控制台进程 → py.exe 退出 → 黑窗口消失
            sys.exit(0)
    except Exception:
        pass  # 失败就保留当前控制台，不阻断启动


_QT_NOISE_SUBSTRINGS = ("UpdateLayeredWindowIndirect",)


def _qt_message_filter(msg_type, context, message):
    """过滤 Qt 的已知无害噪声警告，避免刷屏（尤其控制台可见时）。

    UpdateLayeredWindowIndirect failed 是 Qt6 对无边框 + WA_TranslucentBackground
    + 阴影窗口在重绘时偶发的告警：脏矩形带负偏移被 Windows 拒掉，无害、下一帧自愈，
    但会在控制台里成片刷出，误导用户以为程序出错。其余 Qt 消息照常落到 stderr。
    """
    if any(s in message for s in _QT_NOISE_SUBSTRINGS):
        return
    try:
        sys.stderr.write(f"[Qt] {message}\n")
    except Exception:
        pass


def load_stylesheet():
    """读取 QSS 并注入 ui/theme.py 的设计令牌（$TOKEN 占位符）。

    ★ 不要在 QSS 里写死颜色/圆角：改 ui/theme.py 一处，全站生效。
    """
    qss_path = os.path.join(os.path.dirname(__file__), "styles.qss")
    if os.path.exists(qss_path):
        try:
            from ui import theme as _theme
            # 走 reload_stylesheet：除 styles.qss 令牌注入外，还追加玻璃档位覆盖片段
            return _theme.reload_stylesheet(use_cache=False)
        except Exception as e:  # noqa: BLE001
            print(f"样式表加载失败（将使用默认外观）：{e}")
    return ""


def _lock_holder_pid():
    """单实例锁文件的第一行是持有者 PID"""
    try:
        with open(LOCK_PATH, "r", encoding="utf-8") as f:
            first = f.readline().strip()
        return int(first) if first.isdigit() else None
    except Exception:
        return None


def _is_python_process(pid):
    """确认该 PID 确实是 Python 进程，避免 PID 被别的程序复用后误杀"""
    try:
        import psutil
        return "python" in psutil.Process(pid).name().lower()
    except Exception:
        return False


def acquire_single_instance_lock():
    """获取单实例锁。

    已有实例在运行时，说明情况并允许用户结束残留进程——
    上次如果没有正常退出（托盘图标不可见时窗口一关就找不回来），
    进程会一直占着锁，导致之后每次启动都只能看到「已经在运行」。
    """
    # ★ 第 151 轮：跨 flavor 单实例——lite 与 plus 共用一个命名互斥体。
    #   QLockFile 只在本壳内有效，plus 不打包 Qt，两壳必须靠内核对象互斥。
    if os.environ.get("DONGYU_MULTI_INSTANCE") == "1":
        # 测量专用：跳过 QLockFile（互斥体那边同样被环境变量放行）
        lock = QLockFile(LOCK_PATH)
        lock.setStaleLockTime(0)
        lock.tryLock(100)
        return lock

    try:
        from core.single_instance import acquire as _acquire_mutex
        if not _acquire_mutex():
            box = QMessageBox()
            box.setWindowTitle("咚咚游戏助手")
            box.setIcon(QMessageBox.Warning)
            box.setText("检测到「咚咚游戏助手」已经在运行。")
            box.setInformativeText(
                "可能是轻量版，也可能是美化版（同一时间只允许开一个）。\n"
                "请先关闭已在运行的那个窗口，再重新启动。")
            box.setStandardButtons(QMessageBox.Ok)
            box.exec()
            return None
    except Exception:                          # noqa: BLE001 - 锁失败不阻断启动
        pass

    lock = QLockFile(LOCK_PATH)
    lock.setStaleLockTime(0)   # 进程已退出的残留锁文件不阻止下次启动
    if lock.tryLock(100):
        return lock

    pid = _lock_holder_pid()
    box = QMessageBox()
    box.setWindowTitle("咚咚游戏助手")
    box.setIcon(QMessageBox.Warning)
    box.setText("检测到「咚咚游戏助手」已经在运行。")
    info = ("如果上次没有正常退出、托盘图标又不可见，进程可能还留在后台，"
            "结果是窗口打不开也退不掉。")
    if is_admin():
        # 用户「明明以管理员启动却没有权限」的另一种成因：真正干活的还是
        # 之前那个普通权限进程，这次提权启动被单实例锁挡在外面了。
        info += ("\n\n注意：这次启动带管理员权限，但已在运行的那个实例可能没有。"
                 "需要管理员操作（如关闭显示器）时，先结束旧实例再继续启动。")
    if pid:
        info += f"\n\n占用进程 PID：{pid}"
    box.setInformativeText(info)

    btn_kill = None
    if pid and _is_python_process(pid):
        btn_kill = box.addButton("结束该进程并继续启动",
                                 QMessageBox.DestructiveRole)
    btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(btn_cancel)
    box.exec()

    if btn_kill is None or box.clickedButton() is not btn_kill:
        return None

    # 只结束锁文件里记录、且确认是 Python 的进程
    try:
        import psutil
        proc = psutil.Process(pid)
        proc.terminate()
        proc.wait(timeout=5)
    except Exception as e:
        QMessageBox.warning(
            None, "咚咚游戏助手",
            f"结束进程失败：{e}\n请在任务管理器里手动结束 PID {pid}。"
        )
        return None

    return lock if lock.tryLock(2000) else None


def install_sigint_handler(window):
    """让控制台 Ctrl+C 走正常退出流程。

    PySide6 只会打印槽函数里的异常、进程继续留在后台（表现为窗口隐藏、
    进程占着单实例锁、下次启动只说「已经在运行」）。
    Qt 事件循环跑在 C++ 里，需要一个空定时器定期把控制权还给 Python，
    否则信号处理函数根本不会被调用。
    """
    def _on_sigint(*_args):
        print("\n收到 Ctrl+C，正在退出…")
        window.quit_app()

    signal.signal(signal.SIGINT, _on_sigint)
    pump = QTimer()
    pump.timeout.connect(lambda: None)
    pump.start(200)
    return pump


def _install_qt_translations(app):
    """给 Qt 标准对话框装上中文翻译（找不到就静默跳过，不影响启动）。"""
    try:
        from PySide6.QtCore import QTranslator, QLibraryInfo
        translator = QTranslator(app)
        dirs = []
        base = getattr(sys, "_MEIPASS", "")
        if base:
            dirs.append(os.path.join(base, "translations"))
        dirs.append(QLibraryInfo.path(QLibraryInfo.TranslationsPath))
        for d in dirs:
            if translator.load("qtbase_zh_CN", d):
                app.installTranslator(translator)
                app._zh_translator = translator     # 防 GC 后翻译失效
                return True
    except Exception:                              # noqa: BLE001
        pass
    return False


def _start_splash():
    """尽早显示启动画面。

    环境变量 DONGYU_NO_SPLASH=1 时跳过（离屏测试 / 排查启动问题时用）。
    创建失败一律返回 None，绝不让"动画"挡住程序启动。
    """
    if os.environ.get("DONGYU_NO_SPLASH") == "1":
        return None
    from ui.splash import create_splash
    return create_splash()


def _auto_elevate_if_needed():
    """按配置自动以管理员身份重启（默认开启）。

    ★ 第 92 轮：用户要「启动就是管理员」。Windows 不允许普通进程静默提权，
      所以手动启动时只能弹一次 UAC（点「是」）；通过计划任务自启则本来就带
      最高权限，不弹。设置里可以关掉这个行为。
      --monitor-watchdog 子进程、测试进程、显式 DONGYU_NO_ELEVATE=1 一律跳过，
      避免递归提权。
    """
    if os.environ.get("DONGYU_NO_ELEVATE") == "1":
        return
    if "--monitor-watchdog" in sys.argv:
        return
    if "--no-autoelevate" in sys.argv:
        return
    if "tests" in sys.modules or "unittest" in sys.modules:
        return
    try:
        Config.init()
        want = bool(Config.get("always_admin", True))
    except Exception:                              # noqa: BLE001 - 读不到就按默认开
        want = True
    if want and not is_admin():
        ensure_admin()


def main():
    # ★ 第 70 轮：先装崩溃兜底，再干别的。
    #   --windowed 打包后没有控制台，未捕获异常默认往 stderr 一丢了事，
    #   用户看到的就是「双击没反应 / 用着用着突然没了」，日志里还一片空白。
    from core import crash_guard
    crash_guard.install()

    # ★ 过滤 Qt 已知无害噪声（叠加层窗口重绘告警），避免刷屏/误导
    qInstallMessageHandler(_qt_message_filter)

    # ★ 双击 .py 经 py.exe 启动时，改用 pythonw.exe（GUI 子系统）重拉自身，
    #   彻底消除黑窗口（控制台属于 py.exe，FreeConsole 摘不掉）。
    _relaunch_with_pythonw()

    # ★ 默认以管理员身份启动（设置里可关）。提前到单实例锁之前：
    #   否则提权启动会被旧的普通权限实例挡在锁外面。
    _auto_elevate_if_needed()
    # ★ 提权如果成功，当前进程已经 sys.exit 了；能走到这里说明没重启，
    #   把顶部跳过的启动卡片补上，避免「别人的电脑启动没有卡片」。
    _ensure_early_splash()

    # ★ 不强制整程序提权：以管理员（高 IL）运行会被 UIPI 拦截资源管理器
    #   向本窗口投递的 OLE 文件拖放（拖 .icc 进窗口会完全没反应）。需要管理员
    #   的功能（监视器一键全开/全关）已在 core.monitor 内改为「按下时按需
    #   runas 提权」单次执行。普通权限启动即可让拖放与监视器都能用。
    #   （若用户手动右键以管理员运行，拖放仍可能受 UIPI 限制，属预期权衡。）

    # ★ 必须在创建 QApplication 之前设置 Windows 应用身份，
    #   否则 python main.py 的窗口会被归入 python.exe 分组、显示 Python 图标
    set_app_user_model_id()

    app = QApplication(sys.argv)
    _bt.mark("QApplication 创建完成")

    # ★ 第 149 轮：core 的 worker 只往队列放事件，由这里用 Qt 定时器在主线程排空。
    #   顺便把 lite 的 UI 实现注入 core：core 不再 import ui（plus 不打包 Qt）。
    global _EVENT_PUMP
    try:
        from core.workers import install_qt_dispatcher
        _EVENT_PUMP = install_qt_dispatcher(30)

        from core import notifier as _notifier
        from ui.notify import read_time as _read_time
        from ui.toast import Toast as _Toast
        _notifier.set_toast_class(_Toast)
        _notifier.set_duration_reader(_read_time)
    except Exception as e:                     # noqa: BLE001 - 注入失败不阻断启动
        Logger.warn(f"事件派发/通知注入失败：{e}")

    # ★ 全局滚轮守卫：鼠标划过下拉框时滚轮改值，是最容易被投诉的交互 bug
    try:
        from ui.widgets import install_wheel_guard, install_fast_tooltips
        install_wheel_guard(app)
        # tooltip 默认延迟 700ms，用户会觉得「放上去没反应」，压到 0
        install_fast_tooltips(app)
    except Exception:                                  # noqa: BLE001
        pass
    crash_guard.install(app)      # 补上 app，让兜底能弹窗而不是只写日志
    # ★ 第 96 轮：加载 Qt 自带中文翻译。否则 QMessageBox / QInputDialog 这类
    #   标准对话框的按钮是「OK / Cancel」，用户明确要求全中文。
    #   打包后从 _MEIPASS/translations 读（构建时显式收 qtbase_zh_CN.qm）。
    _install_qt_translations(app)
    _ui_font = QFont("Microsoft YaHei UI", 10)
    # 第 195 轮：全局抗锯齿——字体走 PreferDefaultHinting 之外的高质量渲染，
    # 配合自绘圆角 QPainter.Antialiasing，消除硬边与毛刺。
    _ui_font.setStyleStrategy(QFont.PreferAntialias)
    app.setFont(_ui_font)
    # 第 195 轮：建任何控件前回填主题（TOKENS 必须先切到保存色，
    # 否则 load_stylesheet() 用默认色渲染后再切会出现闪一下的旧色）。
    try:
        # ★ 先确保配置已加载：自动提权重启的那条路径（argv 带 --no-autoelevate）
        #   会在模块顶部跳过 _will_relaunch_as_admin()，那里是唯一提前 init 的地方。
        #   少了这一步，Config.get("theme") 只能拿到默认值 —— 表现就是「换主题下次
        #   启动又变回流光」，而设置页（构造时配置早已 init）却显示用户选的那套。
        Config.ensure_init()
        from ui import theme as _theme
        _saved_theme = str(Config.get("theme", _theme.DEFAULT_THEME) or _theme.DEFAULT_THEME)
        if _saved_theme in _theme.THEMES:
            _theme.apply_theme(_saved_theme)
        else:
            _theme.apply_theme(_theme.DEFAULT_THEME)
    except Exception:  # noqa: BLE001 —— 主题回填失败退回默认，不能挡住启动
        pass
    app.setStyleSheet(load_stylesheet())
    app.setWindowIcon(load_app_icon())

    app.setQuitOnLastWindowClosed(False)

    # ★ 启动画面：在干重活之前先出来，避免用户看着空白界面发呆。
    #   · 极早画面由 core/pre_qt_splash.py 在 import PySide6 **之前** 显示
    #     （原生分层窗口，逐像素透明），进度条由 set_progress() 原地改 DIB 像素，
    #     没有窗口交接，所以不会闪；
    #   · 正常路径不再创建 Qt 启动画面，构建也不使用 --splash
    #     （Tk 的 -transparentcolor 会留品红/黑边，HANDOFF §5.4 已禁）；
    #   · 只有极早画面不可用时，才由 _start_splash() 兜底建一张 Qt 画面。
    #   全程只有一张卡片。
    global _ACTIVE_SPLASH
    splash = None if _EARLY_SPLASH is not None else _start_splash()
    _ACTIVE_SPLASH = _EARLY_SPLASH if _EARLY_SPLASH is not None else splash
    try:
        _stage("检查是否已在运行…", 10)
        lock = acquire_single_instance_lock()
        if lock is None:
            if splash is not None:
                splash.finish()
            _close_early_splash()
            sys.exit(0)

        _stage("读取配置与日志", 26)
        Logger.init()
        Logger.info("========== 咚咚游戏助手 启动 ==========")
        # 卡片在 Logger 之前就可能失败，那时只能落临时文件，这里补进正式日志
        try:
            from core import pre_qt_splash as _pqs
            _pqs.flush_pending_errors()
        except Exception:                      # noqa: BLE001
            pass

        Config.init()

        # ★ 第 70 轮：首次运行没有任何档案 → 建一个默认档案。
        #   否则界面上档案下拉是空的、动作列表也是空的，用户会以为程序坏了。
        try:
            if not Config.get("profiles"):
                from core.profile import ProfileManager
                ProfileManager.create("默认档案")
                Logger.info("首次运行：已创建默认档案")
        except Exception as e:                     # noqa: BLE001 - 不阻断启动
            Logger.warn(f"创建默认档案失败：{e}")

        # ★ 环境自检：只读、只记日志。用户报「别人的机器上不行」时，
        #   日志里这一行就能看出是缺 PowerShell、只读目录还是没显示器。
        try:
            from core import selfcheck
            selfcheck.run()
        except Exception as e:                     # noqa: BLE001
            Logger.warn(f"环境自检失败：{e}")

        # ★ 第 92 轮：按用户要求移除了「启动时自动恢复上次被禁用的显示器」。
        #   现在禁用就是禁用，重启后也保持禁用，直到用户自己启用。
        #   （monitor_watchdog.recover_on_startup 保留但不再调用。）
        # ★ 读取本软件此前记录的关机计划（只读取、只写内存，绝不安排/取消系统计划）
        _stage("载入本机记录", 40)
        load_record()

        # ★ 恢复状态：软件崩溃/异常退出后，下次启动提示恢复未还原的系统设置
        _stage("检查待恢复的系统设置", 52)
        SnapshotStore.init(
            path_override=Config.config_dir() / "restore_state.json"
        )

        # ★ 一次性迁移：旧版「工具 → 电源计划」把用户的手动切换误记成待恢复
        #   快照。留着的话每次启动都弹恢复提示，点「恢复」还会把刚选的计划退回
        #   原样 —— 用户看到的就是「电源计划重启后失效」。手动选择是长期设置，
        #   不是临时改动，这批历史快照整体丢弃（只丢一次，记配置标记）。
        try:
            if not Config.get("power_snapshot_cleanup_v1", False):
                dropped = SnapshotStore.drop_kind("power")
                Config.set("power_snapshot_cleanup_v1", True)
                Config.save()
                if dropped:
                    Logger.info(f"已清理旧版误记的电源计划快照：{dropped} 条")
        except Exception as e:                     # noqa: BLE001 - 不阻断启动
            Logger.warn(f"清理旧电源快照失败：{e}")

        # ★ 启动恢复提示由「全局设置 → 系统恢复」控制：
        #   关掉后不再打扰，快照保留，用户可在设置页点「立即检查」手动处理
        restore_prompt = bool(
            SnapshotStore.has_pending() and Config.get("restore_prompt", True)
            and not _AUTOSTART          # 开机自启不弹模态框，别一开机就怼脸
        )
        if SnapshotStore.has_pending() and not restore_prompt:
            Logger.info("存在待恢复的系统设置，但启动提示已关闭")

        _stage("创建主界面（含 6 个页面）", 78)
        # ★ 延迟导入：MainWindow 会连带加载 6 个页面模块，放在 QApplication 与
        #   启动画面之后，可避免"黑屏"时间里就提前加载这些重型模块，
        #   让启动画面更早出现、加载进度真正可见。
        from ui.main_window import MainWindow
        _bt.mark("MainWindow 构造开始")
        window = MainWindow()
        _bt.mark("MainWindow 构造结束")
        _stage("准备显示窗口", 96)
        if _AUTOSTART:
            # ★ 开机自启：只驻留托盘，绝不出窗口。
            #   用户开机是来用别的软件的，不是来看这个界面的。
            Logger.info("自启动模式：不显示主窗口，仅驻留托盘")
            _schedule_splash_close()
            if splash is not None:
                splash.finish()
                splash = None
        else:
            window.show()
            _bt.mark("主窗口 show 完成")
            if splash is not None:
                splash.finish()
                splash = None
            # 主窗口显示并**真正画出一帧**后，才撤掉启动卡片。
            # 只 processEvents 一次在慢机器上不够：界面还没画出来就撤卡片，
            # 中间会空一下（用户看到「卡片消失 → 半秒后才出现窗口」）。
            if _EARLY_SPLASH is not None:
                window.repaint()
                QApplication.processEvents()
                _bt.mark("首次 processEvents 完成")
                _bt.dump()
                # ★ 首帧之后再补动作列表/配置卡：窗口先可见，重型控件随后到
                try:
                    QTimer.singleShot(
                        0, window.pages["automation"]._ensure_deferred)
                except Exception:              # noqa: BLE001
                    pass
                QApplication.processEvents()
                _schedule_splash_close()
        _ACTIVE_SPLASH = None

        # ★ 第 76 轮：自启动项若指向旧路径（用户挪过 exe）自动修正；
        #   再按全局设置决定是否自动开始监控（延迟 800ms，等界面就绪）
        try:
            from core import autostart as _autostart
            changed, fix_msg = _autostart.repair_if_needed()
            if changed:
                Logger.info(fix_msg)
        except Exception as e:  # noqa: BLE001
            Logger.warn(f"自启动项检查失败：{e}")
        # ★ 恢复提示放在主窗口显示之后再弹：窗口先出来，模态框背后有界面，
        #   不会像「启动就怼一个窗」那样突兀；关闭提示的用户这里直接跳过。
        #   弹了恢复框就先让用户处理完再自动监控 —— 否则监控在模态框背后
        #   开始改分辨率/电源，用户还没决定恢复哪几项，画面先变了。
        def _start_monitor():
            if window.auto_start_monitoring() and _AUTOSTART:
                # 自启+自动监控：右下角告诉用户一声，证明它在工作
                try:
                    from core.notifier import Notifier
                    from core.i18n import _ as _tr
                    Notifier.notify(_tr("tray.monitor_started"),
                                    title=_tr("app.title"), icon="✓")
                except Exception as e:             # noqa: BLE001 - 提示失败不影响监控
                    Logger.warn(f"自启监控提示失败：{e}")

        if restore_prompt:
            def _restore_then_monitor():
                try:
                    _offer_pending_restore()
                finally:
                    _start_monitor()
            QTimer.singleShot(400, _restore_then_monitor)
        else:
            QTimer.singleShot(800, _start_monitor)

        # ★ 第 143 轮：清理历史 _MEI 解包残留。
        #   onefile 每次启动解包 ~110MB，被强杀 / 崩溃 / 杀软锁句柄就删不掉，
        #   实测积了 50 多份、6GB。这里后台线程延迟 3 秒扫一遍旧目录，
        #   只删「本程序标记齐全 + 超过 6 小时 + 不是当前实例」的那些。
        try:
            from core.temp_cleanup import schedule_cleanup
            schedule_cleanup()
        except Exception as e:                     # noqa: BLE001 - 清理失败不影响启动
            Logger.warn(f"解包残留清理未启动：{e}")

        # ★ 系统时间同步：首屏已画出之后再排，延迟 5 秒，后台线程执行。
        #   受 time_sync_auto 控制（默认开）；失败只写日志，不弹窗不阻塞。
        #   提权重启会重新走一遍 main()，但那是新进程，本模块的「只排一次」
        #   标记天然是空的 —— 每个进程各同步一次，符合预期。
        try:
            from core import time_sync as _time_sync
            _time_sync.auto_sync_on_startup(delay=5.0)
        except Exception as e:                     # noqa: BLE001 - 同步失败不影响启动
            Logger.warn(f"启动时间同步未启动：{e}")

        # ★ 控制台 Ctrl+C 也要能正常退出（见 install_sigint_handler）
        _signal_pump = install_sigint_handler(window)

        # ★ 验收用：--quit-after=秒，到点走正常退出路径（app.quit → exec 返回）。
        #   只给启动测量用，正常使用不会带这个参数。
        for _arg in sys.argv:
            if _arg.startswith("--quit-after="):
                try:
                    _sec = float(_arg.split("=", 1)[1])
                except ValueError:
                    _sec = 0
                if _sec > 0:
                    QTimer.singleShot(int(_sec * 1000), app.quit)

        sys.exit(app.exec())
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        # ★ 初始化失败：先关启动画面，再给一份人话说明，不要留一个空窗口
        _close_early_splash()
        if splash is not None:
            splash.fail(f"启动失败：{e}")
        try:
            Logger.error(f"启动失败：{e}")
        except Exception:  # noqa: BLE001
            pass
        import traceback
        traceback.print_exc()
        QMessageBox.critical(
            None, "咚咚游戏助手 启动失败",
            "程序在启动过程中出错了，没能打开主界面。\n\n"
            f"错误信息：{e}\n\n"
            "可以尝试：\n"
            "· 重新启动一次（偶发的文件占用通常重开就好）\n"
            "· 若反复出现，把 logs 目录下当天的日志发给开发者"
        )
        sys.exit(1)


def _report_restore_results(results):
    """统一上报恢复结果：全部成功记日志，有失败弹窗提示。"""
    if not results:
        return
    fails = [f"· {name}：{msg}" for name, ok, msg in results if not ok]
    if fails:
        QMessageBox.warning(
            None, "恢复完成（部分失败）",
            "以下设置恢复失败：\n\n" + "\n".join(fails)
        )
    else:
        Logger.info("启动恢复：全部完成")


def _offer_pending_restore():
    """存在上次未完成的恢复任务时，让用户选择处理方式。

    打开选择性恢复对话框：可只勾选要恢复的具体项（二次确认），
    也可全部恢复 / 放弃 / 稍后处理。兼容旧行为。
    """
    if not SnapshotStore.has_pending():
        return

    from ui.dialogs.recovery_dialog import RecoveryDialog
    dlg = RecoveryDialog()
    code = dlg.exec()

    if code in (RecoveryDialog.RESTORE_SELECTED, RecoveryDialog.RESTORE_ALL):
        _report_restore_results(getattr(dlg, "results", None))
    elif code == RecoveryDialog.DISCARD:
        Logger.info("用户放弃恢复，快照已清除")


if __name__ == "__main__":
    main()
