"""六套主题切换 + 玻璃三档回归（第 198 轮视觉重做版）。

只读/内存态为主：切主题改的是模块常量与 TOKENS，测试结束 addCleanup 还原，
避免污染其他用例。玻璃快照生成是纯 QImage 计算，不碰系统。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QLabel

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui import theme
from core import glass
from core.config import Config


class AppBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)


class TestSixThemes(AppBase):
    def setUp(self):
        self._orig = theme.current_theme()
        self.addCleanup(lambda: theme.apply_theme(self._orig))

    def test_all_six_themes_present(self):
        self.assertEqual(theme.THEME_ORDER,
                         ["D1", "D2", "T1", "T2", "T3", "T4", "T7", "T8", "T5", "T6"])
        self.assertEqual(len(theme.THEMES), 10)

    def test_five_light_five_dark(self):
        dark = [tid for tid in theme.THEME_ORDER if theme.THEMES[tid]["dark"]]
        self.assertEqual(len(dark), 5, "应恰好 5 套深色主题")
        self.assertEqual(len(theme.THEME_ORDER) - len(dark), 5, "应恰好 5 套浅色主题")

    def test_default_themes_named_and_first(self):
        self.assertEqual(theme.THEME_ORDER[:2], ["D1", "D2"])
        self.assertEqual(theme.THEMES["D1"]["name_zh"], "默认浅色")
        self.assertEqual(theme.THEMES["D2"]["name_zh"], "默认深色")
        self.assertFalse(theme.THEMES["D1"]["dark"])
        self.assertTrue(theme.THEMES["D2"]["dark"])
        self.assertEqual(theme.THEME_ORDER[6:8], ["T7", "T8"])
        self.assertEqual(theme.THEMES["T7"]["name_zh"], "流光沉浸")
        self.assertEqual(theme.THEMES["T8"]["name_zh"], "石墨深灰")
        self.assertTrue(theme.THEMES["T7"]["dark"])
        self.assertTrue(theme.THEMES["T8"]["dark"])
        self.assertEqual(theme.DEFAULT_THEME, "T7")
        self.assertEqual(glass.DEFAULT_LEVEL, "standard")
        defaults = Config._defaults()
        self.assertEqual(defaults["theme"], "T7")
        self.assertEqual(defaults["glass_level"], "standard")
        from core import i18n
        self.assertEqual(i18n._("theme.D1"), "默认浅色")
        self.assertEqual(i18n._("theme.D2"), "默认深色")
        self.assertEqual(i18n._("theme.T7"), "流光沉浸")
        self.assertEqual(i18n._("theme.T8"), "石墨深灰")

    def test_each_theme_has_full_core_tokens(self):
        core = ("BG_APP", "BG_SIDEBAR", "BG_CARD", "BG_CARD_HOVER", "BG_INPUT",
                "BORDER", "BORDER_SOFT", "TEXT", "TEXT_MUTED", "TEXT_DIM",
                "ACCENT", "ACCENT_HOVER", "ACCENT_PRESS", "ACCENT_SOFT",
                "ACCENT_LINE", "ACCENT_TEXT", "ACCENT_ON",
                "OK", "OK_ON", "WARN", "WARN_ON", "DANGER", "DANGER_ON")
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for key in core:
                self.assertRegex(spec[key], r"^#[0-9A-Fa-f]{6}$", "%s.%s" % (tid, key))
            # 名称 + 浅深标记齐备
            self.assertTrue(spec["name_zh"])
            self.assertTrue(spec["name_en"])
            self.assertIsInstance(spec["dark"], bool)

    def test_theme_names_are_new(self):
        """旧八套保留 + 新增流光沉浸 / 石墨深灰。"""
        names = {theme.THEMES[tid]["name_zh"] for tid in theme.THEME_ORDER}
        self.assertEqual(names, {"默认浅色", "默认深色", "晴岚", "暖粉", "暖杏",
                                 "鸢尾", "夜航", "极光", "流光沉浸", "石墨深灰"})

    def test_apply_theme_syncs_constants_and_tokens(self):
        for tid in theme.THEME_ORDER:
            tokens = theme.apply_theme(tid)
            self.assertEqual(theme.current_theme(), tid)
            for key, val in tokens.items():
                if key in theme.TOKENS:
                    self.assertEqual(theme.TOKENS[key], val, "%s.%s" % (tid, key))
            self.assertEqual(theme.ACCENT, theme.THEMES[tid]["ACCENT"])
            self.assertEqual(theme.ACCENT_ON, theme.THEMES[tid]["ACCENT_ON"])

    def test_qss_reflects_theme_color(self):
        theme.apply_theme("T1")
        qss1 = theme.reload_stylesheet()
        self.assertIn(theme.THEMES["T1"]["BG_APP"], qss1)
        theme.apply_theme("T5")
        qss5 = theme.reload_stylesheet()
        self.assertIn(theme.THEMES["T5"]["BG_APP"], qss5)
        self.assertNotEqual(qss1, qss5)

    def test_each_theme_has_three_ambient_stops(self):
        """每套必须有三段背景渐变色 + 玻璃 tint，且三段不完全相同。"""
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for key in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END", "GLASS_TINT"):
                self.assertIn(key, spec, "%s 缺 %s" % (tid, key))
            for key in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END"):
                self.assertRegex(spec[key], r"^#[0-9A-Fa-f]{6}$", "%s.%s" % (tid, key))
            self.assertNotEqual(spec["AMBIENT_START"], spec["AMBIENT_END"],
                                "%s 三段渐变首尾不应相同" % tid)

    def test_apply_theme_sets_ambient_and_tint(self):
        for tid in theme.THEME_ORDER:
            theme.apply_theme(tid)
            spec = theme.THEMES[tid]
            self.assertEqual(theme.AMBIENT_COLORS,
                             (spec["AMBIENT_START"], spec["AMBIENT_MID"], spec["AMBIENT_END"]))
            self.assertEqual(theme.GLASS_TINT, spec["GLASS_TINT"])

    def test_light_theme_text_is_dark(self):
        """浅色主题正文必须深色、深色主题必须浅色。"""
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            rgb = tuple(int(spec["TEXT"][i:i + 2], 16) for i in (1, 3, 5))
            lum = sum(rgb) / 3
            if not spec["dark"]:
                self.assertLess(lum, 100, "%s 浅色主题 TEXT 应深色" % tid)
            else:
                self.assertGreater(lum, 180, "%s 深色主题 TEXT 应浅色" % tid)

    def test_qss_carries_ambient_via_glass(self):
        """第 203 轮：标准玻璃档 QSS 带主题对应的纸色基色（T2/T3 暖米纸 (238,231,223) /
        T1/T4 蓝灰纸 (233,238,244)），切主题随之变。"""
        old = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old))
        Config.set("glass_level", "standard")
        theme.apply_theme("T2")
        theme._QSS_CACHE.clear()
        qss2 = theme.reload_stylesheet()
        self.assertIn("(238,231,223", qss2)
        theme.apply_theme("T1")
        theme._QSS_CACHE.clear()
        qss1 = theme.reload_stylesheet()
        self.assertIn("(233,238,244", qss1)
        self.assertNotEqual(qss1, qss2)

    def test_theme_persist_config(self):
        old = Config.get("theme", "")
        self.addCleanup(lambda: Config.set("theme", old))
        Config.set("theme", "T3")
        self.assertEqual(Config.get("theme"), "T3")
        self.assertIn(Config.get("theme"), theme.THEMES)

    def test_apply_theme_to_app_pushes_qss(self):
        """apply_theme_to_app 一次把 QSS 推给 QApplication，全站即换色。"""
        self.addCleanup(lambda: theme.apply_theme_to_app(self._orig))
        theme.apply_theme_to_app("T5")
        qss = self._app.styleSheet()
        spec = theme.THEMES["T5"]
        self.assertIn(spec["BG_APP"], qss)
        self.assertIn(spec["TEXT"], qss)
        self.assertIn(spec["ACCENT"], qss)

    def test_tone_dynamic_style_follows_theme(self):
        """内联语义色登记后，换主题自动重算（不能残留旧主题颜色）。"""
        lbl = QLabel("x")
        self.addCleanup(lbl.deleteLater)
        theme.apply_theme("T1")
        theme.tone(lbl, "ok", 12)
        self.assertIn(theme.THEMES["T1"]["OK"], lbl.styleSheet())
        theme.apply_theme("T5")
        self.assertIn(theme.THEMES["T5"]["OK"], lbl.styleSheet())
        self.assertNotIn(theme.THEMES["T1"]["OK"], lbl.styleSheet())


class TestGlassLevels(AppBase):
    def test_three_levels_generate_snapshot(self):
        img = QImage(48, 36, QImage.Format_ARGB32)
        img.fill(QColor("#336699"))
        for level in glass.LEVELS:
            snap = glass.make_snapshot(img, level)
            self.assertEqual(snap.level, level)
            self.assertEqual(snap.blur.width(), 48)
            self.assertEqual(snap.blur.height(), 36)

    def test_alpha_ordering(self):
        self.assertGreater(glass.level_alpha("off"), glass.level_alpha("standard"))
        self.assertGreater(glass.level_alpha("standard"), glass.level_alpha("strong"))
        self.assertEqual(glass.level_radius("off"), 0)
        self.assertGreater(glass.level_radius("standard"), 0)
        self.assertLess(glass.level_radius("standard"), glass.level_radius("strong"))

    def test_glass_qss_alpha_increasing(self):
        """第 206 轮：默认 light_neutral profile，off 250 -> standard 128 -> strong 82；
        侧栏/子卡为 Material 四停点渐变。"""
        tokens = {"BG_CARD": "#FFFFFF", "BG_CARD_HOVER": "#F7F6F8", "BG_APP": "#F9F8F9"}
        tint = "rgba(255,255,255,232)"
        amb = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
        off = glass.glass_qss("off", tokens, tint=tint, ambient=amb)
        std = glass.glass_qss("standard", tokens, tint=tint, ambient=amb)
        strong = glass.glass_qss("strong", tokens, tint=tint, ambient=amb)
        self.assertIn("rgba(236,240,246,250)", off)     # off 卡片 alpha 250（蓝灰纸）
        self.assertIn("rgba(233,238,244,128)", std)     # standard 卡片 alpha 128（蓝灰纸基色）
        self.assertIn("rgba(233,238,244,82)", strong)   # strong 卡片 alpha 82
        # 第 203 轮：侧栏底色/圆角全部由 Sidebar.paintEvent 自绘，QSS 不再输出侧栏背景
        for name, qss in (("off", off), ("standard", std), ("strong", strong)):
            i = qss.find("#Sidebar {")
            self.assertGreaterEqual(i, 0, name)
            block = qss[i:qss.find("}", i)]
            self.assertIn("background: transparent", block, name)
            self.assertNotIn("background-color", block, name)
            self.assertNotIn("qlineargradient", block, name)
        self.assertEqual(glass.glass_alpha("sidebar", "standard"), 148)
        self.assertEqual(glass.glass_alpha("sidebar", "strong"), 92)
        self.assertIn("20px", off)                      # 第 202 轮：卡片圆角 20
        self.assertIn("24px", off)                      # 弹窗圆角 24
        self.assertIn("qlineargradient", strong)        # 子卡 Material 渐变

    def test_glass_qss_three_levels_all_differ(self):
        tokens = {"BG_CARD": "#FFFFFF", "BG_CARD_HOVER": "#F7F6F8", "BG_APP": "#F9F8F9"}
        amb = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
        qs = [glass.glass_qss(lv, tokens, ambient=amb) for lv in glass.LEVELS]
        self.assertEqual(len(set(qs)), 3, "三档 QSS 输出必须互不相同")

    def test_glass_persist_config(self):
        old = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old))
        Config.set("glass_level", "strong")
        self.assertEqual(Config.get("glass_level"), "strong")
        self.assertIn(Config.get("glass_level"), glass.LEVELS)

    def test_cache_build_async(self):
        import time
        img = QImage(24, 24, QImage.Format_ARGB32)
        img.fill(QColor("#123456"))
        cache = glass.GlassCache()
        cache.request(img, "standard")
        for _ in range(20):
            if cache.get(24, 24, "standard") is not None:
                break
            time.sleep(0.02)
        self.assertIsNotNone(cache.get(24, 24, "standard"))


class TestAmbientArt(AppBase):
    def test_three_levels_cached_and_distinct(self):
        from ui import ambient_art
        ambient_art.clear_blur_cache()
        p_off = ambient_art.blurred_art("T1", 200, 120, "off")
        p_std = ambient_art.blurred_art("T1", 200, 120, "standard")
        p_strong = ambient_art.blurred_art("T1", 200, 120, "strong")
        for p in (p_off, p_std, p_strong):
            self.assertEqual(p.width(), 200)
            self.assertEqual(p.height(), 120)
        self.assertIs(ambient_art.get_cached("T1", 200, 120, "standard"), p_std)
        # 三档像素不同（模糊确实生效）
        b_off = bytes(p_off.toImage().constBits())
        b_std = bytes(p_std.toImage().constBits())
        b_strong = bytes(p_strong.toImage().constBits())
        self.assertNotEqual(b_off, b_std)
        self.assertNotEqual(b_std, b_strong)


class TestThemeFix199(AppBase):
    """第 199 轮质感修正回归：无实线边框 / 浅色不刺白 / 二级窗口实心不透底 /
    背景底图整幅无边缘色斑。"""

    def setUp(self):
        # 切主题会改模块全局状态：测试结束必须还原，避免污染后续用例
        self._orig = theme.current_theme()
        self.addCleanup(lambda: theme.apply_theme(self._orig))

    def test_glass_qss_has_no_solid_borders(self):
        amb = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
        for tid in theme.THEME_ORDER:
            theme.apply_theme(tid)
            for level in glass.LEVELS:
                qss = glass.glass_qss(
                    level, dict(theme.TOKENS, _DARK=theme.is_dark()),
                    tint=theme.GLASS_TINT, ambient=amb)
                self.assertNotIn("border: 1px solid", qss, "%s/%s" % (tid, level))
                self.assertNotIn("border-right: 1px solid", qss, "%s/%s" % (tid, level))
                self.assertNotIn("border-color:", qss, "%s/%s" % (tid, level))

    def test_styles_qss_cards_have_no_solid_border(self):
        out = theme.reload_stylesheet(use_cache=False)
        for sel in ("QFrame#Card", "QFrame#ToolCard", "QFrame#SubCard",
                    "QFrame#DialogSurface", "#Sidebar"):
            idx = out.find(sel + " {")
            self.assertGreaterEqual(idx, 0, sel)
            block = out[idx:out.find("}", idx)]
            self.assertNotIn("1px solid", block, "%s 仍有 1px 实线边框" % sel)
            self.assertNotIn("border-right: 1px", block, "%s 仍有右边线" % sel)

    def test_light_bg_card_not_pure_white(self):
        for tid in ("T1", "T2", "T3", "T4"):
            spec = theme.THEMES[tid]
            self.assertFalse(spec["dark"])
            self.assertNotEqual(spec["BG_CARD"].upper(), "#FFFFFF", tid)
            self.assertNotEqual(spec["BG_SIDEBAR"].upper(), "#FFFFFF", tid)
            # 第 201 轮（二次校正）：背景对齐 PureTune 渲染明度（柔和有色不刺白），
            # 卡片仍非纯 #FFFFFF；背景中段亮度 <= 0.88，卡片亮度 <= 0.92
            self.assertLess(theme._relative_luminance(spec["AMBIENT_MID"]), 0.90, tid)
            self.assertLess(theme._relative_luminance(spec["BG_CARD"]), 0.92, tid)

    def test_dialog_surface_alpha_near_opaque(self):
        """第 201 轮：弹窗 tint alpha 照 PureTune —— 浅色 off 252 / standard 184 / strong 154，
        Carbon 250/200/164，PureBlack 250/206/170；真实磨砂底图由 _DialogSurface 画。"""
        import re
        amb = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
        for tid in theme.THEME_ORDER:
            theme.apply_theme(tid)
            for level in glass.LEVELS:
                qss = glass.glass_qss(
                    level, dict(theme.TOKENS, _DARK=theme.is_dark()),
                    tint=theme.GLASS_TINT, ambient=amb)
                idx = qss.find("QFrame#DialogSurface {")
                self.assertGreaterEqual(idx, 0, (tid, level))
                block = qss[idx:qss.find("}", idx)]
                m = re.search(r"background-color:\s*(rgba?\([^)]*\))", block)
                self.assertIsNotNone(m, (tid, level, block))
                val = m.group(1)
                if val.startswith("rgba"):
                    alpha = int(val.rsplit(",", 1)[1].rstrip(")"))
                else:
                    alpha = 255
                if level == "off":
                    self.assertGreaterEqual(alpha, 245, "%s/off dialog alpha=%d" % (tid, alpha))
                else:
                    self.assertGreaterEqual(alpha, 150, "%s/%s dialog alpha=%d" % (tid, level, alpha))
                    self.assertLessEqual(alpha, 220, "%s/%s dialog alpha=%d" % (tid, level, alpha))
                self.assertNotIn("border: 1px", block)

    def test_dialog_surface_qss_three_levels_differ_in_tone(self):
        amb = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
        theme.apply_theme("T1")
        tk = dict(theme.TOKENS, _DARK=False)
        cols = set()
        for level in glass.LEVELS:
            qss = glass.glass_qss(level, tk, tint=theme.GLASS_TINT, ambient=amb)
            idx = qss.find("QFrame#DialogSurface {")
            cols.add(qss[idx:qss.find("}", idx)])
        self.assertEqual(len(cols), 3, "三档对话框表面色调应有差异")

    def test_ambient_base_edge_has_no_blob(self):
        """背景底图四条边/四角颜色 = 三段渐变本身，无被裁切的色斑；alpha 恒 255。"""
        from ui import ambient_art
        w, h = 320, 240
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            img = ambient_art._render_base(tid, w, h)
            # 1) 四边全不透明，无 alpha 瑕疵
            for x in range(0, w, 11):
                self.assertEqual(img.pixelColor(x, 0).alpha(), 255, (tid, x, 0))
                self.assertEqual(img.pixelColor(x, h - 1).alpha(), 255, (tid, x, h - 1))
            for y in range(0, h, 11):
                self.assertEqual(img.pixelColor(0, y).alpha(), 255, (tid, 0, y))
                self.assertEqual(img.pixelColor(w - 1, y).alpha(), 255, (tid, w - 1, y))
            # 2) 四角色接近渐变端点（石皮噪点 ±3，容差 10）
            c0 = img.pixelColor(0, 0)
            e0 = theme._hex_to_rgb(spec["AMBIENT_START"])
            for got, exp in zip((c0.red(), c0.green(), c0.blue()),
                                [int(round(v * 255)) for v in e0]):
                self.assertLessEqual(abs(got - exp), 10, "%s 左上角偏离渐变起点" % tid)
            c1 = img.pixelColor(w - 1, h - 1)
            e1 = theme._hex_to_rgb(spec["AMBIENT_END"])
            for got, exp in zip((c1.red(), c1.green(), c1.blue()),
                                [int(round(v * 255)) for v in e1]):
                self.assertLessEqual(abs(got - exp), 10, "%s 右下角偏离渐变终点" % tid)
            # 3) 左边缘相邻像素无块状跳变（无斑点裁切）
            for y in range(2, h - 2, 7):
                a = img.pixelColor(0, y)
                b = img.pixelColor(0, y + 1)
                d = max(abs(a.red() - b.red()), abs(a.green() - b.green()),
                        abs(a.blue() - b.blue()))
                self.assertLessEqual(d, 10, "%s 左边缘 y=%d 突变 %d" % (tid, y, d))

    def test_ambient_blobs_stay_inside_canvas(self):
        from ui import ambient_art
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for w, h in ((320, 240), (1000, 667)):
                for cx, cy, r, _tok, _a in ambient_art._safe_blobs(w, h, spec):
                    self.assertGreaterEqual(cx - r, -1e-6, (tid, w, h))
                    self.assertLessEqual(cx + r, w + 1e-6, (tid, w, h))
                    self.assertGreaterEqual(cy - r, -1e-6, (tid, w, h))
                    self.assertLessEqual(cy + r, h + 1e-6, (tid, w, h))

    def test_narrow_window_aspect_keeps_blobs(self):
        """第 207 轮：1120×900 等窄比例窗口不能再把柔光块全部跳过。

        半径先按短边定、中心再夹进画布，且圆完整落在画布内、边缘衰减到 0。
        """
        from ui import ambient_art
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for w, h in ((1000, 667), (1120, 900), (1152, 864),
                         (1280, 1024), (320, 240)):
                blobs = ambient_art._safe_blobs(w, h, spec)
                self.assertGreaterEqual(len(blobs), 3, (tid, w, h))
                short = min(w, h)
                for cx, cy, r, _tok, _a in blobs:
                    self.assertGreaterEqual(cx - r, 0.0, (tid, w, h))
                    self.assertLessEqual(cx + r, w, (tid, w, h))
                    self.assertGreaterEqual(cy - r, 0.0, (tid, w, h))
                    self.assertLessEqual(cy + r, h, (tid, w, h))
                    self.assertGreaterEqual(r, 0.4 * short - 0.5, (tid, w, h))

    def test_ambient_invalidate_size_drops_other_sizes(self):
        from ui import ambient_art
        ambient_art.clear_blur_cache()
        ambient_art.blurred_art("T1", 160, 100, "standard")
        self.assertIsNotNone(ambient_art.get_cached("T1", 160, 100, "standard"))
        ambient_art.invalidate_size(240, 160)
        self.assertIsNone(ambient_art.get_cached("T1", 160, 100, "standard"))


class TestScrollNoBackdropWork(AppBase):
    def setUp(self):
        self._orig_theme = theme.current_theme()
        self._orig_glass = Config.get("glass_level", "")
        self.addCleanup(lambda: theme.apply_theme(self._orig_theme))
        self.addCleanup(lambda: Config.set("glass_level", self._orig_glass))
        theme.apply_theme("D2")
        Config.set("glass_level", "standard")

    def test_standard_scroll_does_not_rerender_or_reblur_ambient(self):
        """标准玻璃档滚动时不得触发背景重算/重模糊，也不得重绘 _AmbientRoot。"""
        import time
        from unittest import mock
        from PySide6.QtWidgets import QScrollArea
        from ui import ambient_art
        from ui.main_window import MainWindow, _AmbientRoot

        win = MainWindow()
        win.setAttribute(Qt.WA_DontShowOnScreen, True)
        win.resize(1120, 900)
        win.show()
        self.addCleanup(win.deleteLater)
        deadline = time.time() + 10
        while time.time() < deadline:
            self._app.processEvents()
            tid, w, h, lv = win.centralWidget()._bg_state()
            if ambient_art.get_cached(tid, w, h, lv) is not None:
                break
            time.sleep(0.02)
        win.switch_page("settings")
        for _ in range(10):
            self._app.processEvents()
            time.sleep(0.02)
        sa = win.content.currentWidget().findChild(QScrollArea)
        sb = sa.verticalScrollBar()
        self.assertGreater(sb.maximum(), 0, "设置页应可纵向滚动")

        with mock.patch.object(
                ambient_art, "_render_base",
                side_effect=AssertionError("滚动触发了背景重渲染")), \
             mock.patch.object(
                ambient_art, "blurred_image",
                side_effect=AssertionError("滚动触发了背景重模糊")), \
             mock.patch.object(
                _AmbientRoot, "paintEvent",
                wraps=_AmbientRoot.paintEvent) as paint_mock:
            step = max(1, sb.maximum() // 8)
            for v in range(0, sb.maximum() + 1, step):
                sb.setValue(v)
                self._app.processEvents()
            self.assertEqual(paint_mock.call_count, 0,
                             "滚动不应重绘 AmbientRoot 背景")
        win.close()


class TestDialogScrim(AppBase):
    """模态二级窗口打开时父窗口压暗遮罩：显示即加、关闭即删、不吃鼠标/焦点。"""

    def test_scrim_installed_and_removed(self):
        from PySide6.QtWidgets import QWidget
        from PySide6.QtCore import Qt
        host = QWidget()
        host.resize(300, 200)
        from ui.dialog_frame import FramelessDialog
        d = FramelessDialog(host, "t")
        d.show()
        self._app.processEvents()
        self.assertIsNotNone(getattr(d, "_scrim", None))
        scrim = d._scrim
        self.assertTrue(scrim.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertEqual(scrim.focusPolicy(), Qt.NoFocus)
        self.assertEqual(scrim.geometry(), host.rect())
        d.hide()
        self._app.processEvents()
        self.assertIsNone(getattr(d, "_scrim", None))
        host.deleteLater()

    def test_frameless_dialog_surface_is_not_translucent_style(self):
        """对话框类仍保留 WA_TranslucentBackground（圆角需要），但 QSS 表面实心。"""
        from PySide6.QtCore import Qt as _Qt
        from ui.dialog_frame import FramelessDialog
        d = FramelessDialog(None, "t")
        self.assertTrue(d.testAttribute(_Qt.WA_TranslucentBackground))
        qss = theme.reload_stylesheet(use_cache=False)
        idx = qss.find("QFrame#DialogSurface {")
        block = qss[idx:qss.find("}", idx)]
        self.assertNotIn("rgba(", block, "DialogSurface 不应是半透明 rgba 底")


class TestCopy201(AppBase):
    """第 201 轮纠偏回归：抄 PureTune 近单色背景 / 玻璃 alpha / 弹窗圆角 24 + 阴影 + 遮罩。"""

    def setUp(self):
        self._orig = theme.current_theme()
        self.addCleanup(lambda: theme.apply_theme(self._orig))

    def test_glass_profiles_match_puretune(self):
        """参数表逐项等于 PureTune UpdateGlassIntensityVisuals（非水晶档）。"""
        P = glass._GLASS_PROFILES
        # 第 206 轮：更透一档 —— 卡 128/82、侧 148/92、子 156/108
        want_light = {
            "off": {"card": 250, "sidebar": 242, "sub": 245, "dialog": 252},
            "standard": {"card": 128, "sidebar": 148, "sub": 156, "dialog": 184},
            "strong": {"card": 82, "sidebar": 92, "sub": 108, "dialog": 154},
        }
        for kind in ("light_neutral", "light_warm"):
            self.assertEqual(P[kind]["alpha"], want_light, kind)
        # 第 203 轮：卡片基色改带色纸（蓝灰纸 #E9EEF4 / 暖米纸 #EEE7DF），不再近白
        self.assertEqual(P["light_neutral"]["base"], (233, 238, 244))
        self.assertEqual(P["light_neutral"]["base_off"], (236, 240, 246))
        self.assertEqual(P["light_warm"]["base"], (238, 231, 223))
        self.assertEqual(P["light_warm"]["base_off"], (241, 234, 227))
        self.assertEqual(P["carbon"]["alpha"], {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        })
        # 第 202 轮：Carbon 改暖暗（暖棕灰/梅子调），不再是冷石墨 (26,26,30)
        self.assertEqual(P["carbon"]["base"], (58, 46, 50))
        self.assertEqual(P["carbon"]["dialog_tint"], (54, 43, 47))
        self.assertEqual(P["pureblack"]["alpha"], {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 156, "sidebar": 148, "sub": 156, "dialog": 206},
            "strong": {"card": 102, "sidebar": 100, "sub": 104, "dialog": 170},
        })
        # 第 205 轮：极光 T6 提亮为深青灰（不再是极黑 (14,14,16)）
        self.assertEqual(P["pureblack"]["base"], (28, 42, 44))
        self.assertEqual(P["pureblack"]["dialog_tint"], (28, 42, 44))
        self.assertEqual(glass.level_radius("off"), 0)
        self.assertEqual(glass.level_radius("standard"), 24)
        self.assertEqual(glass.level_radius("strong"), 48)

    def test_each_theme_maps_to_glass_kind(self):
        want = {"D1": "light_neutral", "D2": "neutral_dark",
                "T7": "flowglass", "T8": "graphiteglass",
                "T1": "light_neutral", "T2": "light_warm", "T3": "light_warm",
                "T4": "light_neutral", "T5": "carbon", "T6": "pureblack"}
        for tid, kind in want.items():
            self.assertEqual(theme.THEMES[tid]["GLASS_KIND"], kind, tid)
            theme.apply_theme(tid)
            self.assertEqual(theme.current_glass_kind(), kind, tid)

    def test_no_multicolor_blobs_or_saturation_boost(self):
        """第 206 轮柔光层：没有多色色斑列表，没有提饱和函数；柔光 3~4 个同色系
        大而软（浅色 alpha 85~120 / 深色 75~105、半径 >= 0.4×短边、至少一提亮区+一压暗区）。"""
        from ui import ambient_art
        for tid in theme.THEME_ORDER:
            self.assertNotIn("AMBIENT_BLOBS", theme.THEMES[tid], tid)
            for w, h in ((320, 240), (1000, 667)):
                blobs = ambient_art._safe_blobs(w, h, theme.THEMES[tid])
                self.assertGreaterEqual(len(blobs), 3, tid)
                self.assertLessEqual(len(blobs), 4, tid)
                short = min(w, h)
                dark = bool(theme.THEMES[tid].get("dark"))
                lo, hi = (75, 105) if dark else (85, 120)
                for cx, cy, r, _tok, alpha in blobs:
                    self.assertGreaterEqual(alpha, lo, tid)
                    self.assertLessEqual(alpha, hi, tid)
                    self.assertGreaterEqual(r, 0.4 * short - 0.5, tid)
                    self.assertGreaterEqual(cx - r, -1e-6, tid)
                    self.assertLessEqual(cx + r, w + 1e-6, tid)
                    self.assertGreaterEqual(cy - r, -1e-6, tid)
                    self.assertLessEqual(cy + r, h + 1e-6, tid)
            # 至少一个提亮区（> 中段亮度）与一个压暗区（< 中段亮度）
            spec = theme.THEMES[tid]
            laid = ambient_art._BLOB_LAYOUT
            roles = {item[3] for item in laid}
            self.assertIn("lift", roles, tid)
            self.assertIn("shade", roles, tid)
            mid = max(theme._hex_to_rgb(spec["AMBIENT_MID"])) * 255.0
            endv = max(theme._hex_to_rgb(spec["AMBIENT_END"])) * 255.0
            lums = {item[3]: max(ambient_art._blob_rgb(spec, item[3])) * 1.0
                    for item in laid}
            self.assertGreater(lums["lift"], mid, tid)
            self.assertLess(lums["shade"], mid, tid)
            # 同色相、明度差 <= 22%（第 206 轮放宽到 0.22）：
            # lift/tint/glow 相对 AMBIENT_MID、shade 相对 AMBIENT_END
            for role, v in lums.items():
                ref = endv if role == "shade" else mid
                self.assertLessEqual(abs(v - ref) / ref, 0.22,
                                     "%s 柔光色 %s 明度偏离 %.3f" % (tid, role, (v - ref) / ref))
        self.assertFalse(hasattr(glass, "boost_saturation"))
        self.assertFalse(hasattr(glass, "_SAT_GAIN"))
        self.assertFalse(hasattr(glass, "_DIALOG_SAT_GAIN"))

    def test_ambient_is_near_monochrome(self):
        """三段渐变 + 底图都是近单色（通道差 <= 48 / 底图 <= 64），无彩虹/多色团。"""
        from ui import ambient_art

        def spread(c):
            return max(c.red(), c.green(), c.blue()) - min(c.red(), c.green(), c.blue())

        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for key in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END"):
                hx = spec[key].lstrip("#")
                r, g, b = (int(hx[i:i + 2], 16) for i in (0, 2, 4))
                self.assertLessEqual(max(r, g, b) - min(r, g, b), 48, "%s.%s" % (tid, key))
            img = ambient_art._render_base(tid, 320, 240)
            mx_spread = 0
            for y in range(10, 240, 18):
                for x in range(10, 320, 18):
                    mx_spread = max(mx_spread, spread(img.pixelColor(x, y)))
            self.assertLessEqual(mx_spread, 64,
                                 "%s 底图出现高饱和色团(通道差 %d)" % (tid, mx_spread))

    def test_puretune_anchor_colors_copied(self):
        """第 203 轮：T1 蓝灰柔雾纸 / T3 暖杏纸的关键色（向夜航的柔和层次看齐）。"""
        t1 = theme.THEMES["T1"]
        self.assertEqual((t1["AMBIENT_START"], t1["AMBIENT_MID"], t1["AMBIENT_END"]),
                         ("#D5DDE8", "#DEE5EE", "#D1D9E4"))
        self.assertEqual(t1["ACCENT"], "#2361A6")
        self.assertEqual(t1["TEXT"], "#1C2026")
        self.assertEqual(t1["TEXT_MUTED"], "#4A505A")
        self.assertEqual(t1["BG_CARD"], "#E8EBF1")
        t3 = theme.THEMES["T3"]
        self.assertEqual((t3["AMBIENT_START"], t3["AMBIENT_MID"], t3["AMBIENT_END"]),
                         ("#EDD9CA", "#EAD8C9", "#E1CBB9"))
        self.assertEqual(t3["BG_CARD"], "#EFE4DA")
        self.assertEqual(t3["TEXT"], "#231E1A")
        self.assertEqual(t3["TEXT_MUTED"], "#5A5046")

    def test_light_cards_not_bright_white(self):
        """浅色四套：强档卡片实际渲染色（纸白 tint 叠在渐变中段）亮度 <= 0.90，
        背景中段 <= 0.86，卡片与背景的亮度差 <= 0.10（柔和，不是白纸贴墙）。"""
        for tid in ("T1", "T2", "T3", "T4"):
            theme.apply_theme(tid)
            spec = theme.THEMES[tid]
            prof = glass._GLASS_PROFILES[spec["GLASS_KIND"]]
            base_hex = "#%02X%02X%02X" % prof["base"]
            a = glass.glass_alpha("card", "strong", spec["GLASS_KIND"]) / 255.0
            card = theme._mix(base_hex, spec["AMBIENT_MID"], 1.0 - a)
            lc = theme._relative_luminance(card)
            lb = theme._relative_luminance(spec["AMBIENT_MID"])
            self.assertLessEqual(lb, 0.86, "%s 背景中段亮度 %.3f 偏白" % (tid, lb))
            self.assertLessEqual(lc, 0.90, "%s 卡片亮度 %.3f 仍偏白" % (tid, lc))
            self.assertLessEqual(lc - lb, 0.10, "%s 卡片比背景亮太多" % tid)

    def test_dialog_radius_scrim_shadow(self):
        """弹窗圆角 24、遮罩 #5A0B0E18、阴影缩小减淡并只向下（24/8/0.20）。"""
        from PySide6.QtWidgets import QWidget
        from ui import dialog_frame as df
        self.assertEqual(df._DialogSurface.RADIUS, 24)
        self.assertEqual((df.SHADOW_BLUR, df.SHADOW_DEPTH, df.SHADOW_OPACITY, df.SHADOW_COLOR),
                         (24, 8, 0.20, "#22120C"))
        self.assertEqual((df.SCRIM_R, df.SCRIM_G, df.SCRIM_B, df.SCRIM_A),
                         (0x0B, 0x0E, 0x18, 0x5A))
        qss = theme.reload_stylesheet(use_cache=False)
        idx = qss.find("QFrame#DialogSurface {")
        block = qss[idx:qss.find("}", idx)]
        self.assertIn("border-radius: 24px", block)
        host = QWidget()
        host.resize(20, 20)
        self.addCleanup(host.deleteLater)
        scrim = df._DialogScrim(host)
        img = scrim.grab().toImage()
        c = img.pixelColor(10, 10)
        # 半透明色经预乘往返有 ±1 舍入误差
        self.assertLessEqual(abs(c.red() - 11), 1)
        self.assertLessEqual(abs(c.green() - 14), 1)
        self.assertLessEqual(abs(c.blue() - 24), 1)
        self.assertEqual(c.alpha(), 90)
        # 弹窗窗口比表面多出阴影留白，且投影可生成
        dlg = df.FramelessDialog(None, "t")
        dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
        dlg.resize(400, 300)
        dlg.show()
        for _ in range(6):
            self._app.processEvents()
        self.assertEqual(dlg.window().width() - dlg.surface.width(), df.SHADOW_PAD_X)
        self.assertEqual(dlg.window().height() - dlg.surface.height(), df.SHADOW_PAD_Y)
        shadow = dlg._shadow_pixmap()
        self.assertIsNotNone(shadow)
        simg = shadow.toImage()
        mid_x = simg.width() // 2
        top_a = simg.pixelColor(mid_x, max(0, dlg.surface.y() - 4)).alpha()
        bot_a = simg.pixelColor(
            mid_x, min(simg.height() - 1,
                       dlg.surface.y() + dlg.surface.height() + 4)).alpha()
        self.assertLessEqual(top_a, 2, "弹窗顶部不应有阴影")
        self.assertGreater(bot_a, top_a, "弹窗底部应保留向下投影")
        dlg.close()
        dlg.deleteLater()

    def test_frost_backdrop_blurs_without_saturation_boost(self):
        """frost_backdrop：off 返回 None；standard/strong 平滑去细节、色彩不被拉艳。"""
        from core.glass import frost_backdrop
        src = QImage(160, 120, QImage.Format_ARGB32)
        for y in range(120):
            for x in range(160):
                if ((x // 40) + (y // 40)) % 2 == 0:
                    src.setPixelColor(x, y, QColor("#D04030"))
                else:
                    src.setPixelColor(x, y, QColor("#3050C0"))
        self.assertIsNone(frost_backdrop(src, QRect(0, 0, 160, 120), 160, 120, "off"))
        std = frost_backdrop(src, QRect(0, 0, 160, 120), 160, 120, "standard", dark=False)
        strong = frost_backdrop(src, QRect(0, 0, 160, 120), 160, 120, "strong", dark=False)
        self.assertIsNotNone(std)
        self.assertIsNotNone(strong)
        self.assertEqual((std.width(), std.height()), (160, 120))
        self.assertNotEqual(bytes(std.constBits()), bytes(strong.constBits()))

        def span(img):
            mx = 0
            for y in range(4, 116, 3):
                for x in range(4, 156, 3):
                    a, b = img.pixelColor(x, y), img.pixelColor(x + 1, y)
                    mx = max(mx, abs(a.red() - b.red()) + abs(a.green() - b.green())
                             + abs(a.blue() - b.blue()))
            return mx

        self.assertLess(span(std), span(src) * 0.5)
        self.assertLessEqual(span(strong), span(std) + 1)
        # 模糊后仍是红/蓝混合色，但没被提饱和拉艳（通道差不超过两端纯色的 208）
        c = std.pixelColor(80, 60)
        spread = max(c.red(), c.green(), c.blue()) - min(c.red(), c.green(), c.blue())
        self.assertGreater(spread, 20)
        self.assertLess(spread, 190)

    def test_dialog_surface_paints_frosted_backdrop(self):
        """标准/强档抓到父窗口画面生成磨砂底图；off 档无底图（实心）。"""
        from PySide6.QtWidgets import QWidget
        from ui.dialog_frame import FramelessDialog
        host = QWidget()
        host.resize(420, 300)
        host.setStyleSheet("background: #88AACC;")
        host.show()
        old = Config.get("glass_level", "")
        self.addCleanup(lambda: Config.set("glass_level", old))
        self.addCleanup(host.deleteLater)
        theme.apply_theme("T1")
        for level, want in (("off", False), ("standard", True), ("strong", True)):
            Config.set("glass_level", level)
            d = FramelessDialog(host, "t")
            d.setAttribute(Qt.WA_DontShowOnScreen, True)
            d.resize(260, 180)
            d.show()
            for _ in range(10):
                self._app.processEvents()
            got = d.surface.backdrop() is not None
            if want:
                self.assertTrue(got, "%s 档应绘制磨砂底图" % level)
                self.assertEqual(d.surface._backdrop_level, level)
            else:
                self.assertFalse(got, "off 档应为实心、不抓底图")
            d.close()
            self._app.processEvents()
            d.deleteLater()


if __name__ == "__main__":
    unittest.main()
