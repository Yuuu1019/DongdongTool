# -*- coding: utf-8 -*-
"""第 202 轮界面优化回归：T5 暖暗 / T2 暖粉 / spinner / 扫描异步 / 悬浮侧栏 /
PageShell 响应式 / 卡片抗锯齿自绘 + 启动卡片玻璃化。"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QFrame

from ui import theme
from core import glass
from core.config import Config


def _app():
    return QApplication.instance() or QApplication([])


class TestTheme202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        self._orig = theme.current_theme()
        self.addCleanup(lambda: theme.apply_theme(self._orig))

    def test_t5_warm_dark_palette(self):
        s = theme.THEMES["T5"]
        self.assertEqual(s["BG_APP"], "#231C1F")
        self.assertEqual(s["BG_SIDEBAR"], "#32282C")
        self.assertEqual(s["BG_CARD"], "#3A2E32")
        self.assertEqual(s["BG_CARD_HOVER"], "#45373B")
        self.assertEqual(s["BG_INPUT"], "#2E2529")
        self.assertEqual(s["ACCENT"], "#FA2D48")
        self.assertEqual(s["ACCENT_ON"], "#140A0D")
        # 暖调：R 通道 > B 通道（不再是冷蓝灰）
        for key in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END",
                    "BG_APP", "BG_CARD", "BG_SIDEBAR"):
            hx = s[key].lstrip("#")
            r, g, b = (int(hx[i:i + 2], 16) for i in (0, 2, 4))
            self.assertGreaterEqual(r, b, key)
        self.assertEqual(glass._GLASS_PROFILES["carbon"]["base"], (58, 46, 50))
        self.assertEqual(glass._GLASS_PROFILES["carbon"]["dialog_tint"], (54, 43, 47))

    def test_t5_accent_family_contrast(self):
        s = theme.THEMES["T5"]
        for fg, bg in (("ACCENT_TEXT", "BG_CARD"), ("ACCENT_TEXT", "BG_APP"),
                       ("ACCENT_TEXT", "ACCENT_SOFT"), ("ACCENT_ON", "ACCENT"),
                       ("ACCENT_ON", "ACCENT_HOVER"), ("ACCENT_ON", "ACCENT_PRESS"),
                       ("TEXT", "BG_CARD"), ("TEXT_MUTED", "BG_CARD"),
                       ("TEXT_DIM", "BG_CARD")):
            c = theme.contrast_ratio(s[fg], s[bg])
            self.assertGreaterEqual(c, 4.5, "T5 %s/%s %.2f" % (fg, bg, c))
        # ACCENT 在暖暗卡上不够 4.5 时，tone("accent") 作文字自动改用 ACCENT_TEXT
        from PySide6.QtWidgets import QLabel
        theme.apply_theme("T5")
        lbl = QLabel("x")
        self.addCleanup(lbl.deleteLater)
        theme.tone(lbl, "accent", 13)
        self.assertIn(theme.ACCENT_TEXT, lbl.styleSheet())
        # 浅色 T1 ACCENT 达标（>=4.5），保持原 ACCENT 不变
        theme.apply_theme("T1")
        self.assertIn(theme.ACCENT, lbl.styleSheet())
        self.assertNotIn(theme.ACCENT_TEXT, lbl.styleSheet())

    def test_t2_rose_palette_and_names(self):
        s = theme.THEMES["T2"]
        self.assertEqual((s["name_zh"], s["name_en"]), ("暖粉", "Rose"))
        # 第 203 轮：米白粉（低饱和奶油米白带暖粉），替代上一版过亮过粉的 #FFE0E8
        self.assertEqual((s["AMBIENT_START"], s["AMBIENT_MID"], s["AMBIENT_END"]),
                         ("#F3E4E0", "#F1E5E1", "#EBDAD6"))
        self.assertEqual(s["BG_CARD"], "#F2ECE7")
        self.assertEqual(s["ACCENT"], "#BE2748")
        self.assertEqual((s["TEXT"], s["TEXT_MUTED"]), ("#241F1F", "#5A504E"))
        # 暖粉：R 通道明显高于 G/B
        hx = s["AMBIENT_START"].lstrip("#")
        self.assertGreater(int(hx[0:2], 16), int(hx[4:6], 16))
        from core import i18n
        self.assertEqual(i18n._("theme.T2"), "暖粉")
        self.assertIn("暖粉", i18n._("theme.T2.desc"))

    def test_t2_contrast_family(self):
        s = theme.THEMES["T2"]
        for fg, bg in (("TEXT", "BG_CARD"), ("TEXT_MUTED", "BG_CARD"),
                       ("TEXT_DIM", "BG_APP"), ("ACCENT", "BG_CARD"),
                       ("ACCENT", "BG_APP"), ("ACCENT_TEXT", "BG_CARD"),
                       ("ACCENT_ON", "ACCENT"), ("ACCENT_ON", "ACCENT_HOVER")):
            c = theme.contrast_ratio(s[fg], s[bg])
            self.assertGreaterEqual(c, 4.5, "T2 %s/%s %.2f" % (fg, bg, c))

    def test_default_themes_left_column_with_separator(self):
        """第 208 轮：默认浅色/默认深色竖排在六套主题左侧，中间有竖线。"""
        from PySide6.QtCore import QPoint
        from ui.pages.settings_page import SettingsPage, _ThemeSeparator
        page = SettingsPage()
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.resize(1120, 900)
        page.show()
        for _ in range(12):
            self.app.processEvents()
            time.sleep(0.02)
        self.addCleanup(page.deleteLater)
        cards = page._theme_cards
        self.assertEqual(set(cards), set(theme.THEME_ORDER))
        self.assertEqual(len(cards), 10)

        def pos(w):
            return w.mapTo(page, QPoint(0, 0))

        d1, d2, t1 = pos(cards["D1"]), pos(cards["D2"]), pos(cards["T1"])
        self.assertEqual(d1.x(), d2.x(), "默认浅色/深色应在同一列")
        self.assertLess(d1.y(), d2.y(), "默认浅色应在上、默认深色在下")
        self.assertGreaterEqual(d2.y(), d1.y() + cards["D1"].height(),
                                "默认浅色/深色不应重叠")
        self.assertLess(d1.x() + cards["D1"].width(), t1.x())
        for tid in theme.STYLE_THEME_ORDER:
            self.assertGreater(pos(cards[tid]).x(), d1.x() + cards["D1"].width())
        seps = page.findChildren(_ThemeSeparator)
        self.assertEqual(len(seps), 1)
        sp = pos(seps[0])
        self.assertGreater(sp.x(), d1.x() + cards["D1"].width())
        self.assertLess(sp.x() + seps[0].width(), t1.x())


class TestSpinner202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_spinner_rotates_and_stops(self):
        from ui.spinner import Spinner
        sp = Spinner(size=28)
        self.assertFalse(sp.is_spinning())
        sp.start()
        self.assertTrue(sp.is_spinning())
        a0 = sp._angle
        deadline = time.time() + 1.0
        while time.time() < deadline and sp._angle == a0:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertNotEqual(sp._angle, a0, "spinner 应持续旋转")
        sp.stop()
        self.assertFalse(sp.is_spinning())

    def test_busy_overlay_covers_host(self):
        from ui.spinner import BusyOverlay
        from PySide6.QtWidgets import QWidget
        host = QWidget()
        host.resize(300, 200)
        host.show()
        self.addCleanup(host.deleteLater)
        ov = BusyOverlay(host, "正在切换主题…")
        self.assertFalse(ov.isVisible())
        ov.start()
        self.assertTrue(ov.isVisible())
        self.assertEqual(ov.geometry(), host.rect())
        self.assertTrue(ov._spinner.is_spinning())
        ov.stop()
        self.assertFalse(ov.isVisible())
        self.assertFalse(ov._spinner.is_spinning())

    def _pump(self, cond, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return cond()

    def test_theme_pick_shows_overlay_then_switches(self):
        from ui.pages.settings_page import SettingsPage
        page = SettingsPage()
        page.resize(1000, 700)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.deleteLater)
        old_t = Config.get("theme", "")
        old_a = Config.get("accent", "")
        self.addCleanup(lambda: Config.set("theme", old_t))
        self.addCleanup(lambda: Config.set("accent", old_a))
        page._on_theme_picked("T5")
        # 立刻先上遮罩（spinner 在转），主题还没切
        self.assertTrue(page._busy_overlay.isVisible(), "点主题卡应先显示加载遮罩")
        self.assertTrue(page._busy_overlay._spinner.is_spinning())
        # 遮罩期间再次点击被忽略（不重入）
        page._on_theme_picked("T2")
        self.assertEqual(page._busy_tid, "T5")
        # 30ms 后完成切换并撤遮罩
        self.assertTrue(self._pump(lambda: not page._busy_overlay.isVisible()))
        self.assertEqual(theme.current_theme(), "T5")
        self.assertEqual(Config.get("theme"), "T5")
        for c_id, c in page._theme_cards.items():
            self.assertEqual(c.isEnabled(), True)
            self.assertEqual(c.selected, c_id == "T5")

    def test_glass_pick_shows_overlay_then_switches(self):
        from ui.pages.settings_page import SettingsPage
        page = SettingsPage()
        page.resize(1000, 700)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.deleteLater)
        old_g = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old_g))
        page._on_glass_picked("strong")
        self.assertTrue(page._busy_overlay.isVisible())
        self.assertTrue(self._pump(lambda: not page._busy_overlay.isVisible()))
        self.assertEqual(Config.get("glass_level"), "strong")
        self.assertTrue(page._glass_btns["strong"].isChecked())


class TestScanAsync202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        import ui.dialogs.process_scan_dialog as mod
        self.mod = mod
        self._orig_force = mod._FORCE_ASYNC
        self.addCleanup(lambda: setattr(mod, "_FORCE_ASYNC", self._orig_force))

    def _pump(self, cond, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return cond()

    def _cands(self):
        return [
            {"name": "game.exe", "exe": r"C:\Games\game.exe",
             "accessible": True, "title": "游戏"},
            {"name": "steam.exe", "exe": r"C:\Steam\steam.exe",
             "accessible": True, "title": "Steam"},
        ]

    def test_construct_nonblocking_then_list_updates(self):
        mod = self.mod
        mod._FORCE_ASYNC = True
        gate = threading.Event()
        cands = self._cands()

        def _slow_scan():
            gate.wait(3.0)
            return cands

        with mock.patch.object(mod, "scan_running_processes", side_effect=_slow_scan), \
                mock.patch.object(mod, "scan_installed_programs", return_value=[]):
            t0 = time.monotonic()
            dlg = mod.ProcessScanDialog()
            dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
            dlg.show()
            self.app.processEvents()
            self.addCleanup(dlg._timer.stop)
            self.addCleanup(gate.set)
            self.addCleanup(dlg.deleteLater)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.25, "构造不得等待扫描返回（%.2fs）" % elapsed)
            self.assertEqual(dlg._candidates, [])
            # 扫描中：列表区有 spinner 遮罩、刷新按钮禁用
            self.assertTrue(dlg._loading_overlay.isVisible())
            self.assertTrue(dlg._loading_overlay._spinner.is_spinning())
            self.assertFalse(dlg.btn_refresh.isEnabled())
            gate.set()
            self.assertTrue(self._pump(lambda: len(dlg._candidates) == 2))
            self.assertEqual([c["name"] for c in dlg._candidates],
                             ["game.exe", "steam.exe"])
            self.assertTrue(self._pump(lambda: not dlg._loading_overlay.isVisible()))
            self.assertTrue(dlg.btn_refresh.isEnabled())

    def test_installed_merges_after_running(self):
        mod = self.mod
        mod._FORCE_ASYNC = True
        gate = threading.Event()
        installed = [{"name": "ins.exe", "exe": r"C:\I\ins.exe",
                      "accessible": True, "title": "", "display": "装过的",
                      "source": "startmenu"}]

        def _slow_inst():
            gate.wait(3.0)
            return installed

        with mock.patch.object(mod, "scan_running_processes", return_value=self._cands()), \
                mock.patch.object(mod, "scan_installed_programs", side_effect=_slow_inst):
            dlg = mod.ProcessScanDialog()
            dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
            dlg.show()
            self.app.processEvents()
            self.addCleanup(dlg._timer.stop)
            self.addCleanup(gate.set)
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(self._pump(lambda: len(dlg._candidates) == 2),
                            "运行中结果应先填进列表")
            gate.set()
            self.assertTrue(self._pump(lambda: len(dlg._candidates) == 3))
            self.assertTrue(any(c["name"] == "ins.exe" for c in dlg._candidates))

    def test_refresh_now_async_keeps_spinner_and_rescans(self):
        mod = self.mod
        mod._FORCE_ASYNC = True
        gate = threading.Event()
        calls = {"n": 0}

        def _scan():
            calls["n"] += 1
            if calls["n"] == 1:
                return self._cands()
            gate.wait(3.0)
            return [{"name": "x.exe", "exe": r"C:\x\x.exe",
                     "accessible": True, "title": "", "z": 9999,
                     "foreground": False}]

        with mock.patch.object(mod, "scan_running_processes", side_effect=_scan), \
                mock.patch.object(mod, "scan_installed_programs", return_value=[]):
            dlg = mod.ProcessScanDialog()
            dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
            dlg.show()
            self.app.processEvents()
            self.addCleanup(dlg._timer.stop)
            self.addCleanup(gate.set)
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(self._pump(lambda: len(dlg._candidates) == 2))
            self.assertTrue(self._pump(lambda: not dlg._loading_overlay.isVisible()))
            dlg.refresh_now()
            self.assertFalse(dlg.btn_refresh.isEnabled(), "刷新中按钮应禁用")
            self.assertTrue(dlg._loading_overlay.isVisible())
            gate.set()
            self.assertTrue(self._pump(lambda: dlg._candidates
                                       and dlg._candidates[0]["name"] == "x.exe"))
            self.assertTrue(self._pump(lambda: not dlg._loading_overlay.isVisible()))

    def test_live_refresh_updates_badges_in_background(self):
        mod = self.mod
        mod._FORCE_ASYNC = True
        cand = {"name": "a.exe", "exe": r"C:\a\a.exe", "accessible": True,
                "title": "浏览器", "z": 2, "foreground": False, "minimized": False}
        front = {"name": "f.exe", "exe": r"C:\f\f.exe", "accessible": True,
                 "title": "前台", "z": 1, "foreground": True, "minimized": False}
        with mock.patch.object(mod, "scan_running_processes",
                               return_value=[front, cand]), \
                mock.patch.object(mod, "scan_installed_programs", return_value=[]):
            dlg = mod.ProcessScanDialog()
            dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
            dlg.show()
            self.app.processEvents()
            self.addCleanup(dlg._timer.stop)
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(self._pump(lambda: len(dlg._candidates) == 2))
            self.assertTrue(self._pump(lambda: not dlg._loading_overlay.isVisible()))
            with mock.patch.object(mod, "scan_running_processes",
                                   return_value=[front, dict(cand, minimized=True)]):
                dlg._refresh_live()
                self.assertTrue(self._pump(
                    lambda: dlg._live_inflight is False and
                    any(r["refs"]["badge"].text() == "已最小化"
                        for r in dlg._rows)))


class TestFloatingSidebar202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        if not getattr(Config, "_inited", False):
            import tempfile
            from pathlib import Path
            Config.init(path_override=Path(tempfile.mkdtemp()) / "config.json")

    def test_sidebar_floating_island(self):
        from ui.main_window import MainWindow
        from ui.nav_bar import SIDEBAR_RADIUS, Sidebar
        win = MainWindow()
        win.setAttribute(Qt.WA_DontShowOnScreen, True)
        win.resize(1080, 720)
        win.show()
        self.addCleanup(win.deleteLater)
        self.app.processEvents()
        m = win.centralWidget().layout().contentsMargins()
        self.assertEqual((m.left(), m.top(), m.right(), m.bottom()), (12, 12, 12, 12))
        self.assertEqual(SIDEBAR_RADIUS, 22)
        self.assertEqual(win.sidebar.width(), 232)
        # 自绘圆角玻璃：Sidebar 自己接管 paintEvent（不再是 QSS 方角底）
        self.assertIsNot(type(win.sidebar).paintEvent, QFrame.paintEvent)

    def test_sidebar_corner_is_rounded_in_render(self):
        from ui.nav_bar import Sidebar, SIDEBAR_RADIUS
        sb = Sidebar()
        sb.setAttribute(Qt.WA_DontShowOnScreen, True)
        sb.resize(232, 600)
        sb.show()
        self.addCleanup(sb.deleteLater)
        self.app.processEvents()
        img = sb.grab().toImage()
        c0 = img.pixelColor(1, 1)
        mid = img.pixelColor(120, 300)
        # 角外应露出透明/底图（不等于侧栏中间底色）；圆角 22 内沿才有填充
        self.assertNotEqual(c0.rgb(), mid.rgb())
        inner = img.pixelColor(SIDEBAR_RADIUS // 2, SIDEBAR_RADIUS // 2)
        self.assertNotEqual(inner.rgb(), c0.rgb())


class TestResponsiveShell202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_fullscreen_scales_column_padding_and_fonts(self):
        from ui.page_shell import PageShell
        sh = PageShell()
        sh.resize(1400, 900)
        sh.show()
        self.addCleanup(sh.deleteLater)
        sh.add_header("标题", "副标题")
        self.app.processEvents()
        # 1400 * 0.86 = 1204 > 960 基准 → 放大
        self.assertGreater(sh.column.maximumWidth(), 1100)
        self.assertLessEqual(sh.column.maximumWidth(), 1680)
        m = sh.layout.contentsMargins()
        self.assertGreater(m.left(), theme.PAGE_X)
        self.assertIn("font-size:", sh.column.styleSheet())
        self.assertGreater(sh._scale, 1.0)

    def test_narrow_window_keeps_base_scale(self):
        from ui.page_shell import PageShell
        sh = PageShell()
        sh.resize(700, 500)
        sh.show()
        self.addCleanup(sh.deleteLater)
        self.app.processEvents()
        self.assertEqual(sh._scale, 1.0)
        self.assertEqual(sh.column.maximumWidth(), theme.MAX_CONTENT_WIDTH)
        self.assertEqual(sh.column.styleSheet(), "")


class TestFrostCards202(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_card_frames_use_self_paint(self):
        from ui.frost import CardFrame, CARD_RADIUS, SUB_RADIUS, HIGHLIGHT_ALPHA
        from ui.page_shell import SectionCard
        from ui.pages.tools_page import ToolCard
        self.assertEqual(CARD_RADIUS, 20)
        self.assertEqual(SUB_RADIUS, 14)
        self.assertLessEqual(HIGHLIGHT_ALPHA, 16)
        self.assertTrue(issubclass(SectionCard, CardFrame))
        self.assertTrue(issubclass(ToolCard, CardFrame))
        self.assertIsNot(SectionCard.paintEvent, QFrame.paintEvent)
        self.assertIsNot(ToolCard.paintEvent, QFrame.paintEvent)

    def test_glass_panel_rounded_clip_antialiased(self):
        from ui import frost
        img = QImage(80, 60, QImage.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        p = QPainter(img)
        frost.paint_glass_panel(p, QRectF(0, 0, 80, 60), 20.0,
                                QColor(40, 40, 40, 255), highlight_alpha=16)
        p.end()
        self.assertEqual(img.pixelColor(0, 0).alpha(), 0, "圆角外应被裁掉（无方角）")
        self.assertEqual(img.pixelColor(79, 59).alpha(), 0)
        mid = img.pixelColor(40, 30)
        self.assertEqual(mid.alpha(), 255)
        self.assertAlmostEqual(mid.red(), 40, delta=3)
        # 内沿 1px 高光：叠上 alpha<=16 的白色，极淡（不是实线白边）；顶行半像素抗锯齿
        edge = img.pixelColor(40, 0)
        self.assertGreater(edge.red(), 40)
        self.assertLessEqual(edge.red(), 70)
        # 圆角弧线上存在半透明过渡像素（抗锯齿）
        partial = any(0 < img.pixelColor(x, y).alpha() < 255
                      for y in range(0, 8) for x in range(0, 8))
        self.assertTrue(partial, "圆角边缘应有抗锯齿过渡像素")

    def test_card_band_uniform_soft_scale(self):
        """第 207 轮后：所有卡片统一用同一柔光带强度，不再按高度衰减
        （否则矮卡顶部会比高卡暗，出现「第二张卡更亮」）。"""
        from ui import frost
        self.assertGreater(frost.CARD_BAND_SCALE, 0.0)
        self.assertLess(frost.CARD_BAND_SCALE, 1.0)
        self.assertFalse(hasattr(frost, "band_strength"))

    def test_splash_card_is_glass_panel(self):
        from ui.splash import SplashScreen, _SplashCard
        s = SplashScreen()
        s.setAttribute(Qt.WA_DontShowOnScreen, True)
        s.show()
        self.addCleanup(s.deleteLater)
        self.app.processEvents()
        self.assertIsInstance(s.card, _SplashCard)
        self.assertEqual(_SplashCard.RADIUS, 22)
        self.assertEqual(s.card.styleSheet(), "", "启动卡片不再用 QSS border 实线")
        self.assertIsNot(_SplashCard.paintEvent, QFrame.paintEvent)


if __name__ == "__main__":
    unittest.main()
