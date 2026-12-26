"""主窗口外壳（MainWindow）中英文切换回归测试 —— 第 51 轮。

背景（dev/FINAL_REPORT.md §9）：第 35/44 轮用 blob 级部分暂存把 i18n 接线
提交进了 HEAD，但用户工作区一直保留自己那版 main_window.py（图标重构版），
于是本机实际运行的窗口顶栏、窗口标题、托盘菜单全是硬编码中文。

第 51 轮做了合并：以工作区版本（core.app_icon）为基础补回 i18n 接线，
并修掉 HEAD 版里真实存在的崩溃缺陷：

    for key, _ in self.nav_items      # 把 `_` 变成整个 __init__ 的局部变量
    self.setWindowTitle(_("app.title"))   # → UnboundLocalError，实例化即崩

本测试锁三件事：
1. 标题 / 侧边栏 / 托盘菜单 随语言即时切换；
2. MainWindow 能真实实例化（防止 `_` 遮蔽复活）；
3. 源码级守卫：__init__ 里不允许再把 `_` 当循环/赋值目标。

全程 offscreen + mock 托盘；不读写真实系统设置，不碰真实托盘。
"""

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import Config  # noqa: E402
from core.logger import Logger  # noqa: E402
from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.main_window as mw_mod  # noqa: E402

MAIN_WINDOW_SRC = Path(__file__).resolve().parent.parent / "ui" / "main_window.py"

#: 期望的中文/英文导航文案（键顺序与 self.nav_items 一致）
NAV_ZH = ["首页", "自动化", "ICC滤镜", "一键优化", "实用工具", "全局设置", "日志", "关于"]
NAV_EN = [
    "Home", "Automation", "ICC Filter", "One-Click Optimize", "Utilities",
    "Global Settings", "Logs", "About",
]

#: 托盘菜单四项的 (key, zh, en)
# 第 145 轮：启动/停止合并成一项，另加一行只读状态
TRAY_EXPECT = [
    ("open", "打开主界面", "Open Main Window"),
    ("status", "未开始监控", "Not monitoring"),
    ("toggle", "▶ 启动监控", "▶ Start Monitoring"),
    ("quit", "完全退出", "Quit Completely"),
]


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


class _FakeSignal:
    """QSystemTrayIcon.activated 的最小替身：只需要 connect 不报错。"""

    def connect(self, *_a, **_kw):
        pass


class _FakeTray:
    """offscreen 下没有真实系统托盘，用它把 _setup_tray 的正常分支走通。

    关键点：isSystemTrayAvailable() 返回 True、isVisible() 返回 True，
    这样 _tray_ready 才会被置真，tooltip 与菜单文本才能被断言。
    """

    DoubleClick = 2
    Trigger = 3

    instances = []

    def __init__(self, icon=None, parent=None):
        self._tip = ""
        self._menu = None
        self._visible = False
        self.activated = _FakeSignal()
        _FakeTray.instances.append(self)

    @staticmethod
    def isSystemTrayAvailable():
        return True

    def setToolTip(self, text):
        self._tip = text

    def toolTip(self):
        return self._tip

    def setContextMenu(self, menu):
        self._menu = menu

    def contextMenu(self):
        return self._menu

    def show(self):
        self._visible = True

    def isVisible(self):
        return self._visible

    def hide(self):
        self._visible = False

    def deleteLater(self):
        pass


