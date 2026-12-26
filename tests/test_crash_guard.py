"""崩溃兜底与环境自检的回归测试（第 70 轮）。

两个目标：
1. 未捕获异常不能静默消失 —— 必须有日志、能弹提示、钩子本身不能二次崩；
2. 环境自检只读、不阻断启动，且能把「别人机器上跑不起来」的原因写进日志。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import crash_guard, selfcheck  # noqa: E402


class TestCrashGuard(unittest.TestCase):
    def setUp(self):
        # 还原现场，避免污染其它用例
        self._orig = (sys.excepthook, getattr(sys, "threading", None))
        self.addCleanup(self._restore)

    def _restore(self):
        import importlib
        importlib.reload(crash_guard)
        crash_guard._installed = False
        crash_guard._app = None

    def test_install_is_idempotent(self):
        crash_guard._installed = False
        crash_guard.install()
        first = sys.excepthook
        crash_guard.install()
        self.assertIs(sys.excepthook, first)

    def test_main_hook_logs_traceback(self):
        with patch.object(crash_guard, "_log") as log, \
                patch.object(crash_guard, "_notify") as notify:
            try:
                raise ValueError("boom")
            except ValueError:
                crash_guard._main_hook(*sys.exc_info())
        text = log.call_args[0][0]
        self.assertIn("未捕获异常", text)
        self.assertIn("ValueError", text)
        self.assertIn("boom", text)
        self.assertIn("Traceback", text)
        notify.assert_called_once()

    def test_notify_without_app_is_silent(self):
        crash_guard._app = None
        crash_guard._notify("t", "b", "p")     # 不应抛

    def test_thread_hook_ignores_system_exit(self):
        args = MagicMock()
        args.exc_type = SystemExit
        with patch.object(crash_guard, "_log") as log:
            crash_guard._thread_hook(args)
        log.assert_not_called()

    def test_thread_hook_logs_other_errors(self):
        args = MagicMock()
        args.exc_type = RuntimeError
        args.exc_value = RuntimeError("x")
        args.exc_traceback = None
        args.thread = MagicMock(name="worker")
        with patch.object(crash_guard, "_log") as log:
            crash_guard._thread_hook(args)
        self.assertIn("后台线程", log.call_args[0][0])

    def test_log_falls_back_when_logger_broken(self):
        with patch("core.logger.Logger.error", side_effect=RuntimeError("no logger")):
            ok = crash_guard._log("x")      # 不应抛
        self.assertIn(ok, (True, False))


class TestSelfCheck(unittest.TestCase):
    def test_collect_has_required_keys(self):
        info = selfcheck.collect()
        for key in ("os", "python", "frozen", "admin", "powershell",
                    "monitors", "data_dir", "data_writable"):
            self.assertIn(key, info)

    def test_run_does_not_raise(self):
        with patch.object(selfcheck, "Logger"):
            info, problems = selfcheck.run()
        self.assertIsInstance(info, dict)
        self.assertIsInstance(problems, list)

    def test_no_monitor_is_reported(self):
        with patch.object(selfcheck, "Logger"), \
                patch.object(selfcheck, "_monitor_count", return_value=0):
            _info, problems = selfcheck.run()
        self.assertTrue(any("没有检测到" in p for p in problems), problems)

    def test_readonly_data_dir_is_reported(self):
        with patch.object(selfcheck, "Logger"), \
                patch.object(selfcheck, "_data_dir_status",
                             return_value=("C:/ro", False)):
            _info, problems = selfcheck.run()
        self.assertTrue(any("不可写" in p for p in problems), problems)

    def test_missing_powershell_is_reported(self):
        with patch.object(selfcheck, "Logger"), \
                patch.object(selfcheck, "_has_powershell", return_value=""):
            _info, problems = selfcheck.run()
        self.assertTrue(any("PowerShell" in p for p in problems), problems)

    def test_monitor_count_returns_int(self):
        self.assertIsInstance(selfcheck._monitor_count(), int)

    def test_admin_probe_returns_bool(self):
        self.assertIsInstance(selfcheck._is_admin(), bool)

    def test_os_version_non_empty(self):
        self.assertTrue(selfcheck._os_version())


if __name__ == "__main__":
    unittest.main()
