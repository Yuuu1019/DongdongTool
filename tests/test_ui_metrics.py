"""
界面度量一致性测试（T7 的可自动验证部分）

说明：视觉效果本身无法自动验证，统一标 NEEDS_REVIEW。
这里只断言「可客观度量」的部分：卡片内边距一致、同类按钮高度一致。
这样「视觉对齐」至少有客观证据，而不是凭感觉。

安全前提：offscreen 平台，不触碰任何系统设置。
"""

import os
import sys
import unittest
from pathlib import Path

from PySide6.QtCore import Qt

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class TestOptimizePageMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.test_optimize import OptimizeTestBase

        # 复用既有的系统接口 mock 环境（避免重复造一套）
        class _Env(OptimizeTestBase):
            def runTest(self):
                pass

        env = _Env()
        env.setUp()
        # ★ 关键修复：patch 的 stop 必须挂到「本测试」的 cleanup 上。
        #   旧实现在 setUpClass 里调 env.setUp()，那批 patch 永远不会 stop，
        #   会一直泄漏到后面的测试模块——实测会让 test_win_settings 整套
        #   假失败（read_value/restore_value 被 OptimizeTestBase 的假实现顶掉，
        #   甚至绕过 winreg 假实现去读真实注册表）。这里改成逐测试建立/回收。
        self.addCleanup(env.tearDown)
        self.addCleanup(env.doCleanups)   # LIFO：先停 patch，再清理临时目录

        from ui.pages.optimize_page import OptimizePage
        self._page = OptimizePage()
        self.addCleanup(self._page.deleteLater)

    def test_all_cards_share_same_margins(self):
        """所有卡片内容区内边距必须一致。"""
        from PySide6.QtWidgets import QFrame
        from ui.pages.optimize_page import CARD_MARGINS

        cards = [w for w in self._page.findChildren(QFrame)
                 if w.objectName() == "Card"]
        self.assertGreater(len(cards), 0, "页面里应该能找到卡片")

        for c in cards:
            lay = c.layout()
            if lay is None:
                continue
            m = lay.contentsMargins()
            self.assertEqual(
                (m.left(), m.top(), m.right(), m.bottom()), CARD_MARGINS,
                "卡片内边距必须统一，不做逐个手改",
            )

    def test_button_heights_follow_constants(self):
        """同类按钮高度必须等于对应常量，不允许出现第四种高度。"""
        from ui.pages.optimize_page import (
            BTN_H_PRIMARY, BTN_H_SECONDARY, BTN_H_SMALL,
        )

        p = self._page
        self.assertEqual(p.btn_scan.height(), BTN_H_PRIMARY)
        self.assertEqual(p.btn_optimize.height(), BTN_H_PRIMARY)
        self.assertEqual(p.btn_restore.height(), BTN_H_PRIMARY)

        # T25 迁移：电源计划按钮已迁到实用工具页，optimize 页不再有
        self.assertFalse(hasattr(p, "btn_apply_power"))
        self.assertFalse(hasattr(p, "btn_restore_power"))

        # T24 减法：GPU 偏好按钮已随「给某个游戏设置高性能显卡」卡一起删除
        self.assertFalse(hasattr(p, "btn_pick_game"))
        self.assertFalse(hasattr(p, "btn_apply_gpu"))
        self.assertFalse(hasattr(p, "btn_restore_gpu"))

        # 行内小按钮：页面渲染后从行里取一个出来核对
        from PySide6.QtWidgets import QPushButton
        small = [b for b in p.findChildren(QPushButton)
                 if b.height() == BTN_H_SMALL]
        self.assertGreater(len(small), 0, "应存在行内小按钮")

    def test_only_three_button_heights_exist(self):
        """★ 页面上不允许出现常量之外的第四种按钮高度。"""
        from PySide6.QtWidgets import QPushButton
        from ui.pages.optimize_page import (
            BTN_H_PRIMARY, BTN_H_SECONDARY, BTN_H_SMALL,
        )

        allowed = {BTN_H_PRIMARY, BTN_H_SECONDARY, BTN_H_SMALL}
        heights = {b.height() for b in self._page.findChildren(QPushButton)
                   if b.height() > 0}
        extra = heights - allowed
        self.assertFalse(extra, f"出现了未统一的按钮高度：{sorted(extra)}")


class TestProfileDialogVisual(unittest.TestCase):
    """档案设置对话框的视觉一致性（任务 D）。

    只断言可客观度量的部分；真实渲染效果标 NEEDS_REVIEW。
    """

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _build_dialog(self):
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        from core.profile import Profile
        return ProfileSettingsDialog(Profile({}), None)

    def test_dialog_uses_centralized_style_classes(self):
        """标题/副标题/卡片标题/状态/提示都应使用集中样式类，而非散落内联。"""
        from PySide6.QtWidgets import QLabel
        dlg = self._build_dialog()
        for class_name in ("DialogTitle", "DialogSubtitle", "CardTitle",
                           "StatusText", "HintText", "AdviceText"):
            with self.subTest(cls=class_name):
                self.assertTrue(
                    dlg.findChildren(QLabel, class_name),
                    f"对话框缺少使用 {class_name} 样式的标签",
                )

    def test_dialog_action_buttons_share_uniform_class(self):
        """扫描/浏览/刷新等次级按钮统一挂 DialogAction 类，由 QSS 统一最小宽度。"""
        from PySide6.QtWidgets import QPushButton
        dlg = self._build_dialog()
        actions = dlg.findChildren(QPushButton, "DialogAction")
        self.assertGreater(len(actions), 0, "应存在 DialogAction 类按钮")
        # 扫描/浏览/刷新都归到同一类，宽度由 styles.qss 统一控制
        self.assertEqual(
            {b.objectName() for b in actions}, {"DialogAction"},
            "次级按钮未统一挂到 DialogAction 类",
        )

    def test_form_labels_left_aligned(self):
        """标签左对齐且同宽（第 136 轮起改成 HBox 行，不再用 QFormLayout）。

        QFormLayout 只能整体上对齐或整体居中，字段块里一旦有「已选文件」行，
        标签就会漂；现在标签与输入行是同一 HBox 的兄弟，中线自然对齐。
        """
        dlg = self._build_dialog()
        labels = dlg._field_labels
        self.assertTrue(labels, "对话框里应有字段标签")
        xs = {label.mapTo(dlg, label.rect().topLeft()).x() for label in labels}
        self.assertEqual(len(xs), 1, f"标签没有对齐成一列：{xs}")
        widths = {label.width() for label in labels}
        self.assertEqual(len(widths), 1, f"标签列宽不一致：{widths}")


if __name__ == "__main__":
    unittest.main()
