"""显示器看门狗回归测试（第 69 轮）。

「禁用监视器」是整套功能里唯一可能让人黑屏到重启都救不回来的操作
（禁的是 PnP 设备，重启后设备仍是禁用状态）。三道防线必须都在：
  1) 禁用前清单落盘，写不进去就不许禁用；
  2) 禁用后起独立看门狗，超时自动恢复；
  3) 程序启动时发现清单还在，先恢复再说。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import monitor_watchdog as mw  # noqa: E402


class TestPendingFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = patch.object(mw, "_path", return_value=str(self.tmp / "monitor_pending.json"))
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_mark_then_load(self):
        self.assertTrue(mw.mark_pending(["DISPLAY\\A\\1", "DISPLAY\\B\\2"]))
        data = mw.load_pending()
        self.assertEqual(data["instance_ids"], ["DISPLAY\\A\\1", "DISPLAY\\B\\2"])
        self.assertIn("token", data)
        self.assertIn("created_at", data)

    def test_clear(self):
        mw.mark_pending(["x"])
        mw.clear_pending()
        self.assertIsNone(mw.load_pending())

    def test_load_missing_returns_none(self):
        self.assertIsNone(mw.load_pending())

    def test_corrupt_returns_none(self):
        (self.tmp / "monitor_pending.json").write_text("{broken", encoding="utf-8")
        self.assertIsNone(mw.load_pending())

    def test_no_config_dir_refuses(self):
        """配置目录不可用时必须拒绝落盘（调用方据此放弃禁用）。"""
        with patch.object(mw, "_path", return_value=""):
            self.assertFalse(mw.mark_pending(["x"]))


class TestWatchdogDecision(unittest.TestCase):
    """看门狗醒来时：清单还在且 token 一致 → 恢复；否则什么都不做。"""

    def _run(self, pending_after, enable_ok=True):
        pending_before = {"token": "abc", "instance_ids": ["x"]}
        with patch.object(mw, "load_pending", side_effect=[pending_before, pending_after]), \
                patch.object(mw, "Logger"), \
                patch.object(mw, "enable_all_monitors",
                             return_value=(enable_ok, "ok")) as enable, \
                patch.object(mw, "clear_pending") as clear, \
                patch.object(mw.time, "sleep"):
            rc = mw.run_watchdog_cli(["exe", "--monitor-watchdog", "1"])
        return rc, enable, clear

    def test_restores_when_pending_remains(self):
        rc, enable, clear = self._run({"token": "abc", "instance_ids": ["x"]})
        enable.assert_called_once()
        clear.assert_called_once()
        self.assertEqual(rc, 0)

    def test_skips_when_main_program_cleared(self):
        rc, enable, clear = self._run(None)
        enable.assert_not_called()
        self.assertEqual(rc, 0)

    def test_skips_when_token_changed(self):
        """主程序又发起了一次新的禁用 → 旧看门狗不该插手。"""
        rc, enable, _clear = self._run({"token": "other"})
        enable.assert_not_called()

    def test_reports_failure_code(self):
        rc, enable, clear = self._run({"token": "abc"}, enable_ok=False)
        enable.assert_called_once()
        clear.assert_not_called()
        self.assertEqual(rc, 1)


class TestStartupRecovery(unittest.TestCase):
    def test_no_pending_is_noop(self):
        with patch.object(mw, "load_pending", return_value=None), \
                patch.object(mw, "enable_all_monitors") as enable:
            ok, msg = mw.recover_on_startup()
        self.assertFalse(ok)
        self.assertEqual(msg, "")
        enable.assert_not_called()

    def test_pending_triggers_enable(self):
        with patch.object(mw, "load_pending", return_value={"token": "t"}), \
                patch.object(mw, "Logger"), \
                patch.object(mw, "enable_all_monitors", return_value=(True, "ok")), \
                patch.object(mw, "clear_pending") as clear:
            ok, msg = mw.recover_on_startup()
        self.assertTrue(ok)
        self.assertIn("已自动", msg)
        clear.assert_called_once()

    def test_failure_keeps_pending(self):
        with patch.object(mw, "load_pending", return_value={"token": "t"}), \
                patch.object(mw, "Logger"), \
                patch.object(mw, "enable_all_monitors", return_value=(False, "拒绝")), \
                patch.object(mw, "clear_pending") as clear:
            ok, _msg = mw.recover_on_startup()
        self.assertFalse(ok)
        clear.assert_not_called()


class TestSpawnCommand(unittest.TestCase):
    def test_frozen_uses_self_exe(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", r"C:\app\咚咚游戏助手.exe"):
            cmd = mw._watchdog_cmd()
        self.assertEqual(cmd, [r"C:\app\咚咚游戏助手.exe", "--monitor-watchdog"])

    def test_source_uses_main_py(self):
        with patch.object(sys, "frozen", False, create=True):
            cmd = mw._watchdog_cmd()
        self.assertTrue(cmd[1].endswith("main.py"))
        self.assertEqual(cmd[2], "--monitor-watchdog")


class TestExecutorIntegration(unittest.TestCase):
    """第 92 轮：禁用不再依赖 pending 文件，也不再起看门狗。"""

    def test_disable_does_not_need_marker(self):
        from core.executor import ActionExecutor
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
                patch.object(mw, "list_active_monitors",
                             side_effect=[["DISPLAY\\A"], []]), \
                patch("core.executor.proc_text.run_text",
                      return_value=(0, "", "")):
            ok, msg = ex._do_monitor("disable")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "监视器已禁用")

    def test_disable_does_not_start_watchdog(self):
        from core.executor import ActionExecutor
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
                patch.object(mw, "list_active_monitors",
                             side_effect=[["DISPLAY\\A"], []]), \
                patch.object(mw, "start_watchdog") as start, \
                patch.object(mw, "mark_pending") as mark, \
                patch("core.executor.proc_text.run_text",
                      return_value=(0, "", "")):
            ok, _msg = ex._do_monitor("disable")
        self.assertTrue(ok)
        start.assert_not_called()
        mark.assert_not_called()

    def test_enable_clears_marker(self):
        from core.executor import ActionExecutor
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
                patch.object(mw, "clear_pending") as clear, \
                patch.object(mw, "disabled_monitor_ids",
                             side_effect=[["A"], []]), \
                patch("core.executor.proc_text.run_text", return_value=(0, "", "")):
            ok, _msg = ex._do_monitor("enable")
        self.assertTrue(ok)
        clear.assert_called_once()


class TestEnableAllMonitors(unittest.TestCase):
    """启用显示器：只看最终状态，不被命令的 stderr 噪声带偏。

    第 89 轮真机事故：旧命令把 Error/Unknown/Degraded 全交给 Enable-PnpDevice，
    虚拟显示器驱动报「常规故障」，整条自动化就判「监视器启用失败」。
    """

    def test_script_targets_disabled_only(self):
        self.assertIn("Problem -eq 22", mw.ENABLE_SCRIPT)
        self.assertNotIn("Unknown", mw.ENABLE_SCRIPT)
        self.assertNotIn("Degraded", mw.ENABLE_SCRIPT)

    def test_none_disabled_is_success_without_running(self):
        with patch.object(mw, "disabled_monitor_ids", return_value=[]), \
                patch.object(mw, "_run_ps") as run:
            ok, msg = mw.enable_all_monitors()
        self.assertTrue(ok)
        self.assertIn("没有需要启用", msg)
        run.assert_not_called()

    def test_success_when_none_remain(self):
        with patch.object(mw, "disabled_monitor_ids",
                          side_effect=[["A"], []]), \
                patch.object(mw, "_run_ps", return_value=(0, "", "")) as run:
            ok, msg = mw.enable_all_monitors()
        self.assertTrue(ok)
        self.assertIn("已启用", msg)
        run.assert_called_once()

    def test_stderr_noise_does_not_fake_failure(self):
        with patch.object(mw, "disabled_monitor_ids",
                          side_effect=[["A"], []]), \
                patch.object(mw, "_run_ps",
                             return_value=(0, "", "Enable-PnpDevice : 常规故障")):
            ok, msg = mw.enable_all_monitors()
        self.assertTrue(ok, msg)

    def test_still_disabled_reports_failure(self):
        with patch.object(mw, "disabled_monitor_ids",
                          side_effect=[["A"], ["A"]]), \
                patch.object(mw, "_run_ps", return_value=(0, "", "")):
            ok, msg = mw.enable_all_monitors()
        self.assertFalse(ok)
        self.assertIn("未能启用", msg)


if __name__ == "__main__":
    unittest.main()
