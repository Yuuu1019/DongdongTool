"""窗口圆角（ui/win_corners.py）回归测试。

只测判定逻辑与"取不到句柄时的安全退出"：
真实 DWM / SetWindowRgn 调用需要真窗口，在 offscreen 下拿不到有效句柄，
这里全部用替身，不碰真实显示器。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from ui import win_corners  # noqa: E402


class _NoWinId:
    """连 winId 都没有的假对象：用于验证安全退出。"""


class TestVersionGate(unittest.TestCase):
    def test_windows_build_is_int(self):
        self.assertIsInstance(win_corners.windows_build(), int)

    def test_supported_requires_22000(self):
        with patch.object(win_corners, "windows_build", return_value=19045):
            self.assertFalse(win_corners.dwm_round_supported())
        with patch.object(win_corners, "windows_build", return_value=21999):
            self.assertFalse(win_corners.dwm_round_supported())
        with patch.object(win_corners, "windows_build", return_value=22000):
            self.assertTrue(win_corners.dwm_round_supported())
        with patch.object(win_corners, "windows_build", return_value=26100):
            self.assertTrue(win_corners.dwm_round_supported())

    def test_non_windows_returns_zero(self):
        with patch.object(win_corners.sys, "platform", "linux"):
            self.assertEqual(win_corners.windows_build(), 0)


class TestSafeExit(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def test_apply_false_without_winid(self):
        self.assertFalse(win_corners.apply(_NoWinId()))

    def test_apply_does_not_raise_on_broken_winid(self):
        class _Boom:
            def winId(self):
                raise RuntimeError("no window")

        self.assertFalse(win_corners.apply(_Boom()))

    def test_apply_false_on_offscreen_widget(self):
        w = QWidget()
        self.addCleanup(w.deleteLater)
        # offscreen 平台下 winId 存在但不代表真实窗口，只要不抛异常即可
        self.assertIsInstance(win_corners.apply(w), bool)

    def test_install_returns_bool(self):
        w = QWidget()
        self.addCleanup(w.deleteLater)
        self.assertIsInstance(win_corners.install(w), bool)


class TestWin10Fallback(unittest.TestCase):
    """Win10 没有 DWM 属性：必须挂 resize 监听重算区域。"""

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def test_install_hooks_watcher_only_on_win10(self):
        w = QWidget()
        self.addCleanup(w.deleteLater)
        with patch.object(win_corners, "dwm_round_supported", return_value=False), \
                patch.object(win_corners, "_apply_region", return_value=True):
            ok = win_corners.install(w)
        self.assertTrue(ok)
        self.assertTrue(hasattr(w, "_win_corners_watcher"))

    def test_install_no_watcher_on_win11(self):
        w = QWidget()
        self.addCleanup(w.deleteLater)
        with patch.object(win_corners, "dwm_round_supported", return_value=True), \
                patch.object(win_corners, "_apply_dwm", return_value=True):
            ok = win_corners.install(w)
        self.assertTrue(ok)
        self.assertFalse(hasattr(w, "_win_corners_watcher"))

    def test_maximized_window_clears_region(self):
        """最大化时不能保留圆角区域，否则屏幕四角会被切掉。"""
        w = QWidget()
        self.addCleanup(w.deleteLater)
        with patch.object(w, "isMaximized", return_value=True), \
                patch.object(win_corners, "_clear_region") as clear:
            ok = win_corners._apply_region(w, 12345, 8)
        self.assertTrue(ok)
        clear.assert_called_once_with(12345)


class TestRadiusToken(unittest.TestCase):
    def test_default_radius_matches_system(self):
        # Windows 11 系统窗口圆角是 8px，保持一致才不像"自己画的"
        self.assertEqual(win_corners.CORNER_RADIUS, 8)

    def test_dwm_constants(self):
        self.assertEqual(win_corners._DWMWA_WINDOW_CORNER_PREFERENCE, 33)
        self.assertEqual(win_corners._DWMWCP_ROUND, 2)


if __name__ == "__main__":
    unittest.main()
