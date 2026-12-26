# -*- coding: utf-8 -*-
"""Lumina 指挥台回归：首页默认、10 主题、流光/石墨色值、信息卡、无 CTA、居中与圆角。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class LuminaHomeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import Qt
        cls.app = QApplication.instance() or QApplication([])
        from core.config import Config
        if not getattr(Config, "_inited", False):
            Config.init(path_override=Path(tempfile.mkdtemp()) / "config.json")
        from ui import theme
        cls._orig_theme = theme.current_theme()
        theme.apply_theme("T7")
        from ui.main_window import MainWindow
        cls.win = MainWindow()
        cls.win.resize(1160, 760)
        cls.win.setAttribute(Qt.WA_DontShowOnScreen, True)
        cls.win.show()
        for _ in range(30):
            cls.app.processEvents()
            time.sleep(0.012)

    @classmethod
    def tearDownClass(cls):
        from ui import theme
        try:
            cls.win.close()
            cls.win.deleteLater()
            cls.app.processEvents()
        finally:
            theme.apply_theme(cls._orig_theme)

    def test_home_is_first_navigation_item(self):
        self.assertEqual(self.win.sidebar.nav_buttons[0][0], "home")
        self.assertEqual(self.win.nav_buttons[0][1].text(), "首页")

    def test_home_is_initial_page(self):
        from ui.pages.home_page import HomePage
        self.assertIsInstance(self.win.content.currentWidget(), HomePage)

    def test_home_hero_has_no_monitor_cta(self):
        home = self.win.pages["home"]
        self.assertFalse(hasattr(home.hero, "_monitoring"))
        self.assertFalse(hasattr(home.hero, "_cta_rect"))

    def test_automation_hero_was_removed(self):
        page = self.win.pages["automation"]
        self.assertFalse(hasattr(page, "hero"))

    def test_home_has_six_system_cards(self):
        home = self.win.pages["home"]
        self.assertEqual(len(home.cards), 6)
        values = [card._value.fullText() for card in home.cards]
        self.assertTrue(all(v and v != "—" for v in values), values)
        titles = [card._title.text() for card in home.cards]
        self.assertEqual(titles, ["设备与系统", "处理器", "显卡", "内存", "存储", "显示"])
        self.assertNotIn("在线时长", " ".join(values))

    def test_home_grid_4_plus_2_at_wide(self):
        home = self.win.pages["home"]
        self.assertEqual(home._cols, 4)
        pos = [home._grid.getItemPosition(home._grid.indexOf(c)) for c in home.cards]
        for idx in range(4):
            self.assertEqual((pos[idx][0], pos[idx][1], pos[idx][3]), (0, idx, 1), idx)
        self.assertEqual((pos[4][0], pos[4][1], pos[4][3]), (1, 0, 2))
        self.assertEqual((pos[5][0], pos[5][1], pos[5][3]), (1, 2, 2))

    def test_home_760_reflows_to_two_columns_and_no_hscroll(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from ui.main_window import MainWindow
        win = MainWindow()
        win.setAttribute(Qt.WA_DontShowOnScreen, True)
        win.resize(760, 740)
        win.show()
        try:
            for _ in range(20):
                QApplication.processEvents()
                time.sleep(0.02)
            home = win.pages["home"]
            self.assertEqual(home._cols, 2)
            pos = [home._grid.getItemPosition(home._grid.indexOf(c)) for c in home.cards]
            for idx in range(6):
                self.assertEqual((pos[idx][0], pos[idx][1]), (idx // 2, idx % 2), idx)
            self.assertEqual(home.shell.scroll.horizontalScrollBar().maximum(), 0)
        finally:
            win.close()
            win.deleteLater()
            QApplication.processEvents()

    def test_home_timer_stops_when_hidden(self):
        win = self.win
        win.switch_page("home")
        for _ in range(5):
            self.app.processEvents()
        home = win.pages["home"]
        self.assertTrue(home._timer.isActive(), "首页可见时 3 秒定时器应运行")
        win.switch_page("automation")
        for _ in range(5):
            self.app.processEvents()
        self.assertFalse(home._timer.isActive(), "离开首页应停表，不能后台采样")
        win.switch_page("home")
        for _ in range(5):
            self.app.processEvents()
        self.assertTrue(home._timer.isActive())
        self.assertEqual(home._timer.interval(), 3000)

    def test_ten_themes_old_kept_and_t7_default(self):
        from ui import theme
        self.assertEqual(theme.THEME_ORDER,
                         ["D1", "D2", "T1", "T2", "T3", "T4", "T7", "T8", "T5", "T6"])
        self.assertEqual(theme.DEFAULT_THEME, "T7")
        page = self.win.pages["settings"]
        self.assertEqual(len(page._theme_cards), 10)
        self.assertTrue(page._theme_cards["T7"].selected)
        for old in ("D1", "D2", "T1", "T2", "T3", "T4", "T5", "T6"):
            self.assertIn(old, theme.THEMES)
            self.assertIn(old, page._theme_cards)

    def test_lumina_and_graphite_palette_exact(self):
        from ui import theme
        t7 = theme.THEMES["T7"]
        for key, val in {
            "AMBIENT_START": "#42576B", "AMBIENT_MID": "#3A5068", "AMBIENT_END": "#31445D",
            "BG_APP": "#1A2432", "BG_SIDEBAR": "#243850", "BG_CARD": "#1E222D",
            "BG_CARD_HOVER": "#292D3B", "BG_INPUT": "#151A24",
            "BORDER": "#3B475C", "BORDER_SOFT": "#2B3649",
            "TEXT": "#F7F9FC", "TEXT_MUTED": "#CBD5E4", "TEXT_DIM": "#C0CCDC",
            "ACCENT": "#FA2D48", "ACCENT_HOVER": "#FF4D63", "ACCENT_PRESS": "#ED2A45",
            "ACCENT_SOFT": "#48212B", "ACCENT_LINE": "#8A3C49",
            "ACCENT_TEXT": "#FFB3BC", "ACCENT_ON": "#140A0D",
            "OK": "#72D69B", "OK_ON": "#062211", "WARN": "#F0B45F", "WARN_ON": "#2A1800",
            "DANGER": "#FFA099", "DANGER_ON": "#33100D", "GLASS_KIND": "flowglass",
        }.items():
            self.assertEqual(t7[key], val, "T7.%s" % key)
        t8 = theme.THEMES["T8"]
        for key, val in {
            "AMBIENT_START": "#26262A", "AMBIENT_MID": "#17171A", "AMBIENT_END": "#0E0E10",
            "BG_APP": "#1C1D21", "BG_SIDEBAR": "#24252A", "BG_CARD": "#2A2B31",
            "BG_CARD_HOVER": "#34363D", "BG_INPUT": "#16171B",
            "BORDER": "#494C56", "BORDER_SOFT": "#33353D",
            "TEXT": "#F7F9FC", "TEXT_MUTED": "#C7CEDB", "TEXT_DIM": "#B9C2D2",
            "ACCENT": "#52A1FF", "ACCENT_HOVER": "#77B7FF", "ACCENT_PRESS": "#3F91F2",
            "ACCENT_SOFT": "#1C3554", "ACCENT_LINE": "#345E90",
            "ACCENT_TEXT": "#A9D3FF", "ACCENT_ON": "#061A2E",
            "OK": "#72D69B", "OK_ON": "#062211", "WARN": "#F0B45F", "WARN_ON": "#2A1800",
            "DANGER": "#FFA099", "DANGER_ON": "#33100D", "GLASS_KIND": "graphiteglass",
        }.items():
            self.assertEqual(t8[key], val, "T8.%s" % key)

    def test_theme_grid_order_matches_request(self):
        """宽窗 4 列时：上行 晴岚/暖粉/暖杏/鸢尾；下行 流光/石墨/夜航/极光。"""
        from PySide6.QtCore import QPoint
        self.win.switch_page("settings")
        for _ in range(10):
            self.app.processEvents()
            time.sleep(0.02)
        page = self.win.pages["settings"]
        cards = page._theme_cards

        def p(tid):
            return cards[tid].mapTo(page, QPoint(0, 0))

        top = [p(t) for t in ("T1", "T2", "T3", "T4")]
        bottom = [p(t) for t in ("T7", "T8", "T5", "T6")]
        self.assertEqual(len({q.y() for q in top}), 1, "晴岚/暖粉/暖杏/鸢尾应同一行")
        self.assertEqual(len({q.y() for q in bottom}), 1, "流光/石墨/夜航/极光应同一行")
        self.assertLess(top[0].y(), bottom[0].y())
        for i in range(3):
            self.assertLess(top[i].x(), top[i + 1].x())
            self.assertLess(bottom[i].x(), bottom[i + 1].x())
        self.win.switch_page("home")

    def test_flow_and_graphite_glass_profiles_exact(self):
        from core import glass
        alpha = {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        }
        f = glass._GLASS_PROFILES["flowglass"]
        self.assertEqual((f["base"], f["base_off"], f["dialog_tint"]),
                         ((36, 46, 62), (40, 51, 68), (38, 48, 64)))
        self.assertEqual(f["alpha"], alpha)
        g = glass._GLASS_PROFILES["graphiteglass"]
        self.assertEqual((g["base"], g["base_off"], g["dialog_tint"]),
                         ((40, 41, 46), (44, 45, 50), (39, 40, 45)))
        self.assertEqual(g["alpha"], alpha)

    def test_unknown_theme_falls_back_to_t7_with_selected_card(self):
        from core.config import Config
        from ui import theme
        from ui.pages.settings_page import SettingsPage
        old = Config.get("theme", "")
        Config.set("theme", "__not_a_theme__")
        page = None
        try:
            theme.apply_theme("__not_a_theme__")
            self.assertEqual(theme.current_theme(), "T7")
            page = SettingsPage()
            for _ in range(6):
                self.app.processEvents()
            self.assertTrue(page._theme_cards["T7"].selected)
        finally:
            if page is not None:
                page.deleteLater()
            Config.set("theme", old)
            theme.apply_theme("T7")

    def test_header_left_aligned_and_no_eyebrow(self):
        from ui import page_shell
        from ui.page_shell import PageShell
        from PySide6.QtCore import Qt
        shell = PageShell()
        try:
            shell.add_header("标题", "副标题")
            self.assertEqual(shell.title_label.alignment() & Qt.AlignLeft, Qt.AlignLeft)
            self.assertFalse(bool(shell.title_label.alignment() & Qt.AlignHCenter))
            self.assertTrue(hasattr(shell, "eyebrow_label"))
            self.assertIsNone(shell.eyebrow_label)
            from pathlib import Path
            qss = (Path(__file__).resolve().parent.parent / "styles.qss").read_text(encoding="utf-8")
            self.assertNotIn("PageEyebrow", qss)
        finally:
            shell.deleteLater()

    def test_section_card_title_centered_and_centered_row_has_stretches(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel
        from ui.page_shell import SectionCard, centered_row
        card = SectionCard("标题", "说明")
        try:
            self.assertEqual(card.title_label.alignment() & Qt.AlignHCenter, Qt.AlignHCenter)
            self.assertEqual(card.subtitle_label.alignment() & Qt.AlignHCenter, Qt.AlignHCenter)
        finally:
            card.deleteLater()
        row = centered_row(QLabel("a"), QLabel("b"))
        self.assertIsNotNone(row.itemAt(0).spacerItem())
        self.assertIsNotNone(row.itemAt(row.count() - 1).spacerItem())

    def test_primary_button_radius_not_degenerate(self):
        from ui import theme
        self.assertLessEqual(theme.R_BTN, 12)
        self.assertLessEqual(theme.R_BTN, theme.BTN_H / 2.0)
        from pathlib import Path
        qss = (Path(__file__).resolve().parent.parent / "styles.qss").read_text(encoding="utf-8")
        idx = qss.find("QPushButton#PrimaryButton {")
        block = qss[idx:qss.find("}", idx)]
        self.assertIn("border-radius: $R_BTN", block)

    def test_gpu_helpers_and_missing_registry_fallback(self):
        from unittest import mock
        from ui.pages.home_page import _gpu_info, _short_cpu_name, _short_gpu_name
        self.assertEqual(_short_gpu_name("NVIDIA GeForce RTX 4060 Laptop GPU"), "RTX 4060")
        self.assertEqual(_short_gpu_name("AMD Radeon RX 7900 XTX"), "RX 7900 XTX")
        self.assertEqual(_short_cpu_name("Intel Core i7-13650HX"), "Core i7-13650HX")
        with mock.patch("winreg.OpenKey", side_effect=OSError):
            g = _gpu_info()
        self.assertEqual(g["short"], "未检测到显卡")
        self.assertEqual(g["tag"], "—")


if __name__ == "__main__":
    unittest.main()
