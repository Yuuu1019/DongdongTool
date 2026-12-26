"""
ui/theme.py 设计令牌常量锁 + load_stylesheet 行为回归 —— 第 39 轮

覆盖（用户可见失效模式的回归锁）：
1. TOKENS 与模块常量一致性：键集合精确匹配；px 类 token 等于
   f"{常量}px"；原值类（颜色/FONT_FAMILY/CHECK_ICON）等于常量本身
   ——锁死「TOKENS 写死数字而常量改名/改值」造成的静默漂移
2. CHECK_ICON 格式：引号包裹 + 正斜杠 + 指向 res/check_16.png 且
   文件真实存在 ——路径含空格/中文时 QSS url() 只认这个形态
3. load_stylesheet 行为：$NAME 注入、未知占位符 safe_substitute
   原样保留（漏一个 token 不会让整个皮肤失效）、$$ 转义、utf-8
   中文不炸、渲染不篡改 TOKENS、文件不存在照实抛错
   （main.py 的 try/except 回落默认外观以此为前提）
4. styles.qss 契约：实际用到的占位符必须都在 TOKENS 里；渲染真实
   styles.qss 后不允许残留未解析 $IDENT（仅头部注释的 $XXX 放行）
   ——新增占位符忘加 token 会让界面直接显示 literal "$XXX"

全程只读 + 临时文件：不写真实配置、不弹真实对话框、不起真实
子进程、不改动 styles.qss 与 ui/theme.py 本身。
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ui import theme  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
QSS_PATH = PROJECT_ROOT / "styles.qss"

# px 类 token：值必须是 f"{同名模块常量}px"
PX_TOKENS = [
    "R_CARD", "R_INNER", "R_BTN", "R_INPUT", "R_PILL",
    "GAP_S", "CARD_PAD_X", "CARD_PAD_Y", "BTN_H", "INPUT_H",
    "FS_TITLE", "FS_CARD_TITLE", "FS_BODY", "FS_SMALL", "FS_TINY",
]

# 原值类 token：值必须与同名模块常量完全相同
# ★ 第 52 轮补齐：第 2 轮「配色优化」把控件细节色收敛成 token（BG_BTN / DIVIDER /
#   BORDER_SOFT …）时漏登记在这里，导致 test_token_keys_exact 长期假红。
#   新增 token 时这份清单必须同步——它就是这个测试的全部意义。
RAW_TOKENS = [
    "CHECK_ICON", "FONT_FAMILY",
    "BG_APP", "BG_SIDEBAR", "BG_CARD", "BG_CARD_HOVER", "BG_INPUT",
    "BORDER", "BORDER_HOVER", "BORDER_FOCUS", "BORDER_SOFT", "DIVIDER",
    "TEXT", "TEXT_MUTED", "TEXT_DIM",
    "ACCENT", "ACCENT_HOVER", "ACCENT_PRESS", "ACCENT_SOFT",
    "ACCENT_LINE", "ACCENT_TEXT", "ACCENT_ON",
    "OK", "WARN", "DANGER", "OK_ON", "WARN_ON", "DANGER_ON",
    # 控件细节色
    "BG_BTN", "BG_BTN_HOVER", "BG_DISABLED", "TEXT_DISABLED",
    "BORDER_DISABLED", "SELECTION_BG", "BG_EDITOR",
    "SCROLL_HANDLE", "SCROLL_HANDLE_HOVER",
    "WARN_CARD_BG", "WARN_CARD_BORDER",
    "DANGER_LINE", "DANGER_HOVER_BG", "DANGER_HOVER_LINE", "DANGER_TEXT_HOVER",
    "CARD_TOP", "DIALOG_SOLID",
]

COLOR_TOKENS = [
    "BG_APP", "BG_SIDEBAR", "BG_CARD", "BG_CARD_HOVER", "BG_INPUT",
    "BORDER", "BORDER_HOVER", "BORDER_FOCUS", "BORDER_SOFT", "DIVIDER",
    "TEXT", "TEXT_MUTED", "TEXT_DIM",
    "ACCENT", "ACCENT_HOVER", "ACCENT_PRESS", "ACCENT_SOFT",
    "ACCENT_LINE", "ACCENT_TEXT", "ACCENT_ON",
    "OK", "WARN", "DANGER", "OK_ON", "WARN_ON", "DANGER_ON",
]

_PLACEHOLDER_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def _strip_comments(text):
    return _COMMENT_RE.sub("", text)


def _qss_placeholders(text):
    """剥注释后 QSS 实际用到的占位符名集合。"""
    return set(_PLACEHOLDER_RE.findall(_strip_comments(text)))


def _comment_placeholders(text):
    """只出现在注释里的占位符名集合（如头部说明的 $XXX）。"""
    return set(_PLACEHOLDER_RE.findall("".join(_COMMENT_RE.findall(text))))


def _write_temp_qss(content):
    fd, path = tempfile.mkstemp(suffix=".qss", text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    return path


class TestTokensMatchConstants(unittest.TestCase):
    """TOKENS 与模块常量一致性 —— 单一事实来源不许漂移。"""

    def test_token_keys_exact(self):
        # 键集合精确匹配：多一个少一个都是漂移信号
        expected = set(PX_TOKENS) | set(RAW_TOKENS)
        self.assertEqual(set(theme.TOKENS.keys()), expected)

    def test_px_tokens_match_constants(self):
        for key in PX_TOKENS:
            with self.subTest(token=key):
                self.assertEqual(theme.TOKENS[key], f"{getattr(theme, key)}px")

    def test_raw_tokens_match_constants(self):
        for key in RAW_TOKENS:
            with self.subTest(token=key):
                self.assertEqual(theme.TOKENS[key], getattr(theme, key))

    def test_all_values_are_strings(self):
        # string.Template 的 mapping 值必须是 str，混入 int 会在渲染期炸
        for key, value in theme.TOKENS.items():
            with self.subTest(token=key):
                self.assertIsInstance(value, str)

    def test_color_tokens_format(self):
        for key in COLOR_TOKENS:
            with self.subTest(token=key):
                self.assertRegex(theme.TOKENS[key], r"^#[0-9A-F]{6}$")

    def test_font_family_is_quoted(self):
        # QSS font-family 里字体名带空格，必须整体加引号
        self.assertTrue(theme.FONT_FAMILY.startswith('"'))
        self.assertTrue(theme.FONT_FAMILY.endswith('"'))

    def test_constants_are_not_deleted(self):
        # 常量本体必须还在模块里（TOKENS 引用它们，删了立刻炸）
        for key in PX_TOKENS + RAW_TOKENS:
            with self.subTest(token=key):
                self.assertTrue(hasattr(theme, key))


class TestCheckIcon(unittest.TestCase):
    """CHECK_ICON 格式锁：引号 + 正斜杠 + 指向 res/check_16.png。"""

    def test_wrapped_in_quotes(self):
        self.assertTrue(theme.CHECK_ICON.startswith('"'))
        self.assertTrue(theme.CHECK_ICON.endswith('"'))

    def test_forward_slashes_only(self):
        self.assertNotIn("\\", theme.CHECK_ICON)

    def test_points_to_res_check_16(self):
        self.assertTrue(theme.CHECK_ICON.endswith('res/check_16.png"'))

    def test_file_exists(self):
        path = theme.CHECK_ICON.strip('"')
        self.assertTrue(os.path.isfile(path), f"复选框图标不存在: {path}")

    def test_injected_form_is_valid_qss_url(self):
        # QSS url() 需要引号 + 正斜杠；路径含空格/中文时裸写会解析失败
        qss = _write_temp_qss("QCheckBox::indicator:checked { image: url($CHECK_ICON); }")
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn('image: url("', out)
        self.assertIn("res/check_16.png", out)
        self.assertNotIn("$CHECK_ICON", out)


class TestLoadStylesheet(unittest.TestCase):
    """load_stylesheet 的注入 / 保留 / 编码 / 隔离行为。"""

    def test_substitutes_known_tokens(self):
        qss = _write_temp_qss(
            "QWidget { background: $BG_APP; border-radius: $R_CARD; "
            "font-size: $FS_BODY; }"
        )
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn(theme.TOKENS["BG_APP"], out)
        self.assertIn(theme.TOKENS["R_CARD"], out)
        self.assertIn(theme.TOKENS["FS_BODY"], out)
        self.assertNotIn("$BG_APP", out)

    def test_unknown_placeholder_preserved(self):
        # 漏 token 时 safe_substitute 原样保留，不会让整个皮肤失效
        qss = _write_temp_qss("QWidget { color: $NOT_A_TOKEN; }")
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn("$NOT_A_TOKEN", out)

    def test_unknown_does_not_block_known(self):
        qss = _write_temp_qss("QWidget { color: $NOT_A_TOKEN; background: $BG_APP; }")
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn("$NOT_A_TOKEN", out)
        self.assertIn(theme.TOKENS["BG_APP"], out)

    def test_utf8_content_preserved(self):
        # 中文注释/选择器不能因编码问题炸掉或被破坏
        qss = _write_temp_qss("/* 中文注释 */\nQLabel { color: $TEXT; }")
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn("中文注释", out)
        self.assertIn(theme.TOKENS["TEXT"], out)

    def test_double_dollar_escapes_to_literal_dollar(self):
        # string.Template 语义：$$ 是字面 $，不是占位符
        qss = _write_temp_qss("QWidget { content: '$$'; }")
        try:
            out = theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertIn("content: '$';", out)

    def test_render_does_not_mutate_tokens(self):
        before = dict(theme.TOKENS)
        qss = _write_temp_qss("QWidget { color: $TEXT; }")
        try:
            theme.load_stylesheet(qss)
        finally:
            os.remove(qss)
        self.assertEqual(theme.TOKENS, before)

    def test_missing_file_raises(self):
        # main.py 靠 try/except 回落默认外观：文件缺失必须照实抛错
        with self.assertRaises(OSError):
            theme.load_stylesheet("__definitely_not_here__.qss")


class TestStylesQssContract(unittest.TestCase):
    """styles.qss 与 TOKENS 的双向契约（对真实文件生效）。"""

    def setUp(self):
        self.qss_src = QSS_PATH.read_text(encoding="utf-8")
        self.assertTrue(self.qss_src.strip(), "styles.qss 为空？")

    def test_qss_placeholders_all_in_tokens(self):
        used = _qss_placeholders(self.qss_src)
        self.assertTrue(used, "没扫到任何占位符——正则或文件被改坏了？")
        missing = sorted(used - set(theme.TOKENS.keys()))
        self.assertEqual(missing, [], f"QSS 用到但 TOKENS 缺失: {missing}")

    def test_rendered_qss_has_no_unresolved_placeholder(self):
        out = theme.load_stylesheet(str(QSS_PATH))
        leftover = set(_PLACEHOLDER_RE.findall(out))
        comment_only = _comment_placeholders(self.qss_src)
        self.assertEqual(
            leftover - comment_only, set(),
            f"渲染后残留未解析占位符: {sorted(leftover - comment_only)}",
        )

    def test_comment_only_placeholder_not_injected(self):
        # 头部注释里的 $XXX 是说明文字，必须原样保留、不得被注入
        out = theme.load_stylesheet(str(QSS_PATH))
        self.assertIn("$XXX", out)

    def test_rendered_qss_check_icon_url(self):
        out = theme.load_stylesheet(str(QSS_PATH))
        self.assertIn('image: url("', out)
        m = re.search(r'image:\s*url\("([^"]+check_16\.png)"\)', out)
        self.assertIsNotNone(m, "渲染产物里找不到 CHECK_ICON 的 url()")
        self.assertTrue(os.path.isfile(m.group(1)))

    def test_tokens_used_in_qss_are_a_subset_of_all_tokens(self):
        # 反向健全性：QSS 未用的 token 是 Python 侧布局常量，允许存在，
        # 但 QSS 用的必须全部能渲染（上面已锁），这里锁「键没被打错」。
        used = _qss_placeholders(self.qss_src)
        self.assertTrue(used.issubset(set(theme.TOKENS.keys())))


if __name__ == "__main__":
    unittest.main()
