"""ICC 滤镜页中英文切换回归 —— 全界面 i18n 收尾。

验证：默认中文；切 English 后已打开页面即时重翻（页头/卡片/按钮）；
先切英文再建页也直接英文；切回中文复原；列表行内按钮随 _refresh_library 重翻。

全程 offscreen + mock（icc_library / Config / Logger / QMessageBox），
不读真实色彩配置文件、不应用任何 ICC、不写 HKLM。
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QPushButton, QLabel  # noqa: E402

from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.pages.icc_filter_page as mod  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeConfig:
    data = {}

    @classmethod
    def get(cls, key, default=""):
        return cls.data.get(key, default)

    @classmethod
    def set(cls, key, value):
        cls.data[key] = value

    @classmethod
    def save(cls):
        pass


class _FakeBox:
    @staticmethod
    def information(*a, **k):
        pass

    @staticmethod
    def warning(*a, **k):
        pass


class TestIccFilterPageI18n(unittest.TestCase):
    def setUp(self):
        reset_for_test()
        set_language("zh")
        self.logger = mock.MagicMock()
        self.lib = mock.MagicMock()
        self.lib.list_icc.return_value = []
        self.lib.get_active_icc.return_value = None
        # 第 72 轮：列表行多了一行「曲线信息」，mock 得给个合法二元组
        self.lib.curve_info.return_value = (False, 0.0)
        self._patches = [
            mock.patch.object(mod, "Logger", self.logger),
            mock.patch.object(mod, "icc_library", self.lib),
            mock.patch.object(mod, "Config", _FakeConfig),
            mock.patch.object(mod, "notify_info", lambda *a, **k: None),
            mock.patch.object(mod, "notify_warn", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        mock.patch.stopall()
        reset_for_test()

    def _page(self):
        page = mod.IccFilterPage()
        self.addCleanup(page.deleteLater)
        return page

    def _row_texts(self, page):
        out = []
        for i in range(page.list_lib.count()):
            w = page.list_lib.itemWidget(page.list_lib.item(i))
            if w is not None:
                out.extend(b.text() for b in w.findChildren(QPushButton))
        return out

    def test_default_chinese(self):
        page = self._page()
        self.assertIn("ICC 滤镜", page._title_label.text())
        self.assertEqual(page._btn_add.text(), "添加文件")
        self.assertEqual(page._btn_open.text(), "打开目录")
        # 第 139 轮：基础配置改成只读的「系统默认 ICC」记录卡
        self.assertEqual(page._lib_card.title_label.text(), "ICC 文件库")
        self.assertEqual(page._cfg_card.title_label.text(), "系统默认 ICC")
        self.assertEqual(page._btn_restore.text(), "恢复为默认")

    def test_switch_to_english_retranslates(self):
        page = self._page()
        self.assertTrue(set_language("en"))
        self.assertIn("ICC Filter", page._title_label.text())
        self.assertNotIn("ICC 滤镜", page._title_label.text())
        self.assertEqual(page._btn_add.text(), "Add File")
        self.assertEqual(page._btn_open.text(), "Open Folder")
        self.assertEqual(page._lib_card.title_label.text(), "ICC Library")
        self.assertEqual(page._cfg_card.title_label.text(), "System Default ICC")
        self.assertEqual(page._btn_restore.text(), "Restore default")

    def test_create_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertIn("ICC Filter", page._title_label.text())
        self.assertEqual(page._btn_add.text(), "Add File")

    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertEqual(page._btn_add.text(), "Add File")
        set_language("zh")
        self.assertEqual(page._btn_add.text(), "添加文件")
        self.assertIn("ICC 滤镜", page._title_label.text())

    def _row_labels(self, page):
        out = []
        for i in range(page.list_lib.count()):
            w = page.list_lib.itemWidget(page.list_lib.item(i))
            if w is not None:
                out.extend(lbl.text() for lbl in w.findChildren(QLabel))
        return out

    def test_row_buttons_translate(self):
        self.lib.list_icc.return_value = ["C:/color/a.icc"]
        self.lib.get_active_icc.return_value = "C:/color/a.icc"
        page = self._page()
        zh = self._row_texts(page)
        self.assertIn("应用", zh)
        self.assertIn("取消", zh)
        self.assertIn("删除", zh)
        self.assertIn("应用中", self._row_labels(page))
        set_language("en")
        en = self._row_texts(page)
        self.assertIn("Apply", en)
        self.assertIn("Cancel", en)
        self.assertIn("Delete", en)
        self.assertNotIn("应用", en)
        self.assertIn("Active", self._row_labels(page))


if __name__ == "__main__":
    unittest.main()