class TestMainWindowI18n(unittest.TestCase):
    """主窗口外壳的中英文切换。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        reset_for_test()
        set_language("zh")
        _FakeTray.instances.clear()

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    # ── 构造辅助 ──
    def _window(self, with_tray=False):
        if with_tray:
            with patch.object(mw_mod, "QSystemTrayIcon", _FakeTray):
                return mw_mod.MainWindow()
        return mw_mod.MainWindow()

    # ══════ 1. 默认中文 ══════
    def test_default_chinese(self):
        win = self._window()
        self.assertEqual(win.windowTitle(), "咚咚游戏助手")
        self.assertEqual([b.text() for _k, b in win.nav_buttons], NAV_ZH)
        for key, _btn in win.nav_buttons:
            self.assertIn(key, win.pages, f"导航项 {key} 在 pages 里没有对应页面")

    # ══════ 2. 切英文即时重翻 ══════
    def test_switch_to_english(self):
        win = self._window()
        self.assertTrue(set_language("en"))
        self.assertEqual(win.windowTitle(), "Dongdong Game Assistant")
        nav = [b.text() for _k, b in win.nav_buttons]
        self.assertEqual(nav, NAV_EN)
        for text in nav:
            self.assertFalse(_has_cjk(text), f"英文态导航仍有中文：{text}")

    # ══════ 3. 切回中文 ══════
    def test_switch_back_to_chinese(self):
        win = self._window()
        set_language("en")
        self.assertEqual(win.windowTitle(), "Dongdong Game Assistant")
        set_language("zh")
        self.assertEqual(win.windowTitle(), "咚咚游戏助手")
        self.assertEqual([b.text() for _k, b in win.nav_buttons], NAV_ZH)

    # ══════ 4. 先切语言再建窗口 ══════
    def test_build_after_switch_is_english(self):
        set_language("en")
        win = self._window()
        self.assertEqual(win.windowTitle(), "Dongdong Game Assistant")
        self.assertEqual([b.text() for _k, b in win.nav_buttons], NAV_EN)

    # ══════ 5. 双语切换多次后仍然正确（监听器不重复堆积） ══════
    def test_repeated_switches_stay_consistent(self):
        win = self._window()
        for _round in range(3):
            set_language("en")
            self.assertEqual([b.text() for _k, b in win.nav_buttons], NAV_EN)
            set_language("zh")
            self.assertEqual([b.text() for _k, b in win.nav_buttons], NAV_ZH)

    # ══════ 6. 托盘 tooltip + 菜单文本 ══════
    def test_tray_texts_follow_language(self):
        win = self._window(with_tray=True)
        self.assertTrue(win._tray_ready, "托盘替身应让 _tray_ready 为真")
        self.assertTrue(win.tray.toolTip().startswith("咚咚游戏助手"),
                        win.tray.toolTip())
        self.assertIn("未监控", win.tray.toolTip())
        self.assertEqual(len(win._tray_actions), 4)
        for key, zh, _en in TRAY_EXPECT:
            self.assertEqual(win._tray_actions[key].text(), zh)

        set_language("en")
        self.assertTrue(win.tray.toolTip().startswith("Dongdong Game Assistant"),
                        win.tray.toolTip())
        self.assertIn("not monitoring", win.tray.toolTip())
        for key, _zh, en in TRAY_EXPECT:
            text = win._tray_actions[key].text()
            self.assertEqual(text, en)
            self.assertFalse(_has_cjk(text), f"英文态托盘项仍有中文：{text}")

        set_language("zh")
        for key, zh, _en in TRAY_EXPECT:
            self.assertEqual(win._tray_actions[key].text(), zh)

    # ══════ 7. 无托盘时切语言不崩（_tray_actions 为空、tray 为 None） ══════
    def test_switch_without_tray_does_not_crash(self):
        win = self._window()          # 真实 QSystemTrayIcon：offscreen 下不可用
        self.assertIsNone(win.tray)
        self.assertTrue(set_language("en"))
        self.assertEqual(win.windowTitle(), "Dongdong Game Assistant")
        self.assertTrue(set_language("zh"))

    # ══════ 8. switch_page 后导航按钮选中态不受重翻影响 ══════
    def test_switch_page_then_retranslate_keeps_selection(self):
        win = self._window()
        win.switch_page("tools")
        set_language("en")
        checked = [k for k, b in win.nav_buttons if b.isChecked()]
        self.assertEqual(checked, ["tools"])
        self.assertIs(win.content.currentWidget(), win.pages["tools"])


class TestMainWindowSourceGuard(unittest.TestCase):
    """源码级守卫：__init__ 里绝不能把 `_` 当循环/赋值目标。

    HEAD 版就是 `for key, _ in self.nav_items` + `_("app.title")` 组合，
    编译期把 `_` 判成局部变量，实例化第一行就 UnboundLocalError。
    这类缺陷不会报语法错，只能靠守卫拦住。
    """

    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(MAIN_WINDOW_SRC.read_text(encoding="utf-8"))

    def _main_window_init(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ClassDef) and node.name == "MainWindow":
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                        return item
        raise AssertionError("ui/main_window.py 里找不到 MainWindow.__init__")

    def test_no_underscore_shadowing_in_init(self):
        init = self._main_window_init()
        offenders = []
        for node in ast.walk(init):
            if isinstance(node, ast.For):
                for sub in ast.walk(node.target):
                    if isinstance(sub, ast.Name) and sub.id == "_":
                        offenders.append(f"L{node.lineno} for 目标")
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    for sub in ast.walk(tgt):
                        if isinstance(sub, ast.Name) and sub.id == "_":
                            offenders.append(f"L{node.lineno} 赋值目标")
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                                   ast.GeneratorExp)):
                for gen in node.generators:
                    for sub in ast.walk(gen.target):
                        if isinstance(sub, ast.Name) and sub.id == "_":
                            offenders.append(f"L{node.lineno} 推导式目标")
        self.assertEqual(
            offenders, [],
            "MainWindow.__init__ 里不能用 `_` 作循环/赋值/推导式目标，"
            f"否则整个函数内的 _() 翻译调用会 UnboundLocalError：{offenders}",
        )

    def test_imports_i18n_helpers(self):
        names = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.name)
        self.assertIn("_", names, "必须 from core.i18n import _")
        self.assertIn("register_listener", names,
                      "必须 from core.i18n import register_listener")

    def test_window_title_is_translated(self):
        """setWindowTitle 必须走 _("app.title")，不能是硬编码中文。"""
        found = False
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "setWindowTitle"):
                continue
            if not node.args:
                continue
            arg = node.args[0]
            if (isinstance(arg, ast.Call)
                    and isinstance(arg.func, ast.Name) and arg.func.id == "_"
                    and arg.args and isinstance(arg.args[0], ast.Constant)
                    and arg.args[0].value == "app.title"):
                found = True
        self.assertTrue(found, 'setWindowTitle 必须是 _("app.title")')

    def test_no_hardcoded_nav_chinese(self):
        """nav_items 的 label 不能是硬编码中文常量。"""
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Assign):
                continue
            targets = [
                t.attr for t in node.targets if isinstance(t, ast.Attribute)
            ]
            if "nav_items" not in targets:
                continue
            for elt in ast.walk(node.value):
                if isinstance(elt, ast.Tuple) and len(elt.elts) == 2:
                    label = elt.elts[1]
                    if isinstance(label, ast.Constant) and isinstance(label.value, str):
                        self.assertFalse(
                            _has_cjk(label.value),
                            f"nav_items 的 label 是硬编码中文：{label.value!r}，"
                            "应改为 _(\"nav.xxx\")",
                        )


if __name__ == "__main__":
    unittest.main()
