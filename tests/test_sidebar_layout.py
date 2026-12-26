"""侧栏布局守卫（第 53 轮）。

钉住三件容易在后续改动里悄悄退化的事：

1. 导航行高 = `NAV_ITEM_H`，**换主题色之后也一样**。
   踩过的坑：行高原来只由 `NavButton.setFixedHeight(40)` 决定，而
   `theme.apply_accent()` 会重推全局 QSS，QStyleSheetStyle 按 QSS 里的
   `min-height` 重设控件最小高度，把固定高度顶掉 → 行高一夜间变成 34px。
   现在高度写在 `#NavItem` 的 min/max-height 里，这条用例守住它。

2. 分组内行距均等，且用 `NAV_ITEM_GAP`；分组之间的间隔要明显大于行距，
   否则"主功能 / 系统"两组会糊成一片。

3. 侧栏底部没有档案卡（用户要求去掉），色板落在侧栏底部。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402
from ui.nav_bar import NAV_ITEM_GAP, NAV_ITEM_H, SIDEBAR_W  # noqa: E402


class SidebarLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from core.config import Config
        from ui.main_window import MainWindow

        # Config 未初始化时页面会用默认值，不影响侧栏布局断言
        if not getattr(Config, "_inited", False):
            import tempfile
            Config.init(path_override=Path(tempfile.mkdtemp()) / "config.json")

        cls.original_accent = theme.ACCENT
        cls.win = MainWindow()
        cls.win.resize(1080, 720)
        cls.win.setAttribute(Qt.WA_DontShowOnScreen, True)
        cls.win.show()
        cls.win.ensurePolished()
        cls.app.processEvents()
        cls.sidebar = cls.win.sidebar

    @classmethod
    def tearDownClass(cls):
        theme.apply_accent(cls.original_accent)
        cls.win.close()
        cls.win.deleteLater()
        cls.app.processEvents()

    def _rows(self, start, end):
        return [btn for _k, btn in self.sidebar.nav_buttons[start:end]]

    def _pitch(self, buttons):
        tops = [b.geometry().top() for b in buttons]
        return [b - a for a, b in zip(tops, tops[1:])]

    # ── 行高 ──
    def test_row_height_is_nav_item_height(self):
        for key, btn in self.sidebar.nav_buttons:
            self.assertEqual(btn.height(), NAV_ITEM_H, f"{key} 行高不等于 {NAV_ITEM_H}")

    def test_row_height_survives_accent_reload(self):
        """换主题色要重推全局 QSS，行高不能被 QSS 的 min-height 顶掉。"""
        try:
            theme.apply_accent("#8B5CF6")
            self.app.processEvents()
            for key, btn in self.sidebar.nav_buttons:
                self.assertEqual(
                    btn.height(), NAV_ITEM_H,
                    f"换主题色后 {key} 行高变成 {btn.height()}，"
                    "说明 QSS 的 min-height 顶掉了固定行高",
                )
        finally:
            theme.apply_accent(self.original_accent)
            self.app.processEvents()

    def test_all_rows_same_height(self):
        heights = {btn.height() for _k, btn in self.sidebar.nav_buttons}
        self.assertEqual(len(heights), 1, f"导航行高不一致：{heights}")

    # ── 间距 ──
    def test_home_entry_is_first(self):
        self.assertEqual(self.sidebar.nav_buttons[0][0], "home")

    def test_main_group_spacing_is_even(self):
        pitch = self._pitch(self._rows(1, 5))
        self.assertEqual(len(set(pitch)), 1, f"主功能行距不均等：{pitch}")
        self.assertEqual(pitch[0], NAV_ITEM_H + NAV_ITEM_GAP,
                         "主功能行距不等于 行高 + NAV_ITEM_GAP")

    def test_main_group_matches_system_group(self):
        main_pitch = set(self._pitch(self._rows(1, 5)))
        system_pitch = set(self._pitch(self._rows(5, 8)))
        # 两组行数不同，比"行距取值集合"而不是列表长度
        self.assertEqual(main_pitch, system_pitch, "两个分组的行距应完全一致")

    def test_gap_between_groups_is_looser_than_row_gap(self):
        last_main = self._rows(1, 5)[-1]
        first_system = self._rows(5, 8)[0]
        group_gap = first_system.geometry().top() - last_main.geometry().bottom()
        self.assertGreater(
            group_gap, NAV_ITEM_GAP + 8,
            f"分组间隔 {group_gap}px 太小，两组会糊成一片",
        )

    # ── 结构 ──
    def test_profile_card_removed(self):
        self.assertFalse(hasattr(self.sidebar, "profile_card"),
                         "侧栏底部的档案卡已按需求移除")

    def test_brand_has_top_breathing_room(self):
        top = self.sidebar.brand.geometry().top()
        self.assertGreaterEqual(top, 14, f"品牌块距窗口顶部只有 {top}px，太贴边")

    def test_accent_picker_sits_at_bottom(self):
        bottom = self.sidebar.accent_picker.geometry().bottom()
        self.assertGreaterEqual(
            bottom, self.sidebar.height() - 16,
            f"色板没有贴近侧栏底部（{bottom} / {self.sidebar.height()}）",
        )

    def test_sidebar_width_fixed(self):
        self.assertEqual(self.sidebar.width(), SIDEBAR_W)

    def test_nothing_clipped_at_min_size(self):
        self.win.resize(900, 600)
        self.app.processEvents()
        try:
            for key, btn in self.sidebar.nav_buttons:
                self.assertTrue(btn.isVisible(), f"最小尺寸下 {key} 不可见")
                self.assertLessEqual(
                    btn.mapTo(self.sidebar, btn.rect().bottomLeft()).y(),
                    self.sidebar.height(),
                    f"最小尺寸下 {key} 超出侧栏底部",
                )
            self.assertTrue(self.sidebar.accent_picker.isVisible(),
                            "最小尺寸下色板被挤掉")
        finally:
            self.win.resize(1080, 720)
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
