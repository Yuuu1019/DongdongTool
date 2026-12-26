"""
ICC 滤镜页接线回归测试（源码 AST 级，不实例化 GUI）

背景：第 27 轮把 ICC 滤镜页接线（import + 侧边栏 nav + pages）通过 blob 级
部分暂存提交进 HEAD，但用户工作区的 ui/main_window.py 是基于更早版本
另加自己的图标重构（core.app_icon.load_app_icon），三行接线不在其中，
导致本地运行侧边栏根本没有「ICC 滤镜」入口——模块"没有出现"。

本测试锁死接线三件套，任何一轮改动/回退弄丢接线都会在这里变红。
全程只读源码与 import，不创建窗口、不触碰系统色彩设置。
"""

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

MAIN_WINDOW = Path(__file__).resolve().parent.parent / "ui" / "main_window.py"
NAV_BAR = Path(__file__).resolve().parent.parent / "ui" / "nav_bar.py"
ICC_PAGE = Path(__file__).resolve().parent.parent / "ui" / "pages" / "icc_filter_page.py"
ICC_LIB = Path(__file__).resolve().parent.parent / "core" / "icc_library.py"


def _assign_target_names(node):
    """收集赋值目标名：兼容 x = ... 与 self.x = ... 两种形态。"""
    names = set()
    for t in node.targets:
        if isinstance(t, ast.Name):
            names.add(t.id)
        elif isinstance(t, ast.Attribute):
            names.add(t.attr)
    return names


def _is_icc_nav_label(node):
    """nav_items 里 ICC 入口的 label 是否成立。

    第 51 轮起 label 走 i18n，源码形态从常量 "ICC滤镜" 变成 `_("nav.iccfilter")`。
    两种形态都算接线正确：只要用户最终看到的仍是 ICC 滤镜入口。
    """
    if isinstance(node, ast.Constant):
        return node.value == "ICC滤镜"
    if (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == "_"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)):
        return node.args[0].value == "nav.iccfilter"
    return False


def _nav_keys_from_layout(tree):
    """从 ui/nav_bar.py 的 NAV_LAYOUT 收集导航 key。

    第 52 轮起导航结构是数据驱动的（NAV_LAYOUT = [(分组键, [(页面 key, 图标)])]），
    main_window 的 nav_items 由它派生，不再是源码里的字面量列表。
    接线守卫因此改成读这份唯一事实来源——守卫的目的（ICC 入口不能丢）不变。
    """
    keys = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if "NAV_LAYOUT" not in _assign_target_names(node):
            continue
        for elt in ast.walk(node.value):
            if isinstance(elt, ast.Tuple) and len(elt.elts) == 2:
                head, body = elt.elts
                if isinstance(head, ast.Constant) and isinstance(head.value, str):
                    # 首页分组无标题（head == ""）也属于导航；旧解析漏掉它会误报。
                    if head.value == "" or head.value.startswith("nav."):
                        for item in ast.walk(body):
                            if isinstance(item, ast.Tuple) and item.elts:
                                first = item.elts[0]
                                if isinstance(first, ast.Constant):
                                    keys.add(first.value)
    return keys


class TestIccFilterWiring(unittest.TestCase):
    """主窗口必须把 ICC 滤镜页接进侧边栏与内容区。"""

    @classmethod
    def setUpClass(cls):
        cls.source = MAIN_WINDOW.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.nav_tree = ast.parse(NAV_BAR.read_text(encoding="utf-8"))

    def _nav_keys(self):
        """侧栏导航 key：优先取 nav_bar.NAV_LAYOUT，兼容 main_window 里的字面量。"""
        keys = _nav_keys_from_layout(self.nav_tree)
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Assign):
                continue
            if "nav_items" not in _assign_target_names(node):
                continue
            for elt in ast.walk(node.value):
                if isinstance(elt, ast.Tuple) and len(elt.elts) == 2:
                    if isinstance(elt.elts[0], ast.Constant):
                        keys.add(elt.elts[0].value)
        return keys

    def _imported_names(self):
        names = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name)
        return names

    def test_imports_icc_filter_page(self):
        self.assertIn(
            "IccFilterPage", self._imported_names(),
            "ui/main_window.py 必须 import IccFilterPage，否则页面无法实例化",
        )

    def test_nav_contains_iccfilter(self):
        # 侧栏导航里必须存在 ICC 滤镜入口（NAV_LAYOUT 或 nav_items 都算）
        self.assertIn(
            "iccfilter", self._nav_keys(),
            "侧栏导航必须包含 ICC 滤镜入口（ui/nav_bar.py 的 NAV_LAYOUT），"
            "否则用户在界面看不到 ICC 滤镜入口",
        )
        # 文案仍必须走 i18n，且英文非空
        from core.i18n import _STRINGS
        self.assertIn("nav.iccfilter", _STRINGS)

    def test_nav_iccfilter_label_key_exists(self):
        """走 i18n 形式时，nav.iccfilter 键必须真实存在于键表（防改成不存在的 key）。"""
        from core.i18n import _STRINGS
        self.assertIn("nav.iccfilter", _STRINGS)
        self.assertTrue(_STRINGS["nav.iccfilter"]["en"].strip())

    def test_pages_contains_iccfilter(self):
        # pages 字典必须把 "iccfilter" 映射到 IccFilterPage()
        found = False
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Assign):
                continue
            if "pages" not in _assign_target_names(node):
                continue
            for key, value in zip(node.value.keys, node.value.values):
                if (isinstance(key, ast.Constant) and key.value == "iccfilter"
                        and isinstance(value, ast.Call)
                        and isinstance(value.func, ast.Name)
                        and value.func.id == "IccFilterPage"):
                    found = True
        self.assertTrue(
            found,
            "pages 字典必须包含 \"iccfilter\": IccFilterPage()，"
            "否则 switch_page(\"iccfilter\") 会 KeyError",
        )

    def test_nav_and_pages_keys_consistent(self):
        """导航的每个 key 都必须在 pages 里有对应项（防新增导航漏接线）。"""
        nav_keys = self._nav_keys()
        page_keys = set()
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Assign):
                continue
            if "pages" not in _assign_target_names(node):
                continue
            for key in node.value.keys:
                if isinstance(key, ast.Constant):
                    page_keys.add(key.value)
        self.assertTrue(nav_keys, "没能从 NAV_LAYOUT / nav_items 解析出导航 key")
        self.assertEqual(nav_keys, page_keys,
                         f"导航与 pages 键集合不一致：{nav_keys} vs {page_keys}")

    def test_page_and_service_modules_exist(self):
        self.assertTrue(ICC_PAGE.exists(), "ui/pages/icc_filter_page.py 必须存在")
        self.assertTrue(ICC_LIB.exists(), "core/icc_library.py 必须存在")

    def test_icc_filter_page_importable(self):
        import importlib
        mod = importlib.import_module("ui.pages.icc_filter_page")
        self.assertTrue(hasattr(mod, "IccFilterPage"))


if __name__ == "__main__":
    unittest.main()
