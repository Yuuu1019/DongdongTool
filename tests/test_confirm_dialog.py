"""统一确认框 ConfirmDialog（替代原生 QMessageBox）的行为锁。

原生 Windows 消息框的标题栏由系统主题绘制，深色界面上永远是一条白色标题栏
+ 白色边框，QSS 改不到。第 60 轮把全应用的确认框换成 FramelessDialog 自绘，
这里锁住它的对外契约，避免以后又被改回 QMessageBox。
"""

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QPushButton  # noqa: E402

from core.i18n import _, set_language  # noqa: E402
from ui.dialog_frame import ConfirmDialog, ConfirmGlyph  # noqa: E402


def _app():
    return QApplication.instance() or QApplication(sys.argv)


class TestConfirmDialogContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        set_language("zh")

    def _make(self, **kwargs):
        dlg = ConfirmDialog(None, "确认删除", "确定删除档案「测试」吗？", **kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    # ── 返回值语义与 QMessageBox.question 对齐 ──

    def test_ask_returns_true_on_accept(self):
        with patch.object(ConfirmDialog, "exec", return_value=QDialog.Accepted):
            self.assertTrue(ConfirmDialog.ask(None, "t", "b"))

    def test_ask_returns_false_on_reject(self):
        with patch.object(ConfirmDialog, "exec", return_value=QDialog.Rejected):
            self.assertFalse(ConfirmDialog.ask(None, "t", "b"))

    # ── 安全默认：焦点落在取消 ──

    def test_cancel_is_default_button(self):
        dlg = self._make(ok_text="删除", cancel_text="取消")
        self.assertTrue(dlg.btn_cancel.isDefault())
        self.assertFalse(dlg.btn_ok.isDefault())

    def test_default_ok_overrides_for_non_destructive_flows(self):
        """「跳过 / 停止」这类场景需要默认走确认侧，由调用方显式指定。"""
        dlg = self._make(ok_text="跳过此项", cancel_text="停止执行", default_ok=True)
        self.assertTrue(dlg.btn_ok.isDefault())
        self.assertFalse(dlg.btn_cancel.isDefault())

    # ── 视觉契约 ──

    def test_danger_uses_danger_button(self):
        dlg = self._make(danger=True)
        self.assertEqual(dlg.btn_ok.objectName(), "DangerButton")

    def test_normal_confirm_is_not_danger_styled(self):
        dlg = self._make(danger=False)
        self.assertEqual(dlg.btn_ok.objectName(), "PrimaryButton")

    def test_glyph_kind_follows_danger_flag(self):
        self.assertEqual(self._make(danger=True).glyph._kind,
                         ConfirmGlyph.KIND_DANGER)
        self.assertEqual(self._make(danger=False).glyph._kind,
                         ConfirmGlyph.KIND_QUESTION)
        # 显式指定 warning（电源计划这类「改设置但不删数据」的确认）
        self.assertEqual(self._make(kind=ConfirmGlyph.KIND_WARNING).glyph._kind,
                         ConfirmGlyph.KIND_WARNING)

    def test_frameless_and_translucent(self):
        """必须是无边框 + 透明底，否则圆角外会露方块、或退回系统标题栏。"""
        from PySide6.QtCore import Qt

        dlg = self._make()
        self.assertTrue(dlg.windowFlags() & Qt.FramelessWindowHint)
        self.assertTrue(dlg.testAttribute(Qt.WA_TranslucentBackground))

    # ── 文案与换行 ──

    def test_long_text_wraps_and_does_not_clip(self):
        """长正文必须真的换行，且给出的高度容得下它——不能压进窗口被裁掉。

        判据用 heightForWidth(实际宽度)：sizeHint() 是按最小宽度算的，
        窗口比最小宽度宽时行数会少，拿它比会误报。
        """
        long_body = "这是一段很长的确认正文，" * 12
        dlg = ConfirmDialog(None, "确认", long_body)
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        self._app.processEvents()
        self.assertTrue(dlg.lbl_text.wordWrap())

        label = dlg.lbl_text
        need = label.heightForWidth(max(label.width(), label.minimumWidth()))
        self.assertGreater(need, 0, "换行高度算不出来，正文宽度无效")
        self.assertGreaterEqual(
            label.height(), need - 2,
            f"正文高度 {label.height()} 小于换行所需 {need}，末行会被切掉",
        )
        # 整框高度要装得下内容区，否则底部一行会被窗口边缘吃掉
        self.assertGreaterEqual(dlg.height(), dlg.scroll_body.sizeHint().height())

    def test_buttons_use_given_text(self):
        dlg = self._make(ok_text="删除", cancel_text="取消")
        self.assertEqual(dlg.btn_ok.text(), "删除")
        self.assertEqual(dlg.btn_cancel.text(), "取消")

    def test_buttons_fall_back_to_common_keys(self):
        dlg = self._make()
        self.assertEqual(dlg.btn_ok.text(), _("common.ok"))
        self.assertEqual(dlg.btn_cancel.text(), _("common.cancel"))

    def test_heading_shows_action_title_not_app_name(self):
        """标题栏写应用名，内容区大标题才是这个框在干什么。"""
        dlg = self._make()
        self.assertEqual(dlg.head_title.text(), "确认删除")
        self.assertEqual(dlg.title_bar.lbl_title.text(), _("app.title"))

    # ── 全应用不再有原生消息框 ──

    def test_no_native_messagebox_question_left_in_ui(self):
        """ui/ 下不应再有 QMessageBox.question / 实例化用法（白框来源）。"""
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent / "ui"
        offenders = []
        for py in root.rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if "QMessageBox.question(" in line or "QMessageBox(self)" in line:
                    offenders.append(f"{py.relative_to(root)}:{lineno}")
        self.assertEqual(offenders, [], f"仍有原生消息框调用：{offenders}")


class TestConfirmDialogI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def test_english_rendering_has_no_cjk(self):
        set_language("en")
        try:
            dlg = ConfirmDialog(None, "Confirm Delete", "Delete it?",
                                ok_text=_("common.delete"))
            self.addCleanup(dlg.deleteLater)
            self.assertFalse(any("\u4e00" <= ch <= "\u9fff"
                                 for ch in dlg.btn_ok.text()))
            self.assertFalse(any("\u4e00" <= ch <= "\u9fff"
                                 for ch in dlg.btn_cancel.text()))
        finally:
            set_language("zh")


if __name__ == "__main__":
    unittest.main()
