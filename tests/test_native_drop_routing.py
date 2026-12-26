"""
跨权限（UIPI）拖放放行：core.native_drop.allow_drop_for_hwnd + main_window._on_native_drop 路由。

- core.native_drop：用 stub 的 ctypes 绑定验证 UIPI 放行（不调用 DragAcceptFiles，
  否则会覆盖 Qt 的 IDropTarget 导致 OLE 拖放失效 —— 这是此前多轮失效的根因）。
- _on_native_drop：拖入 .icc/.icm 即便不在 ICC 页也先切到该页并应用；
  非 .icc/.icm 文件则忽略（不切页、不应用）。

不实例化整个 MainWindow（避免拉起全部页面与 Qt 资源）。
"""

import unittest
from unittest import mock

import core.native_drop as nd


# ─────────────────────── core.native_drop（UIPI 放行） ───────────────────────

class TestAllowDrop(unittest.TestCase):
    def setUp(self):
        self._orig_ok = nd._OK
        self._orig_fn = nd._ChangeWindowMessageFilterEx
        nd._OK = True
        self.calls = []

        def _fake(h, m, f, p):
            # 注意：ctypes 数值对象在 Python3.14 下不能 int()（会抛 ValueError），
            # 用 .value 取出 Python 原生 int 再保存。
            self.calls.append((h, m.value, f, p))
            return 1
        nd._ChangeWindowMessageFilterEx = _fake

    def tearDown(self):
        nd._OK = self._orig_ok
        nd._ChangeWindowMessageFilterEx = self._orig_fn

    def test_allows_three_messages(self):
        # 必须放行 WM_DROPFILES(0x233)/WM_COPYDATA(0x4A)/0x49，且只用 ALLOW=1
        self.assertTrue(nd.allow_drop_for_hwnd(0x55))
        msgs = {c[1] for c in self.calls}
        self.assertEqual(msgs, {0x0233, 0x004A, 0x0049})
        self.assertEqual(len(self.calls), 3)  # 三个消息各放行一次

    def test_never_calls_drag_accept_files(self):
        # 关键回归：绝不能调用 DragAcceptFiles，否则覆盖 Qt 的 OLE 目标
        import sys
        if "core.native_drop" in sys.modules:
            # 探测模块内是否引入了 DragAcceptFiles 绑定
            self.assertFalse(
                hasattr(nd, "_DragAcceptFiles"),
                "native_drop 不应再绑定 DragAcceptFiles，会与 Qt OLE 冲突")

    def test_false_on_bad_hwnd(self):
        self.assertFalse(nd.allow_drop_for_hwnd(0))

    def test_returns_false_when_api_raises(self):
        with mock.patch.object(nd, "_ChangeWindowMessageFilterEx",
                               side_effect=OSError("x")):
            self.assertFalse(nd.allow_drop_for_hwnd(0x55))

    def test_is_supported_reflects_platform(self):
        self.assertIsInstance(nd.is_supported(), bool)


# ─────────────────────── _on_native_drop 路由语义 ───────────────────────

class _FakePages:
    def __init__(self):
        self.iccfilter = mock.MagicMock()
        self.iccfilter._on_icc_files_dropped = mock.MagicMock()
        self.all = {"iccfilter": self.iccfilter}


class _FakeContent:
    def __init__(self, current):
        self._current = current

    def currentWidget(self):
        return self._current


class TestNativeDropRouting(unittest.TestCase):
    def _make_self(self, current_is_icc=True):
        s = mock.MagicMock()
        pages = _FakePages()
        s.pages = pages.all
        s.content = _FakeContent(
            pages.iccfilter if current_is_icc else object())
        s.switch_page = mock.MagicMock()
        return s, pages

    def test_routes_icc_to_visible_page(self):
        from ui import main_window
        s, pages = self._make_self(True)
        main_window.MainWindow._on_native_drop(
            s, ["C:/a.icc", "C:/b.txt", "C:/c.icm"])
        pages.iccfilter._on_icc_files_dropped.assert_called_once_with(
            ["C:/a.icc", "C:/c.icm"])
        s.switch_page.assert_not_called()  # 已在 ICC 页，无需切换

    def test_switches_to_icc_page_when_elsewhere(self):
        # 拖入 ICC 文件即便不在 ICC 页也先切到该页再应用（避免静默失效）
        from ui import main_window
        s, pages = self._make_self(False)
        main_window.MainWindow._on_native_drop(s, ["C:/a.icc"])
        s.switch_page.assert_called_once_with("iccfilter")
        pages.iccfilter._on_icc_files_dropped.assert_called_once_with(
            ["C:/a.icc"])

    def test_ignores_when_no_icc_file(self):
        from ui import main_window
        s, pages = self._make_self(True)
        main_window.MainWindow._on_native_drop(s, ["C:/a.txt", "C:/b.exe"])
        pages.iccfilter._on_icc_files_dropped.assert_not_called()


if __name__ == "__main__":
    unittest.main()
