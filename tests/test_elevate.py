"""core/elevate：权限检测与「以管理员重启」参数拼装（全部 mock，不弹 UAC）。"""

import sys
import unittest
from unittest.mock import patch

from core import elevate


class TestIsAdmin(unittest.TestCase):
    def test_returns_bool(self):
        self.assertIsInstance(elevate.is_admin(), bool)


class TestLaunchTarget(unittest.TestCase):
    def test_frozen_uses_exe_itself(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", r"C:/App/咚咚游戏助手.exe"), \
                patch.object(sys, "argv", ["x", "--monitor-watchdog"]):
            exe, params = elevate._launch_target()
        self.assertEqual(exe, r"C:/App/咚咚游戏助手.exe")
        self.assertIn('"--monitor-watchdog"', params,
                      "重启后必须保留原参数")

    def test_source_mode_uses_script(self):
        with patch.object(sys, "frozen", False, create=True), \
                patch.object(sys, "argv", ["main.py"]):
            exe, params = elevate._launch_target()
        self.assertTrue(params.endswith("main.py\"") or params.endswith("main.py"))
        self.assertTrue(exe.lower().endswith(("pythonw.exe", "python.exe")))


class TestRelaunchAsAdmin(unittest.TestCase):
    def test_success_when_shell_execute_returns_gt32(self):
        with patch.object(elevate.ctypes.windll.shell32, "ShellExecuteW",
                          return_value=33) as shell:
            self.assertTrue(elevate.relaunch_as_admin())
        self.assertEqual(shell.call_args.args[1], "runas")

    def test_failure_when_cancelled(self):
        with patch.object(elevate.ctypes.windll.shell32, "ShellExecuteW",
                          return_value=5):
            self.assertFalse(elevate.relaunch_as_admin())

    def test_exception_returns_false(self):
        with patch.object(elevate.ctypes.windll.shell32, "ShellExecuteW",
                          side_effect=OSError("boom")):
            self.assertFalse(elevate.relaunch_as_admin())


if __name__ == "__main__":
    unittest.main()
