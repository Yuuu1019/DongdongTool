"""启动引导逻辑测试：黑窗口消除（pythonw 重拉）+ Qt 噪声过滤。

这些逻辑此前无法在 headless 验证（沙箱无 PySide6），导致「黑窗口没消失」
反复修不好。本测试在真实环境（Python3 + PySide6）下覆盖决策分支。
"""
import os
import sys
import unittest
from unittest import mock

from PySide6.QtCore import QtMsgType

import main


class TestFindPythonw(unittest.TestCase):
    def test_finds_in_sys_prefix(self):
        with mock.patch.object(sys, "prefix", "C:/py311"), \
             mock.patch.object(sys, "base_prefix", "C:/py311"), \
             mock.patch.object(sys, "executable", "C:/py311/python.exe"), \
             mock.patch("os.path.exists",
                        lambda p: p.replace("/", "\\").endswith(
                            "py311\\pythonw.exe")):
            found = main._find_pythonw()
        self.assertIsNotNone(found)
        self.assertTrue(found.replace("/", "\\").endswith("py311\\pythonw.exe"))

    def test_returns_none_when_missing(self):
        with mock.patch.object(sys, "prefix", "C:/x"), \
             mock.patch.object(sys, "base_prefix", "C:/x"), \
             mock.patch.object(sys, "executable", "C:/x/python.exe"), \
             mock.patch("os.path.exists", return_value=False):
            self.assertIsNone(main._find_pythonw())


class TestRelaunch(unittest.TestCase):
    def _patch_exec(self, exe):
        return mock.patch.object(sys, "executable", exe)

    def test_skips_under_pythonw(self):
        with self._patch_exec("C:/py/pythonw.exe"), \
             mock.patch.object(main.ctypes.windll.shell32,
                               "ShellExecuteW") as se, \
             mock.patch.object(sys, "exit") as ex:
            main._relaunch_with_pythonw()
        se.assert_not_called()
        ex.assert_not_called()

    def test_skips_when_console_flag_set(self):
        saved = dict(os.environ)
        os.environ["DONGYU_CONSOLE"] = "1"
        try:
            with self._patch_exec("C:/py/python.exe"), \
                 mock.patch.object(main.ctypes.windll.shell32,
                                   "ShellExecuteW") as se, \
                 mock.patch.object(sys, "exit") as ex:
                main._relaunch_with_pythonw()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        se.assert_not_called()
        ex.assert_not_called()

    def test_triggers_relaunch(self):
        saved = dict(os.environ)
        os.environ.pop("DONGYU_CONSOLE", None)
        try:
            with self._patch_exec("C:/py/python.exe"), \
                 mock.patch.object(main, "_find_pythonw",
                                   return_value="C:/py/pythonw.exe"), \
                 mock.patch.object(
                     main.ctypes.windll.shell32, "ShellExecuteW",
                     return_value=42) as se, \
                 mock.patch.object(sys, "exit") as ex:
                main._relaunch_with_pythonw()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        se.assert_called_once()
        ex.assert_called_once_with(0)

    def test_no_relaunch_when_pythonw_missing(self):
        with self._patch_exec("C:/py/python.exe"), \
             mock.patch.object(main, "_find_pythonw", return_value=None), \
             mock.patch.object(main.ctypes.windll.shell32,
                               "ShellExecuteW") as se, \
             mock.patch.object(sys, "exit") as ex:
            main._relaunch_with_pythonw()
        se.assert_not_called()
        ex.assert_not_called()


class TestQtMessageFilter(unittest.TestCase):
    def test_suppresses_layered_noise(self):
        buf = []
        with mock.patch.object(sys, "stderr") as s:
            s.write = lambda t: buf.append(t)
            main._qt_message_filter(
                QtMsgType.QtWarningMsg, None,
                "UpdateLayeredWindowIndirect failed for ptDst=(1,1) "
                "size=(440x236), dirty=(194x103 -3, 154) (参数错误。)")
        self.assertEqual(buf, [])

    def test_passes_through_real_warning(self):
        buf = []
        with mock.patch.object(sys, "stderr") as s:
            s.write = lambda t: buf.append(t)
            main._qt_message_filter(
                QtMsgType.QtWarningMsg, None,
                "QSocketNotifier: Invalid socket 5")
        self.assertEqual(buf, ["[Qt] QSocketNotifier: Invalid socket 5\n"])


if __name__ == "__main__":
    unittest.main()
