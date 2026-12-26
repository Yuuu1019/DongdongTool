"""显示器保护回归测试（演练模式 DONGYU_DRY_RUN）。

背景（真实事故，2026-10-17 04:29）：
自动化测试跑的是**真的** ActionExecutor 线程。线程的生命周期比
`with patch("core.sys_settings.set_resolution", ...)` 长——测试在
`app.exec()` 返回后就退出了 with 块，仍活着的线程于是拿着真实的
core.sys_settings 去改开发者的显示器，把它切成了 1920x1080@60Hz。
（60Hz 是旧实现 hz=None 命中枚举第一个模式的结果，312a60a 已修。）

防线一：`core/executor.py` 的演练模式——DONGYU_DRY_RUN=1 时，
        所有会写真实显示设置的动作（分辨率 / ICC / 监视器启停 / 自动恢复）
        一律跳过并记录日志，其余逻辑照旧。
防线二：`tests/test_automation_flow.py` 在撤掉 mock 之前必须等线程结束
        （_wait_executors_idle），本文件断言这条约定仍然存在。

本文件只做「不写真实显示器」的验证，不验证视觉或业务效果。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import executor as ex_mod  # noqa: E402
from core.executor import ActionExecutor  # noqa: E402


def _executor():
    return ActionExecutor([], profile_name="测试", profile_id="T1")


class TestDryRunProtectsDisplay(unittest.TestCase):
    """演练模式下，任何写显示器的动作都不许碰到真实接口。"""

    def setUp(self):
        self._old = os.environ.get("DONGYU_DRY_RUN")
        os.environ["DONGYU_DRY_RUN"] = "1"
        self.calls = []

    def tearDown(self):
        if self._old is None:
            os.environ.pop("DONGYU_DRY_RUN", None)
        else:
            os.environ["DONGYU_DRY_RUN"] = self._old

    def test_resolution_action_does_not_write(self):
        ex = _executor()
        with patch.object(ex_mod.sys_settings, "set_resolution",
                          side_effect=lambda *a, **k: self.calls.append(a)):
            ok, msg = ex._do_resolution("1920x1080")
        self.assertEqual(self.calls, [], "演练模式不得调用 set_resolution")
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)

    def test_icc_action_does_not_write(self):
        ex = _executor()
        with patch.object(ex_mod.sys_settings, "set_icc",
                          side_effect=lambda *a, **k: self.calls.append(a)):
            ok, msg = ex._do_icc("on")
        self.assertEqual(self.calls, [], "演练模式不得调用 set_icc")
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)

    def test_monitor_action_does_not_run_powershell(self):
        ex = _executor()
        with patch.object(ex_mod.subprocess, "run",
                          side_effect=AssertionError("不该调用 PowerShell")):
            ok, msg = ex._do_monitor("enable")
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)

    def test_auto_restore_is_skipped(self):
        ex = _executor()
        with patch.object(ex_mod.SnapshotStore, "restore_for_profile",
                          side_effect=AssertionError("不该真的恢复")) as m:
            ex._do_auto_restore()
        self.assertFalse(m.called)

    def test_normal_mode_still_writes(self):
        """对照：不设演练模式时，行为必须和以前一致（真的会写）。

        这条同时防止"把演练模式写成永久开关"——默认必须是真写，
        否则用户点了应用却什么都没发生。
        """
        os.environ.pop("DONGYU_DRY_RUN", None)
        ex = _executor()
        with patch.object(ex_mod.sys_settings, "get_current_resolution",
                          return_value={"w": 2560, "h": 1440, "hz": 180,
                                        "bpp": 32}), \
             patch.object(ex_mod.sys_settings, "preferred_hz",
                          return_value=180), \
             patch.object(ex_mod.sys_settings, "set_resolution",
                          return_value=(True, "已切换到 1920x1080@180Hz")) as m:
            ok, msg = ex._do_resolution("1920x1080")
        self.assertTrue(ok)
        self.assertTrue(m.called, "非演练模式必须真正调用写入接口")


class TestFlowTestsWaitForThreads(unittest.TestCase):
    """契约检查：流程测试必须等执行器线程结束再撤 mock。"""

    def test_helper_exists(self):
        from tests.test_automation_flow import TestAutomationFlow
        self.assertTrue(
            hasattr(TestAutomationFlow, "_wait_executors_idle"),
            "test_automation_flow 必须有 _wait_executors_idle，"
            "否则 mock 撤掉后线程会打到真实显示器"
        )

    def test_flow_tests_call_the_helper(self):
        import inspect
        from tests.test_automation_flow import TestAutomationFlow
        for name in ("test_enter_changes_exit_restores",
                     "test_queued_exit_still_restores"):
            src = inspect.getsource(getattr(TestAutomationFlow, name))
            self.assertIn("_wait_executors_idle", src,
                          f"{name} 必须在撤 mock 前等待线程结束")


if __name__ == "__main__":
    unittest.main()
