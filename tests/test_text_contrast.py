"""文字对比度回归（第 198 轮重做版）。

相对亮度公式（WCAG）：L = 0.2126R + 0.7152G + 0.0722B（线性化后），
对比度 = (Lmax+0.05)/(Lmin+0.05)。

覆盖：
- 正文/次级/弱化文字分别落在卡片底、应用底、三段渐变背景、以及
  玻璃标准/强档「半透明卡片/侧栏叠在渐变背景上」的混合色上，全部 >= 4.5:1；
- 强调色族：ACCENT_TEXT 在 ACCENT_SOFT / 卡片 / 应用底上；ACCENT/ACCENT_HOVER
  在卡片与应用底上；实底文字色（ACCENT_ON/OK_ON/WARN_ON/DANGER_ON）在其底色上；
- 语义色（OK/WARN/DANGER）作为状态文字落在卡片/应用底/混合底上；
- 源码里不得残留写死的浅色文字（浅色主题会白底白字）。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui import theme
from core import glass


def luminance(hex_color):
    c = hex_color.lstrip("#")
    rgb = [int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = []
    for v in rgb:
        lin.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(fg, bg):
    l1, l2 = luminance(fg), luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _lin(v255):
    """0..255 sRGB -> 线性亮度分量。"""
    v = v255 / 255.0
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def blend(fg, bg, alpha):
    """alpha 合成：fg 以 alpha(0..1) 叠在 bg 上，返回混合后的 hex。"""
    f = theme._hex_to_rgb(fg)
    b = theme._hex_to_rgb(bg)
    return theme._rgb_to_hex(tuple(f[i] * alpha + b[i] * (1 - alpha) for i in range(3)))


def _kind(tid):
    """主题对应 core/glass.py 的玻璃 profile（T1/T4 冷白、T2/T3 暖白、T5 Carbon、T6 PureBlack）。"""
    return theme.THEMES[tid].get("GLASS_KIND", "light_neutral")


def _glass_base_hex(tid):
    """玻璃面板的 tint 基色（PureTune Material 的 tint；卡片/侧栏/子卡共用）。"""
    r, g, b = glass._GLASS_PROFILES[_kind(tid)]["base"]
    return "#%02X%02X%02X" % (r, g, b)


def _card_alphas(tid):
    """第 201 轮：standard / strong 两档卡片 alpha（0..1），照 PureTune 队列面板。"""
    kind = _kind(tid)
    return (glass.glass_alpha("card", "standard", kind) / 255.0,
            glass.glass_alpha("card", "strong", kind) / 255.0)


def _sidebar_alphas(tid):
    """侧栏标准/强档 alpha（0..1）；取 Material 四停点里最低的一档（最不利）。"""
    kind = _kind(tid)
    dark = bool(glass._GLASS_PROFILES[kind]["dark"])
    low = 6 if dark else 8
    return ((glass.glass_alpha("sidebar", "standard", kind) - low) / 255.0,
            (glass.glass_alpha("sidebar", "strong", kind) - low) / 255.0)


SEMANTIC = ("OK", "WARN", "DANGER")


class TestTextContrast(unittest.TestCase):
    def setUp(self):
        self._orig = theme.current_theme()
        self.addCleanup(lambda: theme.apply_theme(self._orig))

    def test_body_text_on_card_all_themes(self):
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            c = contrast(spec["TEXT"], spec["BG_CARD"])
            self.assertGreaterEqual(c, 4.5, "%s 正文/卡片对比度 %.2f" % (tid, c))

    def test_body_text_on_app_all_themes(self):
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            c = contrast(spec["TEXT"], spec["BG_APP"])
            self.assertGreaterEqual(c, 4.5, "%s 正文/应用底对比度 %.2f" % (tid, c))

    def test_muted_text_on_card_all_themes(self):
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            c = contrast(spec["TEXT_MUTED"], spec["BG_CARD"])
            self.assertGreaterEqual(c, 4.5, "%s 次级文字/卡片对比度 %.2f" % (tid, c))

    def test_dim_text_on_card_and_app_all_themes(self):
        """弱化文字（HintText）也必须 >= 4.5，不能拿低对比灰糊弄。"""
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for bgk in ("BG_CARD", "BG_APP"):
                c = contrast(spec["TEXT_DIM"], spec[bgk])
                self.assertGreaterEqual(
                    c, 4.5, "%s TEXT_DIM/%s 对比度 %.2f" % (tid, bgk, c))

    def test_text_on_ambient_stops_all_themes(self):
        """页头等直接落在三段渐变背景上的文字。"""
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for amb in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END"):
                for textk in ("TEXT", "TEXT_MUTED"):
                    c = contrast(spec[textk], spec[amb])
                    self.assertGreaterEqual(
                        c, 4.5, "%s %s/%s 对比度 %.2f" % (tid, textk, amb, c))

    def test_text_on_glass_blended_backgrounds(self):
        """标准/强玻璃档（第 201 轮 PureTune 玻璃基色 + tint alpha）：半透明卡片/侧栏
        叠在三段渐变上的混合底，文字仍需达标。"""
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            base = _glass_base_hex(tid)
            for amb in ("AMBIENT_START", "AMBIENT_MID", "AMBIENT_END"):
                for a in _card_alphas(tid):
                    bg = blend(base, spec[amb], a)
                    for textk in ("TEXT", "TEXT_MUTED", "TEXT_DIM"):
                        c = contrast(spec[textk], bg)
                        self.assertGreaterEqual(
                            c, 4.5,
                            "%s %s/卡片混合底(%.0f%%) 对比度 %.2f"
                            % (tid, textk, a * 100, c))
                for a in _sidebar_alphas(tid):
                    bg = blend(base, spec[amb], a)
                    for textk in ("TEXT", "TEXT_MUTED", "TEXT_DIM"):
                        c = contrast(spec[textk], bg)
                        self.assertGreaterEqual(
                            c, 4.5,
                            "%s %s/侧栏混合底(%.0f%%) 对比度 %.2f"
                            % (tid, textk, a * 100, c))

    def test_text_on_glass_over_rendered_ambient_all_themes(self):
        """强档半透明卡片/侧栏叠在「真实渲染的底图」（三段近单色渐变 + 极淡光晕 + 模糊）上，
        正文/次级/弱化文字在最坏像素处仍 >= 4.5。"""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from ui import ambient_art
        w, h = 180, 120
        for tid in theme.THEME_ORDER:
            theme.apply_theme(tid)
            spec = theme.THEMES[tid]
            kind = _kind(tid)
            base_hex = _glass_base_hex(tid)
            hx = base_hex.lstrip("#")
            sc = tuple(int(hx[i:i + 2], 16) for i in (0, 2, 4))
            base, bw, bh = ambient_art._base_image(tid, w, h)
            img = glass.blur_image(base, glass.level_radius("strong"))
            low = 6 if spec["dark"] else 8
            for alpha, tag in (
                (glass.glass_alpha("card", "strong", kind), "card"),
                (glass.glass_alpha("sidebar", "strong", kind) - low, "side"),
            ):
                a = alpha / 255.0
                for y in range(8, h, 10):
                    for x in range(8, w, 10):
                        c = img.pixelColor(x, y)
                        br = sc[0] * a + c.red() * (1 - a)
                        bg = sc[1] * a + c.green() * (1 - a)
                        bb = sc[2] * a + c.blue() * (1 - a)
                        lb = (0.2126 * _lin(br) + 0.7152 * _lin(bg) + 0.0722 * _lin(bb))
                        for tk in ("TEXT", "TEXT_MUTED", "TEXT_DIM"):
                            lf = theme._relative_luminance(spec[tk])
                            ratio = (max(lb, lf) + 0.05) / (min(lb, lf) + 0.05)
                            self.assertGreaterEqual(
                                ratio, 4.5,
                                "%s %s/%s/%s @(%d,%d) 对比度 %.2f"
                                % (tid, tk, tag, "strong", x, y, ratio))

    def test_accent_text_on_soft_all_themes(self):
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            c = contrast(spec["ACCENT_TEXT"], spec["ACCENT_SOFT"])
            self.assertGreaterEqual(c, 4.5, "%s 强调文字/选中底对比度 %.2f" % (tid, c))

    def test_accent_family_readable_all_themes(self):
        """强调色作文字落在卡片/应用底上要可读；实底上的文字色也要可读。

        第 202 轮：ACCENT 本体是填充色（按钮/进度/徽标底），暗色主题下不作正文文字色
        （文字强调一律用 ACCENT_TEXT）；浅色主题仍要求 ACCENT 直接可读。"""
        common = (
            ("ACCENT_TEXT", "BG_CARD"),
            ("ACCENT_TEXT", "BG_APP"),
            ("ACCENT_HOVER", "BG_APP"),
            ("ACCENT_ON", "ACCENT"),
            ("ACCENT_ON", "ACCENT_HOVER"),
            ("ACCENT_ON", "ACCENT_PRESS"),
        )
        light_only = (("ACCENT", "BG_CARD"), ("ACCENT", "BG_APP"))
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            pairs = common if spec["dark"] else common + light_only
            for fgk, bgk in pairs:
                c = contrast(spec[fgk], spec[bgk])
                self.assertGreaterEqual(
                    c, 4.5, "%s %s/%s 对比度 %.2f" % (tid, fgk, bgk, c))

    def test_semantic_colors_and_on_colors_all_themes(self):
        for tid in theme.THEME_ORDER:
            spec = theme.THEMES[tid]
            for key in SEMANTIC:
                c_on = contrast(spec[key + "_ON"], spec[key])
                self.assertGreaterEqual(
                    c_on, 4.5, "%s %s_ON/%s 对比度 %.2f" % (tid, key, key, c_on))
                for bgk in ("BG_CARD", "BG_APP"):
                    c = contrast(spec[key], spec[bgk])
                    self.assertGreaterEqual(
                        c, 4.5, "%s %s/%s 对比度 %.2f" % (tid, key, bgk, c))
                # 半透明卡片混合底（强档）上的状态文字（第 201 轮：玻璃基色 tint）
                bg = blend(_glass_base_hex(tid), spec["AMBIENT_START"],
                           _card_alphas(tid)[1])
                c = contrast(spec[key], bg)
                self.assertGreaterEqual(
                    c, 4.5, "%s %s/强档混合底 对比度 %.2f" % (tid, key, c))

    def test_no_hardcoded_light_text_left(self):
        """写死的浅色文字（#EDEFF4 / #FFFFFF / color: white）不得留在源码里。"""
        import glob
        bad = []
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for path in glob.glob(os.path.join(root, "ui", "**", "*.py"), recursive=True):
            if path.endswith(("toast.py", "title_bar.py", "brand.py", "splash.py")):
                continue
            with open(path, encoding="utf-8") as fh:
                txt = fh.read()
            for line_no, ln in enumerate(txt.splitlines(), 1):
                if "color:" in ln and ("#FFFFFF" in ln or "#EDEFF4" in ln
                                       or "color: white" in ln):
                    if "theme.TEXT" in ln:
                        continue
                    bad.append("%s:%d" % (os.path.relpath(path, root), line_no))
        self.assertEqual(bad, [], "写死浅色文字: %s" % bad)


if __name__ == "__main__":
    unittest.main()
