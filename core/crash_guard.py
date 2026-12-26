"""全局崩溃兜底。

**为什么需要**
GUI 程序（`--windowed` 打包后连控制台都没有）一旦出现未捕获异常，
Python 默认把 traceback 打到 stderr —— 而 stderr 在 Windows 上根本没人看得见。
表现就是「双击没反应」「用着用着突然没了」，日志里一片空白。

这里做三件事：
1. `sys.excepthook`：主线程未捕获异常 → 写完整 traceback 到日志 + 弹窗告知；
2. `threading.excepthook`：后台线程（监控线程、看门狗之外的线程）崩了也记下来；
3. Qt 消息里的致命项已经在 main.py 的 qInstallMessageHandler 里处理。

原则：兜底代码自身绝不能抛异常（否则会二次崩溃），全部 try/except 包住。
"""

import sys
import threading
import traceback

_installed = False
_app = None


def _log(text):
    """尽力写日志；日志不可用就退回 stderr，但绝不抛。"""
    try:
        from core.logger import Logger
        Logger.error(text)
        return True
    except Exception:                                  # noqa: BLE001
        try:
            sys.stderr.write(text + "\n")
        except Exception:                              # noqa: BLE001
            pass
        return False


def _notify(title, body, detail_path=""):
    """弹一个不阻塞的提示框；UI 不可用就什么都不做。"""
    if _app is None:
        return
    try:
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle(title)
        box.setText(body)
        if detail_path:
            box.setInformativeText(f"详细信息已写入日志：\n{detail_path}")
        box.setStandardButtons(QMessageBox.Ok)
        box.exec()
    except Exception:                                  # noqa: BLE001
        pass


def _format(exc_type, exc_value, exc_tb):
    return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))


def _main_hook(exc_type, exc_value, exc_tb):
    text = "========== 未捕获异常（主线程）==========\n" + _format(
        exc_type, exc_value, exc_tb)
    _log(text)
    log_dir = ""
    try:
        from core.logger import Logger
        log_dir = Logger.log_dir
    except Exception:                                  # noqa: BLE001
        pass
    _notify(
        "程序遇到错误",
        f"发生了未预期的错误：{exc_type.__name__}: {exc_value}\n\n"
        "界面可能无法继续操作，建议重启本程序。你之前的配置不会丢。",
        log_dir,
    )


def _thread_hook(args):
    if args.exc_type is SystemExit:
        return
    text = (
        "========== 未捕获异常（后台线程 "
        f"{getattr(args.thread, 'name', '?')}）==========\n"
        + _format(args.exc_type, args.exc_value, args.exc_traceback)
    )
    _log(text)


def install(app=None):
    """安装钩子。可以在 QApplication 创建前调用，app 之后再补上用于弹窗。"""
    global _installed, _app
    if app is not None:
        _app = app
    if _installed:
        return
    try:
        sys.excepthook = _main_hook
    except Exception:                                  # noqa: BLE001
        pass
    try:
        threading.excepthook = _thread_hook
    except Exception:                                  # noqa: BLE001
        pass
    _installed = True
