"""
一键优化页（OptimizePage）中英文切换回归测试 —— 第 43 轮。

验证「全界面中英文切换」框架在一键优化页落地：
- 默认中文；切到 English 后，已打开页面通过 register_listener 即时重翻；
- 先切英文再打开页面，也直接是英文；切回中文也能复原；
- 行内按钮（说明 / 应用 / 恢复 / 开关）随行重建一起重翻。

全程 offscreen 实例化真实页面，验证用户可感知的界面文字；不触碰任何系统设置。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.pages.optimize_page as op_mod  # noqa: E402


class TestOptimizePageI18n(unittest.TestCase):
    """一键优化页静态文案中英文切换。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        reset_for_test()

    def _page(self):
        return op_mod.OptimizePage()

    def _button_texts(self, page):
        return [b.text() for b in page.findChildren(QPushButton)]

    def _row_button_texts(self, page):
        # 只取列表里"当前生效"的行内控件（itemWidget），避开 clear() 残留的
        # 孤立控件（既有 _render 行为，非本轮引入）。
        out = []
        for i in range(page.game_list.count()):
            w = page.game_list.itemWidget(page.game_list.item(i))
            if w is None:
                continue
            out.extend(b.text() for b in w.findChildren(QPushButton))
        return out

    def test_default_chinese_text(self):
        page = self._page()
        self.assertIn("游戏优化", page._title_label.text())
        self.assertIn("只读取设置", page._subtitle_label.text())
        self.assertIn("扫描状态", page.btn_scan.text())
        self.assertIn("应用所选优化", page.btn_optimize.text())
        self.assertIn("恢复所选设置", page.btn_restore.text())
        self.assertIn("● 尚未检测", page.status_label.text())
        self.assertIn("扫描只是看一看", page._hint_label.text())
        # 行内按钮（说明 / 应用 或 开关）存在
        texts = self._button_texts(page)
        self.assertIn("说明", texts)

    def test_switch_to_english_retranslates(self):
        page = self._page()
        ok = set_language("en")
        self.assertTrue(ok)
        self.assertIn("Game Optimization", page._title_label.text())
        self.assertNotIn("游戏优化", page._title_label.text())
        self.assertIn("Read-only scan", page._subtitle_label.text())
        self.assertIn("Scan Status", page.btn_scan.text())
        self.assertIn("Apply Selected", page.btn_optimize.text())
        self.assertIn("Restore Selected", page.btn_restore.text())
        self.assertIn("Not scanned", page.status_label.text())
        self.assertIn("Scan only looks", page._hint_label.text())
        # 行内按钮随行重建一起重翻（只看当前生效的行内控件）
        row_texts = self._row_button_texts(page)
        self.assertIn("Details", row_texts)
        self.assertNotIn("说明", row_texts)

    def test_create_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertIn("Game Optimization", page._title_label.text())
        self.assertIn("Scan Status", page.btn_scan.text())
        self.assertIn("Apply Selected", page.btn_optimize.text())

    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertIn("Game Optimization", page._title_label.text())
        set_language("zh")
        self.assertIn("游戏优化", page._title_label.text())
        self.assertIn("扫描状态", page.btn_scan.text())
        self.assertIn("应用所选优化", page.btn_optimize.text())

    def test_row_buttons_translate(self):
        page = self._page()
        zh = self._row_button_texts(page)
        self.assertIn("说明", zh)
        set_language("en")
        en = self._row_button_texts(page)
        self.assertIn("Details", en)
        self.assertNotIn("说明", en)


if __name__ == "__main__":
    unittest.main()
