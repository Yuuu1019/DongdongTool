"""
关于页（AboutPage）中英文切换回归测试 —— 第 42 轮。

验证「全界面中英文切换」框架在关于页落地：
- 默认中文；切到 English 后，已打开页面通过 register_listener 即时重翻；
- 先切英文再打开页面，也直接是英文；切回中文也能复原。

全程 offscreen 实例化真实页面，验证用户可感知的界面文字；不触碰任何系统设置。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.pages.about_page as ab_mod  # noqa: E402


class TestAboutPageI18n(unittest.TestCase):
    """关于页静态文案中英文切换。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        reset_for_test()

    def _page(self):
        return ab_mod.AboutPage()

    def _all_text(self, page):
        return " || ".join(lbl.text() for lbl in page.findChildren(QLabel))

    def test_default_chinese_text(self):
        page = self._page()
        self.assertIn("关于", page._title_label.text())
        self.assertIn("咚咚游戏助手", page.name1.text())
        self.assertIn("版本", page.ver.text())
        self.assertIn("作者", page.author.text())
        # 英文品牌名与 GitHub 链接保持存在
        all_text = self._all_text(page)
        self.assertIn("Dongdong Game Assistant", all_text)
        self.assertIn("github.com/Yuuu1019", all_text)

    def test_switch_to_english_retranslates(self):
        page = self._page()
        ok = set_language("en")
        self.assertTrue(ok)
        self.assertIn("About", page._title_label.text())
        self.assertNotIn("关于", page._title_label.text())
        self.assertIn("Dongdong Game Assistant", page.name1.text())
        self.assertNotIn("咚咚游戏助手", page.name1.text())
        self.assertIn("Version", page.ver.text())
        self.assertIn("Author", page.author.text())
        self.assertNotIn("版本", page.ver.text())
        self.assertNotIn("作者", page.author.text())
        # 品牌名与链接不被翻译
        all_text = self._all_text(page)
        self.assertIn("Dongdong Game Assistant", all_text)
        self.assertIn("github.com/Yuuu1019", all_text)

    def test_create_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertIn("About", page._title_label.text())
        self.assertIn("Dongdong Game Assistant", page.name1.text())
        self.assertIn("Version", page.ver.text())
        self.assertIn("Author", page.author.text())

    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertIn("About", page._title_label.text())
        set_language("zh")
        self.assertIn("关于", page._title_label.text())
        self.assertIn("咚咚游戏助手", page.name1.text())
        self.assertIn("版本", page.ver.text())

    def test_github_link_untranslated(self):
        page = self._page()
        self.assertIn("github.com/Yuuu1019", self._all_text(page))
        set_language("en")
        self.assertIn("github.com/Yuuu1019", self._all_text(page))


if __name__ == "__main__":
    unittest.main()
