"""
应用退出回归测试：
1. MainWindow 显示后 quit() 必须真正退出（曾因 closeEvent 同步弹 Toast
   吞掉退出标志，导致 quit() 永远不生效）
2. 点 × 应隐藏到托盘而不是退出
"""

import os
import sys
import unittest
from pathlib import Path

# GUI 测试统一用离屏模式，避免真实桌面依赖
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402

from core.logger import Logger  # noqa: E402
from core.config import Config  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402


class TestAppQuit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()
        Config.init()
        # 离屏环境没有托盘服务，临时替换 _setup_tray 跳过托盘。
        # ★ 必须在本类结束后恢复原方法：原先直接改类属性且不还原，
        #   导致之后所有测试里 MainWindow 都不再创建托盘，
        #   test_tray.test_show_failure_keeps_tray_not_ready 与
        #   test_main_window_i18n.test_tray_texts_follow_language 在全量运行时
        #   长期误红（明明单独跑是绿的）。
        cls._orig_setup_tray = MainWindow._setup_tray
        MainWindow._setup_tray = lambda self: None
        cls.addClassCleanup(cls._restore_setup_tray)

    @classmethod
    def _restore_setup_tray(cls):
        MainWindow._setup_tray = cls._orig_setup_tray

    def _make_window(self):
        win = MainWindow()
        win.show()
        return win

    def test_quit_actually_exits(self):
        """回归：MainWindow 显示后 quit() 必须在短时间内退出事件循环"""
        win = self._make_window()
        failed = []

        def on_timeout():
            failed.append("quit() 未在 5 秒内生效")
            QApplication.instance().exit(1)

        QTimer.singleShot(500, self._app.quit)
        QTimer.singleShot(5000, on_timeout)
        self._app.exec()

        self.assertEqual(failed, [], "quit() 被吞掉，事件循环没有退出")
        win.deleteLater()

    def test_close_without_tray_quits_instead_of_hiding(self):
        """回归：没有可用托盘时，点 × 必须真正退出，不能只剩后台进程"""
        win = self._make_window()
        win.close()
        self.assertFalse(win.isVisible(), "关闭后窗口应不可见")
        self.assertTrue(
            win._really_quitting,
            "托盘不可用时不能只隐藏窗口，否则窗口打不开、进程也退不掉",
        )
        QTimer.singleShot(300, self._app.quit)
        self._app.exec()


if __name__ == "__main__":
    unittest.main()
