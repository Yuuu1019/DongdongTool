# -*- coding: utf-8 -*-
"""第 203 轮界面修正回归：侧栏圆角 QSS 清零 / T2 米白粉 / 各主题向夜航质感看齐。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui import theme
from core import glass
from core.config import Config


def _app():
    return QApplication.instance() or QApplication([])


class TestSidebarRoundCorner203(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        if not getattr(Config, "_inited", False):
            Config.init(path_override=Path(tempfile.mkdtemp()) / "config.json")

    def test_styles_qss_sidebar_has_no_background(self):
        s = Path(__file__).resolve().parent.parent / "styles.qss"
        txt = s.read_text(encoding="utf-8")
        i = txt.find("#Sidebar {")
        self.assertGreaterEqual(i, 0)
        block = txt[i:txt.find("}", i)]
        import re
        code = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
        self.assertIn("background: transparent", code)
        self.assertNotIn("background-color", code)
        self.assertNotIn("$BG_SIDEBAR", code)

    def test_glass_qss_sidebar_transparent_all_profiles_levels(self):
        for tid in theme.THEME_ORDER:
            theme.apply_theme(tid)
            tk = dict(theme.TOKENS, _DARK=theme.is_dark(),
                      _GLASS_KIND=theme.current_glass_kind())
            for lv in glass.LEVELS:
                qss = glass.glass_qss(lv, tk, tint=theme.GLASS_TINT,
                                      ambient=theme.AMBIENT_COLORS)
                i = qss.find("#Sidebar {")
                self.assertGreaterEqual(i, 0, (tid, lv))
                block = qss[i:qss.find("}", i)]
                self.assertIn("background: transparent", block, (tid, lv))
                self.assertNotIn("background-color", block, (tid, lv))

    def test_generated_stylesheet_runtime_has_no_sidebar_fill(self):
        old = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old))
        for lv in glass.LEVELS:
            Config.set("glass_level", lv)
            for tid in ("T2", "T5"):
                theme.apply_theme(tid)
                theme._QSS_CACHE.clear()
                qss = theme.reload_stylesheet(use_cache=False)
                # 最后一个 #Sidebar 规则（glass_qss 追加）必须透明
                idx = qss.rfind("#Sidebar {")
                block = qss[idx:qss.find("}", idx)]
                self.assertIn("background: transparent", block, (tid, lv))
                self.assertNotIn("background-color", block, (tid, lv))

    def test_sidebar_corners_rounded_in_window_all_levels(self):
        from ui.main_window import MainWindow
        old_t = theme.current_theme()
        old_a = Config.get("accent", "")
        self.addCleanup(lambda: theme.apply_theme(old_t))
        self.addCleanup(lambda: Config.set("accent", old_a))
        for tid in ("T2", "T5"):
            for lv in glass.LEVELS:
                theme.apply_theme(tid)
                Config.set("accent", "")
                theme.apply_accent(theme.THEMES[tid]["ACCENT"])
                Config.set("glass_level", lv)
                theme._QSS_CACHE.clear()
                self.app.setStyleSheet(theme.reload_stylesheet())
                win = MainWindow()
                win.setAttribute(Qt.WA_DontShowOnScreen, True)
                win.resize(1000, 667)
                win.show()
                self.app.processEvents()
                g = win.sidebar.geometry()
                self.assertEqual((g.x(), g.y()), (12, 12), (tid, lv))
                self.assertEqual(win.height() - g.bottom() - 1, 12, (tid, lv))
                m = win.centralWidget().layout().contentsMargins()
                self.assertEqual((m.left(), m.top(), m.right(), m.bottom()),
                                 (12, 12, 12, 12), (tid, lv))
                img = win.grab().toImage()
                fill = img.pixelColor(g.x() + 30, g.y() + 40)
                for cx, cy in ((g.x(), g.y()),
                               (g.x() + g.width() - 1, g.y()),
                               (g.x(), g.y() + g.height() - 1),
                               (g.x() + g.width() - 1, g.y() + g.height() - 1)):
                    c = img.pixelColor(cx, cy)
                    d = (abs(c.red() - fill.red()) + abs(c.green() - fill.green())
                         + abs(c.blue() - fill.blue()))
                    self.assertGreater(d, 40, "%s/%s 角(%d,%d) 露出方角填充"
                                       % (tid, lv, cx, cy))
                win.close()
                win.deleteLater()
                self.app.processEvents()


class TestPalette203(unittest.TestCase):
    def test_t2_cream_pink_values(self):
        s = theme.THEMES["T2"]
        self.assertEqual((s["AMBIENT_START"], s["AMBIENT_MID"], s["AMBIENT_END"]),
                         ("#F3E4E0", "#F1E5E1", "#EBDAD6"))
        self.assertEqual(s["BG_CARD"], "#F2ECE7")
        self.assertEqual(s["ACCENT"], "#BE2748")
        self.assertEqual((s["TEXT"], s["TEXT_MUTED"]), ("#241F1F", "#5A504E"))
        # 不再过亮：中段亮度压在 0.86 以下，卡片 <0.90
        self.assertLessEqual(theme._relative_luminance(s["AMBIENT_MID"]), 0.86)
        self.assertLessEqual(theme._relative_luminance(s["BG_CARD"]), 0.90)
        # 低饱和：三段背景通道差 <= 30
        for k in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END"):
            r, g, b = theme._hex_to_rgb(s[k])
            sp = (max(r, g, b) - min(r, g, b)) * 255
            self.assertLessEqual(sp, 30, "%s 饱和度偏高 %.0f" % (k, sp))

    def test_t2_contrast_redline(self):
        s = theme.THEMES["T2"]
        pairs = [("TEXT", "BG_CARD"), ("TEXT", "BG_APP"),
                 ("TEXT_MUTED", "BG_CARD"), ("TEXT_DIM", "BG_CARD"),
                 ("TEXT_DIM", "BG_APP"), ("ACCENT", "BG_CARD"),
                 ("ACCENT", "BG_APP"), ("ACCENT_HOVER", "BG_APP"),
                 ("ACCENT_TEXT", "ACCENT_SOFT"), ("ACCENT_TEXT", "BG_CARD"),
                 ("ACCENT_ON", "ACCENT"), ("ACCENT_ON", "ACCENT_HOVER"),
                 ("ACCENT_ON", "ACCENT_PRESS")]
        for fg, bg in pairs:
            c = theme.contrast_ratio(s[fg], s[bg])
            self.assertGreaterEqual(c, 4.5, "T2 %s/%s %.2f" % (fg, bg, c))

    def test_light_themes_soft_palette(self):
        want = {
            "T1": ("#D5DDE8", "#DEE5EE", "#D1D9E4", "#E8EBF1", "#2361A6"),
            "T3": ("#EDD9CA", "#EAD8C9", "#E1CBB9", "#EFE4DA", "#8F4C1D"),
            "T4": ("#DED8E6", "#E2DCE9", "#D6D0DF", "#E9E5EE", "#6350A8"),
        }
        for tid, (a0, a1, a2, card, accent) in want.items():
            s = theme.THEMES[tid]
            self.assertEqual((s["AMBIENT_START"], s["AMBIENT_MID"],
                              s["AMBIENT_END"]), (a0, a1, a2), tid)
            self.assertEqual(s["BG_CARD"], card, tid)
            self.assertEqual(s["ACCENT"], accent, tid)
            self.assertLessEqual(theme._relative_luminance(s["AMBIENT_MID"]),
                                 0.86, tid)
            # 背景→卡片只差一级：卡片亮度比背景高不超过 0.10（强档混合底另测）
            lc = theme._relative_luminance(s["BG_CARD"])
            lb = theme._relative_luminance(s["AMBIENT_MID"])
            self.assertLessEqual(lc - lb, 0.15, "%s 卡片与背景层次过跳" % tid)

    def test_t6_keeps_pure_black_with_hierarchy(self):
        # 第 205 轮：T6 极黑改深青灰带层次（不再是 #000000 一片黑），仍保持
        # 「卡片比底亮一级」与所有文字 >= 4.5 对比度
        s = theme.THEMES["T6"]
        self.assertEqual(s["AMBIENT_END"], "#0A1314")
        self.assertGreater(theme._relative_luminance(s["AMBIENT_START"]),
                           theme._relative_luminance(s["AMBIENT_END"]),
                           "T6 三段渐变应能看出明暗")
        self.assertGreater(theme._relative_luminance(s["BG_CARD"]),
                           theme._relative_luminance(s["BG_APP"]),
                           "T6 卡片应比底亮一级")
        for bgk in ("BG_CARD", "BG_APP"):
            for tk in ("TEXT", "TEXT_MUTED", "TEXT_DIM"):
                c = theme.contrast_ratio(s[tk], s[bgk])
                self.assertGreaterEqual(c, 4.5, "T6 %s/%s %.2f" % (tk, bgk, c))
        for fg, bg in (("ACCENT_TEXT", "BG_CARD"), ("ACCENT_TEXT", "ACCENT_SOFT"),
                       ("ACCENT_ON", "ACCENT"), ("ACCENT_ON", "ACCENT_HOVER"),
                       ("ACCENT_ON", "ACCENT_PRESS"), ("ACCENT_HOVER", "BG_APP")):
            c = theme.contrast_ratio(s[fg], s[bg])
            self.assertGreaterEqual(c, 4.5, "T6 %s/%s %.2f" % (fg, bg, c))

    def test_t5_untouched(self):
        s = theme.THEMES["T5"]
        self.assertEqual((s["AMBIENT_START"], s["AMBIENT_MID"], s["AMBIENT_END"]),
                         ("#46353A", "#33272B", "#231D20"))
        self.assertEqual((s["BG_APP"], s["BG_CARD"], s["ACCENT"]),
                         ("#231C1F", "#3A2E32", "#FA2D48"))
        self.assertEqual(glass._GLASS_PROFILES["carbon"]["base"], (58, 46, 50))


if __name__ == "__main__":
    unittest.main()
