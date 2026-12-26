# -*- coding: utf-8 -*-
"""第 204 轮回归：胶囊分段控件 / iOS 开关 / 数字振动滑块 / 侧栏投影与边界。"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QLabel

from ui import theme, frost
from core import glass
from core.config import Config


def _app():
    return QApplication.instance() or QApplication([])


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        if not getattr(Config, "_inited", False):
            Config.init(path_override=Path(tempfile.mkdtemp()) / "config.json")

    def _pump(self, cond, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return cond()


class TestPillSegmented204(_Base):
    def test_pill_structure_and_selection(self):
        from ui.widgets import PillSegmented
        from PySide6.QtWidgets import QHBoxLayout
        seg = PillSegmented([("off", "关"), ("standard", "标准"),
                             ("strong", "强")], selected="off")
        seg.show()
        self.addCleanup(seg.deleteLater)
        self.app.processEvents()
        self.assertEqual(seg.current(), "off")
        self.assertTrue(seg.button("off").isChecked())
        self.assertFalse(seg.button("strong").isChecked())
        # 整体是一条胶囊轨道容器，内部是三个可勾选段（非 QPushButton 方块）
        self.assertIsInstance(seg.layout(), QHBoxLayout)
        self.assertEqual(len(seg.buttons()), 3)
        got = []
        seg.changed.connect(got.append)
        seg.button("strong").click()
        self.assertEqual(seg.current(), "strong")
        self.assertEqual(got, ["strong"])
        self.assertTrue(seg.button("strong").isChecked())
        self.assertFalse(seg.button("off").isChecked())
        # 再点已选中段不重复发 changed
        seg.button("strong").click()
        self.assertEqual(got, ["strong"])
        # 语言刷新重算宽度
        w0 = seg.width()
        seg.button("standard").setText("Standard mode")
        seg.refresh_layout()
        self.assertGreater(seg.width(), w0)

    def test_pill_renders_accent_on_selected_segment(self):
        from ui.widgets import PillSegmented
        theme.apply_theme("T5")
        self.addCleanup(lambda: theme.apply_theme("T1"))
        seg = PillSegmented([("a", "关"), ("b", "标准"), ("c", "强")],
                            selected="c")
        seg.show()
        self.addCleanup(seg.deleteLater)
        self.app.processEvents()
        img = seg.grab().toImage()
        btn = seg.button("c")
        pos = btn.mapTo(seg, btn.rect().center())
        c = img.pixelColor(pos.x(), pos.y())
        # 选中药丸区域应是强调色（中心文字像素可能偏 ACCENT_ON，取左侧内边距）
        p = btn.mapTo(seg, btn.rect().topLeft())
        c2 = img.pixelColor(p.x() + 6, p.y() + btn.height() // 2)
        acc = QColor(theme.THEMES["T5"]["ACCENT"])
        d = abs(c2.red() - acc.red()) + abs(c2.green() - acc.green()) \
            + abs(c2.blue() - acc.blue())
        self.assertLess(d, 150, "选中药丸不是强调色底: %s vs %s" % (c2.name(), acc.name()))

    def test_track_has_no_border_and_paints_track_color(self):
        from ui.widgets import PillSegmented
        theme.apply_theme("T1")
        self.addCleanup(lambda: theme.apply_theme("T1"))
        seg = PillSegmented([("a", "关"), ("b", "标准")], selected="a")
        seg.show()
        self.addCleanup(seg.deleteLater)
        self.app.processEvents()
        img = seg.grab().toImage()
        corner = img.pixelColor(0, 0)
        track = img.pixelColor(seg.width() // 2, 1)
        # 圆角外不是轨道填充色（胶囊轨道不是方角方块）
        self.assertNotEqual(corner.rgb(), track.rgb())
        self.assertEqual(track.alpha(), 255)


class TestToggleSwitch204(_Base):
    def test_toggle_api_and_paint(self):
        from ui.widgets import ToggleSwitch
        theme.apply_theme("T1")
        self.addCleanup(lambda: theme.apply_theme("T1"))
        sw = ToggleSwitch("打开软件时检查并提示")
        sw.show()
        self.addCleanup(sw.deleteLater)
        self.app.processEvents()
        self.assertFalse(sw.isChecked())
        self.assertEqual(sw.text(), "打开软件时检查并提示")
        seen = []
        sw.toggled.connect(seen.append)
        sw.setChecked(True)
        self.assertEqual(seen, [True])
        img = sw.grab().toImage()
        # 轨道在右侧：取轨道中心靠左位置颜色应为强调色
        tx = sw.width() - ToggleSwitch.TRACK_W
        ty = sw.height() // 2
        c = img.pixelColor(tx + 5, ty)
        acc = QColor(theme.THEMES["T1"]["ACCENT"])
        d = abs(c.red() - acc.red()) + abs(c.green() - acc.green()) \
            + abs(c.blue() - acc.blue())
        self.assertLess(d, 160, "开启态轨道应为强调色")
        # 关闭态轨道不是强调色
        sw.setChecked(False)
        img2 = sw.grab().toImage()
        c2 = img2.pixelColor(tx + 5, ty)
        self.assertNotEqual(c2.rgb(), c.rgb())
        # 无文字时宽度仅为轨道
        sw2 = ToggleSwitch("")
        self.addCleanup(sw2.deleteLater)
        self.assertLessEqual(sw2.sizeHint().width(), ToggleSwitch.TRACK_W + 6)

    def test_settings_page_uses_toggles_and_glass_pill(self):
        from ui.pages.settings_page import SettingsPage
        from ui.widgets import ToggleSwitch, PillSegmented
        page = SettingsPage()
        page.resize(1000, 700)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.deleteLater)
        for name in ("cb_each", "cb_complete", "cb_autostart",
                     "cb_auto_monitor", "cb_always_admin", "cb_restore_prompt"):
            self.assertIsInstance(getattr(page, name), ToggleSwitch, name)
        self.assertIsInstance(page._glass_seg, PillSegmented)
        self.assertEqual(set(page._glass_btns), set(glass.LEVELS))

    def test_glass_pill_click_shows_overlay_and_switches(self):
        from ui.pages.settings_page import SettingsPage
        page = SettingsPage()
        page.resize(1000, 700)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.deleteLater)
        old_g = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old_g))
        btn = page._glass_btns["strong"]
        btn.click()
        self.assertTrue(page._busy_overlay.isVisible())
        self.assertTrue(self._pump(lambda: not page._busy_overlay.isVisible()))
        self.assertEqual(Config.get("glass_level"), "strong")
        self.assertTrue(page._glass_btns["strong"].isChecked())
        self.assertFalse(page._glass_btns["off"].isChecked())
        self.assertTrue(self._pump(lambda: btn.isEnabled()))


class TestVibranceSlider204(_Base):
    def setUp(self):
        from core import i18n
        i18n.reset_for_test()
        self.addCleanup(i18n.reset_for_test)

    def _dialog(self, action=None):
        from ui.dialogs import action_dialog as ad
        d = ad.ActionDialog(action)
        self.addCleanup(d.deleteLater)
        return d

    def _select(self, dlg, kind):
        from ui.dialogs.action_dialog import ActionDialog  # noqa: F401
        idx = dlg.combo_type.findData(kind)
        self.assertGreaterEqual(idx, 0)
        dlg.combo_type.setCurrentIndex(idx)
        return dlg

    def test_default_vibrance_50_and_collect(self):
        d = self._dialog()
        self._select(d, "vibrance")
        self.assertEqual(d.stack.currentIndex(), d._vibrance_index)
        self.assertEqual(d.vib_slider.minimum(), 0)
        self.assertEqual(d.vib_slider.maximum(), 100)
        self.assertEqual(d.vib_slider.value(), 50)
        self.assertEqual(d.vib_value.text(), "50")
        self.assertEqual(d.vib_current.text(), "当前值 50")
        self.assertEqual(d._collect_param("vibrance"), "50")
        self.assertIn("0~100", d.hint_label.text())

    def test_existing_param_loaded_and_drag_updates(self):
        d = self._dialog({"type": "vibrance", "param": "57"})
        self.assertEqual(d.stack.currentIndex(), d._vibrance_index)
        self.assertEqual(d.vib_slider.value(), 57)
        self.assertEqual(d.vib_value.text(), "57")
        self.assertEqual(d.vib_current.text(), "当前值 57")
        self.assertEqual(d._collect_param("vibrance"), "57")
        d.vib_slider.setValue(73)
        self.assertEqual(d.vib_value.text(), "73")
        self.assertEqual(d._collect_param("vibrance"), "73")

    def test_invalid_or_out_of_range_param_fallback(self):
        d = self._dialog({"type": "vibrance", "param": "abc"})
        self.assertEqual(d.vib_slider.value(), 50)
        d2 = self._dialog({"type": "vibrance", "param": ""})
        self.assertEqual(d2.vib_slider.value(), 50)
        d3 = self._dialog({"type": "vibrance", "param": "999"})
        self.assertEqual(d3.vib_slider.value(), 100)
        d4 = self._dialog({"type": "vibrance", "param": "-5"})
        self.assertEqual(d4.vib_slider.value(), 0)

    def test_validate_vibrance_range(self):
        from ui.dialogs.action_dialog import validate_action
        for ok_p in ("0", "50", "57", "100"):
            ok, msg = validate_action("vibrance", ok_p)
            self.assertTrue(ok, "%s -> %s" % (ok_p, msg))
        for bad in ("", "-1", "101", "abc", "50.5"):
            ok, msg = validate_action("vibrance", bad)
            self.assertFalse(ok, bad)
            self.assertTrue(msg, "错误提示为空: %r" % bad)

    def test_english_labels(self):
        from core import i18n
        i18n.set_language("en")
        d = self._dialog({"type": "vibrance", "param": "40"})
        self.assertEqual(d.vib_current.text(), "Current 40")
        self.assertEqual(d._collect_param("vibrance"), "40")


class TestSidebarBoundary204(_Base):
    def test_light_sidebar_tint_lighter_than_content_bg(self):
        for tid in ("T1", "T2", "T3", "T4"):
            theme.apply_theme(tid)
            spec = theme.THEMES[tid]
            old = Config.get("glass_level", "")
            self.addCleanup(lambda: Config.set("glass_level", old))
            for lv in ("off", "standard", "strong"):
                Config.set("glass_level", lv)
                brush = frost.panel_brush("sidebar")
                _k = glass.profile_kind({"_DARK": False,
                                         "_GLASS_KIND": spec["GLASS_KIND"]})
                prof = glass._GLASS_PROFILES[_k]
                base = prof["base_off"] if lv == "off" else prof["base"]
                expect = tuple(int(round(c + (255 - c) * 0.42)) for c in base)
                # 浅色侧栏基色被提亮到米白/雾白一档
                if brush.style() == Qt.SolidPattern:
                    got = brush.color()
                    for i, cv in enumerate(expect):
                        self.assertLessEqual(abs((got.red(), got.green(), got.blue())[i] - cv), 2,
                                             "%s/%s" % (tid, lv))
                # 与内容区背景拉开可感知色差（RGB 曼哈顿距离 > 15）
                bg = QColor(spec["BG_APP"])
                diff = sum(abs(a - b) for a, b in zip(expect, (bg.red(), bg.green(), bg.blue())))
                self.assertGreater(diff, 15, "%s/%s 侧栏与背景几乎同色(%d)" % (tid, lv, diff))

    def test_t2_keeps_cream_pink_palette(self):
        s = theme.THEMES["T2"]
        self.assertEqual((s["AMBIENT_START"], s["AMBIENT_MID"], s["AMBIENT_END"]),
                         ("#F3E4E0", "#F1E5E1", "#EBDAD6"))
        self.assertEqual(s["BG_CARD"], "#F2ECE7")
        self.assertEqual(s["ACCENT"], "#BE2748")
        self.assertNotEqual(s["BG_SIDEBAR"], "#F4EDE8")
        self.assertNotEqual(s["BG_SIDEBAR"], "#FFFFFF")

    def test_shadow_layer_around_sidebar(self):
        from ui.main_window import MainWindow
        from ui.nav_bar import SidebarShadow
        theme.apply_theme("T2")
        self.addCleanup(lambda: theme.apply_theme("T1"))
        win = MainWindow()
        win.setAttribute(Qt.WA_DontShowOnScreen, True)
        win.resize(1000, 667)
        win.show()
        self.addCleanup(win.deleteLater)
        self.app.processEvents()
        self.assertTrue(self._pump(lambda: win._sidebar_shadow.geometry().width()
                                   == win.sidebar.width() + 2 * SidebarShadow.PAD))
        g = win.sidebar.geometry()
        sg = win._sidebar_shadow.geometry()
        self.assertEqual((sg.x(), sg.y()),
                         (g.x() - SidebarShadow.PAD, g.y() - SidebarShadow.PAD))
        self.assertTrue(win._sidebar_shadow.testAttribute(Qt.WA_TransparentForMouseEvents))
        # 投影层在侧栏外侧像素上有半透明暗色（阴影确实画出），不在卡片正中
        sh = SidebarShadow()
        sh.resize(g.width() + 2 * SidebarShadow.PAD,
                  g.height() + 2 * SidebarShadow.PAD)
        sh.setAttribute(Qt.WA_DontShowOnScreen, True)
        sh.show()
        self.addCleanup(sh.deleteLater)
        self.app.processEvents()
        img = sh.grab().toImage()
        edge = img.pixelColor(SidebarShadow.PAD - 2, img.height() // 2)
        self.assertGreater(edge.alpha(), 0, "侧栏外侧应有柔和投影")
        self.assertLess(edge.alpha(), 90, "投影不能糊成黑边")

    def test_qss_has_slider_tokens(self):
        qss = theme.reload_stylesheet(use_cache=False)
        self.assertIn("QSlider::groove:horizontal", qss)
        self.assertIn("QSlider::sub-page:horizontal", qss)
        self.assertIn("QSlider::handle:horizontal", qss)
        self.assertNotIn("$ACCENT", qss.split("QSlider")[1][:1200])


if __name__ == "__main__":
    unittest.main()
