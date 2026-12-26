"""全局设置页「界面语言」切换的回归测试（offscreen，全 mock，不写真实配置）。

锁定：默认中文、切英文后本页文字即时重翻、下拉框同步、选择即持久化到 Config。
"""

import os
import tempfile
import unittest

from PySide6.QtWidgets import QApplication

from core import i18n
from core.i18n import _, current_language, reset_for_test, set_language
from core.config import Config


class TestSettingsPageI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        reset_for_test()
        self._tmp = tempfile.mkdtemp()
        # ★ 用临时配置，避免测试触碰真实 config.json
        Config.init(path_override=os.path.join(self._tmp, "config.json"))

    def tearDown(self):
        reset_for_test()

    def _make_page(self):
        from ui.pages.settings_page import SettingsPage
        return SettingsPage()

    def test_zh_header_by_default(self):
        p = self._make_page()
        self.assertEqual(p._title_label.text(), "全局设置")
        self.assertEqual(
            p.cb_each.text(), "每个动作完成后弹窗提醒（自动触发时生效）"
        )
        self.assertEqual(p._btn_save.text(), "保存设置")

    def test_switch_to_en_retranslates_live(self):
        p = self._make_page()
        set_language("en")
        self.assertEqual(p._title_label.text(), "Global Settings")
        self.assertEqual(
            p.cb_each.text(),
            "Show a popup after each action (on automated triggers)",
        )
        self.assertEqual(p._btn_save.text(), "Save Settings")
        # 下拉框应同步到 en
        self.assertEqual(p.lang_combo.currentData(), "en")

    def test_pick_language_persists_to_config(self):
        p = self._make_page()
        idx = p.lang_combo.findData("en")
        p.lang_combo.setCurrentIndex(idx)  # 触发 currentIndexChanged
        self.assertEqual(Config.get("language"), "en")
        self.assertEqual(current_language(), "en")

    def test_unknown_language_key_falls_back(self):
        # 未登记的 key 应回退到 key 本身（开发者可见信号），不抛异常
        p = self._make_page()
        self.assertEqual(_("no.such.key"), "no.such.key")


if __name__ == "__main__":
    unittest.main()
