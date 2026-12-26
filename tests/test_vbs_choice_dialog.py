"""内存完整性三选一选择器：无边框外壳 + 路由 + i18n 测试（offscreen，不弹真窗）。"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import i18n  # noqa: E402
from ui.dialog_frame import FramelessDialog  # noqa: E402
from ui.dialogs.vbs_choice_dialog import (  # noqa: E402
    VBSChoiceDialog, CHOICE_ON, CHOICE_OFF,
)


class TestVBSChoiceDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _dlg(self):
        dlg = VBSChoiceDialog(None, "内存完整性（内核隔离）")
        # 语言监听器是全局列表，用完必须注销，否则污染其后的 i18n 测试
        self.addCleanup(i18n.unregister_listener, dlg._on_language_changed)
        return dlg

    def test_uses_frameless_shell_not_native_titlebar(self):
        """★ 白框根因：不再有原生标题栏。"""
        dlg = self._dlg()
        self.assertIsInstance(dlg, FramelessDialog)
        self.assertEqual(dlg.objectName(), "FramelessDialog")
        self.assertTrue(dlg.windowFlags() & Qt.FramelessWindowHint)
        self.assertTrue(dlg.testAttribute(Qt.WA_TranslucentBackground))

    def test_titlebar_shows_app_name_and_heading_is_the_action(self):
        dlg = self._dlg()
        self.assertEqual(dlg.title_bar.lbl_title.text(), i18n._("app.title"))
        self.assertEqual(dlg.head_title.text(), i18n._("vbs.choice.heading"))

    def test_three_buttons_with_cancel_as_default(self):
        dlg = self._dlg()
        self.assertEqual(dlg.btn_on.text(), i18n._("optimize.toggle_on"))
        self.assertEqual(dlg.btn_off.text(), i18n._("optimize.toggle_off"))
        self.assertEqual(dlg.btn_cancel.text(), i18n._("optimize.cancel"))
        self.assertTrue(dlg.btn_cancel.isDefault(), "安全默认必须落在取消上")

    def test_body_explains_automatic_uac_elevation(self):
        dlg = self._dlg()
        self.assertIn("UAC", dlg.lbl_body.text())
        self.assertIn("管理员权限", dlg.lbl_body.text())

    def test_on_choice(self):
        dlg = self._dlg()
        dlg.btn_on.click()
        self.assertEqual(dlg.choice(), CHOICE_ON)

    def test_off_choice(self):
        dlg = self._dlg()
        dlg.btn_off.click()
        self.assertEqual(dlg.choice(), CHOICE_OFF)

    def test_cancel_leaves_choice_empty(self):
        dlg = self._dlg()
        dlg.btn_cancel.click()
        self.assertIsNone(dlg.choice())

    def test_language_switch_retranslates_buttons(self):
        dlg = self._dlg()
        try:
            i18n.set_language("en")
            self.assertEqual(dlg.btn_on.text(), "Enable Memory Integrity")
            self.assertEqual(dlg.btn_off.text(), "Disable Memory Integrity")
            self.assertIn("UAC prompt", dlg.lbl_body.text())
        finally:
            i18n.set_language("zh")
        self.assertEqual(dlg.btn_on.text(), "开启内存完整性")


if __name__ == "__main__":
    unittest.main()
