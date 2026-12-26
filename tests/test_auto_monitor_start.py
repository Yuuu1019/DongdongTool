"""「启动后自动启用监控」的接线测试。

覆盖 AutomationPage.start_monitoring（幂等）与 MainWindow.auto_start_monitoring
（读配置 → 调页面 → 异常不外泄）。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)

from core.config import Config  # noqa: E402
from core.profile import ProfileManager  # noqa: E402


class TestAutomationPageStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def test_start_monitoring_is_idempotent(self):
        from ui.pages.automation_page import AutomationPage
        page = AutomationPage()
        self.addCleanup(page.deleteLater)
        with mock.patch.object(page, "_on_start_monitor") as start:
            self.assertTrue(page.start_monitoring())
            start.assert_called_once()
            page._monitoring = True
            self.assertFalse(page.start_monitoring(), "已经在跑就别重复启动")
            self.assertEqual(start.call_count, 1)


class TestMainWindowAutoStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")
        ProfileManager.create("默认档案")
        from ui.main_window import MainWindow
        self.win = MainWindow()
        self.addCleanup(self.win.deleteLater)

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def test_disabled_by_default(self):
        Config.set("auto_start_monitor", False)
        self.assertFalse(self.win.auto_start_monitoring())

    def test_enabled_calls_page(self):
        Config.set("auto_start_monitor", True)
        page = self.win.pages["automation"]
        with mock.patch.object(page, "start_monitoring", return_value=True) as start:
            self.assertTrue(self.win.auto_start_monitoring())
        start.assert_called_once()

    def test_already_monitoring_skips(self):
        Config.set("auto_start_monitor", True)
        page = self.win.pages["automation"]
        page._monitoring = True
        with mock.patch.object(page, "start_monitoring") as start:
            self.assertFalse(self.win.auto_start_monitoring())
        start.assert_not_called()

    def test_exception_does_not_escape(self):
        Config.set("auto_start_monitor", True)
        page = self.win.pages["automation"]
        with mock.patch.object(page, "start_monitoring",
                               side_effect=RuntimeError("boom")):
            self.assertFalse(self.win.auto_start_monitoring())
