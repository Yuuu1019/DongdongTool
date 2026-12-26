"""
日志系统：每天一个文件，自动创建目录
"""

import os
import subprocess
import sys
from pathlib import Path
from datetime import datetime
# ★ 第 148 轮：Qt 只是日志的「通知通道」，不是日志本身。
#   plus 壳（WebView2）不打包 PySide6，这里一 import 就会连锁失败
#   （core.profile → snapshot → logger → PySide6），桥接直接报 ModuleNotFoundError。
#   所以做成软依赖：有 Qt 就用信号（lite 行为不变），没有就用纯 Python 订阅表。
try:
    from PySide6.QtCore import QObject, Signal
    _QT_SIGNAL = True
except Exception:                                  # noqa: BLE001 - 无 Qt 环境
    QObject = object
    Signal = None
    _QT_SIGNAL = False


class _PlainSignal:
    """没有 Qt 时的替代品：接口与 Signal 的 connect/emit 对齐。"""

    def __init__(self):
        self._subs = []

    def connect(self, slot):
        if slot not in self._subs:
            self._subs.append(slot)

    def disconnect(self, slot=None):
        if slot is None:
            self._subs.clear()
        elif slot in self._subs:
            self._subs.remove(slot)

    def emit(self, value):
        for slot in list(self._subs):
            try:
                slot(value)
            except Exception:                      # noqa: BLE001 - 订阅者异常不该拖垮写日志
                pass


class _Logger(QObject):
    log_added = Signal(str) if _QT_SIGNAL else None   # 新日志写入时发信号（UI 用）

    def __init__(self):
        super().__init__()
        if not _QT_SIGNAL:
            self.log_added = _PlainSignal()
        self._log_dir = None
        self._current_file = None
        self._current_date = None

    def init(self):
        """初始化日志目录。

        ★ 第 67 轮：日志跟配置放同一个数据目录（默认 %APPDATA%\\DongyuTool），
        不再在 exe 旁边建 logs\\。便携模式（exe 旁有 config.json）时仍然就地写。
        """
        try:
            from core.config import resolve_data_dir
            base = Path(resolve_data_dir())
        except Exception:                          # noqa: BLE001 - 兜底不阻断启动
            base = None
        if base is not None and os.access(base, os.W_OK):
            self._log_dir = base / "logs"
        else:
            appdata = Path(os.environ.get("APPDATA", Path.home()))
            self._log_dir = appdata / "DongyuTool" / "logs"

        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._update_file()

    def _update_file(self):
        if self._log_dir is None:
            return   # 未初始化（如测试环境），只发信号不写文件
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self._current_date:
            self._current_date = today
            self._current_file = self._log_dir / f"{today}.log"

    def _write(self, level: str, message: str):
        self._update_file()
        if self._current_file is None:
            # 日志未初始化：不写文件，仍发信号给 UI
            self.log_added.emit(f"[{level}] {message}")
            return
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{level}] {message}\n"
        try:
            with open(self._current_file, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception as e:
            print(f"日志写入失败：{e}")
        try:
            self.log_added.emit(line.rstrip())
        except Exception:
            pass

    def info(self, msg):
        self._write("INFO", msg)

    def warn(self, msg):
        self._write("WARN", msg)

    def error(self, msg):
        self._write("ERROR", msg)

    @property
    def log_dir(self):
        return str(self._log_dir) if self._log_dir else ""

    @property
    def current_file(self):
        return str(self._current_file) if self._current_file else ""

    def read_today(self):
        """读取今天的日志内容"""
        self._update_file()
        if self._current_file and self._current_file.exists():
            try:
                with open(self._current_file, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception:
                return ""
        return ""

    def open_folder(self):
        """在资源管理器中打开日志文件夹"""
        if self._log_dir and self._log_dir.exists():
            subprocess.Popen(["explorer", str(self._log_dir)])


Logger = _Logger()