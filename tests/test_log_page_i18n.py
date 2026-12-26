"""
日志页（LogPage）中英文切换回归测试 —— 第 41 轮。

验证「全界面中英文切换」框架在日志页落地：
- 默认中文；切到 English 后，已打开页面即时重翻；
- 先切英文再打开页面也直接是英文。

全程 mock：Logger.init()（不碰真实日志文件内容，只验证界面文字）。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.logger import Logger  # noqa: E402
from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.pages.log_page as lp_mod  # noqa: E402


class TestLogPageI18n(unittest.TestCase):
    """日志页静态文案中英文切换。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        reset_for_test()
        set_language("zh")
        Logger.init()

    def tearDown(self):
        reset_for_test()

    def _page(self):
        return lp_mod.LogPage()

    def test_default_chinese_text(self):
        page = self._page()
        self.assertIn("日志", page._title_label.text())
        self.assertIn("刷新", page.btn_refresh.text())
        self.assertIn("打开文件夹", page.btn_open.text())
        self.assertIn("复制全部", page.btn_copy.text())
        self.assertIn("清空今日", page.btn_clear.text())
        self.assertIn("自动刷新", page.cb_auto.text())

    def test_switch_to_english_retranslates(self):
        page = self._page()
        set_language("en")
        self.assertIn("Logs", page._title_label.text())
        self.assertIn("Refresh", page.btn_refresh.text())
        self.assertIn("Open", page.btn_open.text())
        self.assertIn("Copy", page.btn_copy.text())
        self.assertIn("Clear", page.btn_clear.text())
        self.assertIn("Auto", page.cb_auto.text())
        # 中文应已全部消失
        self.assertNotIn("刷新", page.btn_refresh.text())
        self.assertNotIn("日志", page._title_label.text())

    def test_create_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertIn("Logs", page._title_label.text())
        self.assertIn("Refresh", page.btn_refresh.text())

    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertIn("Logs", page._title_label.text())
        set_language("zh")
        self.assertIn("日志", page._title_label.text())
        self.assertIn("刷新", page.btn_refresh.text())


if __name__ == "__main__":
    unittest.main()
