"""
执行器测试：动作分发、参数校验、错误信息、汇总信号
（不接触真实系统设置/外部程序）
"""

import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QCoreApplication, Qt  # noqa: E402

from core import sys_settings  # noqa: E402
from core.executor import ActionExecutor  # noqa: E402
from core.snapshot import SnapshotStore  # noqa: E402
from core import proc_text  # noqa: E402
from core import icc_library  # noqa: E402


class TestExecutor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.ex = ActionExecutor([], silent=True)

    def test_display_names(self):
        self.assertEqual(ActionExecutor._display_name("resolution"), "改分辨率")
        self.assertEqual(ActionExecutor._display_name("cleanmem"), "清理内存")
        self.assertEqual(ActionExecutor._display_name("xyz"), "xyz")

    def test_unknown_action_type(self):
        ok, msg = self.ex._dispatch("不存在的动作", "")
        self.assertFalse(ok)
        self.assertIn("无法识别", msg)
        self.assertIn("设置", msg)   # 给用户可执行的建议

    def test_run_missing_path_message_friendly(self):
        # ★ 用户消息必须友好（说明发生了什么 + 用户能做什么），且不暴露完整路径
        ok, msg = self.ex._dispatch("run", r"Z:\不存在的程序.exe")
        self.assertFalse(ok)
        self.assertIn("找不到这个程序", msg)
        self.assertIn("不存在的程序.exe", msg)   # 仅文件名，便于用户核对
        self.assertIn("启动程序", msg)            # 给出可操作的提示
        self.assertNotIn("Z:\\", msg)            # 不暴露完整绝对路径

    def test_run_empty_path(self):
        ok, msg = self.ex._dispatch("run", "")
        self.assertFalse(ok)
        self.assertIn("未指定程序路径", msg)

    def test_kill_empty_name(self):
        ok, msg = self.ex._dispatch("kill", "")
        self.assertFalse(ok)
        self.assertIn("未指定进程名", msg)

    def test_sleep_invalid_param(self):
        ok, msg = self.ex._dispatch("sleep", "abc")
        self.assertFalse(ok)
        self.assertIn("数字", msg)
        self.assertIn("动作的参数", msg)

    def test_sleep_ok(self):
        # 极短等待，不卡测试
        ok, msg = self.ex._dispatch("sleep", "20")
        self.assertTrue(ok)

    def test_resolution_invalid_format(self):
        ok, msg = self.ex._dispatch("resolution", "abc")
        self.assertFalse(ok)
        self.assertIn("写法不对", msg)
        self.assertIn("1920x1080", msg)   # 给出正确写法示例

    def test_openurl_empty(self):
        ok, msg = self.ex._dispatch("openurl", "")
        self.assertFalse(ok)

    def test_icc_missing_file_message_friendly(self):
        ok, msg = self.ex._dispatch("icc", "on")
        self.assertFalse(ok)
        self.assertIn("ICC 文件", msg)
        self.assertIn("检查", msg)   # 给可执行建议

    def test_summary_signal(self):
        ex = ActionExecutor([], silent=True)
        ex._results = [("动作A", True, "成功"), ("动作B", False, "失败原因")]
        got = []
        ex.summary_ready.connect(
            lambda t, b, d, i: got.append((t, b, d, i))
        )
        ex._emit_summary(aborted=False)
        self.assertEqual(len(got), 1)
        title, body, duration, icon = got[0]
        self.assertIn("失败", title)
        self.assertIn("✓", body)
        self.assertIn("✗", body)
        self.assertGreaterEqual(duration, 6000,
                                "完成提示要给够阅读时间")
        self.assertEqual(icon, "⚠")

    def test_summary_signal_aborted(self):
        ex = ActionExecutor([], silent=True)
        ex._results = [("动作A", True, "成功")]
        got = []
        ex.summary_ready.connect(
            lambda t, b, d, i: got.append((t, b, d, i))
        )
        ex._emit_summary(aborted=True)
        title, body, duration, icon = got[0]
        self.assertIn("中止", title)
        self.assertEqual(icon, "⚠")

    def test_summary_all_success(self):
        ex = ActionExecutor([], silent=True)
        ex._results = [("动作A", True, "成功")]
        got = []
        ex.summary_ready.connect(
            lambda t, b, d, i: got.append((t, b, d, i))
        )
        ex._emit_summary(aborted=False)
        title, body, duration, icon = got[0]
        self.assertNotIn("失败", title)
        self.assertEqual(icon, "✓")
        self.assertGreaterEqual(duration, 5000,
                                "成功总结也要够看清（≥5 秒）")


class TestAutoRestoreStep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def test_restore_runs_before_actions(self):
        """回归：退出序列开始时先执行自动恢复"""
        from unittest.mock import patch
        from core.snapshot import SnapshotStore

        ex = ActionExecutor(
            [{"type": "sleep", "param": "20"}],
            silent=True, profile_name="测试", profile_id="P1",
            auto_restore=True,
        )
        got = []
        ex.finished_one.connect(lambda n, ok, m: got.append((n, ok, m)))

        with patch.object(
            SnapshotStore, "restore_for_profile",
            return_value=[("恢复分辨率", True, "已恢复为 2560x1440@165Hz")],
        ) as restore_mock:
            ex.run()   # 直接同步调用 run()，不起线程

        restore_mock.assert_called_once_with("P1")
        # 恢复结果作为第一个 finished_one 发出
        self.assertEqual(got[0], ("恢复分辨率", True, "已恢复为 2560x1440@165Hz"))
        self.assertGreaterEqual(len(got), 2)   # 恢复 + 动作

    def test_no_restore_when_flag_off(self):
        from unittest.mock import patch
        from core.snapshot import SnapshotStore

        ex = ActionExecutor([], silent=True, profile_id="P1",
                            auto_restore=False)
        with patch.object(SnapshotStore, "restore_for_profile") as restore_mock:
            ex.run()
        restore_mock.assert_not_called()


# ══════ 失败交互：动作失败时等待用户选择「跳过此项 / 停止执行」 ══════
# 用不存在的动作类型制造失败（不接触真实系统），用 sleep 当作后续的成功动作
FAIL_ACTIONS = [
    {"type": "不存在的动作", "param": ""},
    {"type": "sleep", "param": "10"},
]


class TestFailureDecision(unittest.TestCase):
    """测试期间不会真实修改系统设置：动作仅为未知类型 + 等待 10ms"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def _run_threaded(self, ex, timeout=15):
        """在工作线程运行 run()，超时即判定死锁（避免整个测试套件挂起）"""
        t = threading.Thread(target=ex.run, daemon=True)
        t.start()
        t.join(timeout)
        self.assertFalse(t.is_alive(), "执行器未在超时内结束（疑似死锁）")

    def _executor(self, decision=None, ask_on_failure=True):
        asks = []
        ex = ActionExecutor(FAIL_ACTIONS, silent=True,
                            ask_on_failure=ask_on_failure)

        def handler(name, msg):
            asks.append((name, msg))
            if decision == "stop_now":
                ex.stop()          # 模拟用户在弹窗打开时按了「停止执行」按钮
            elif decision:
                ex.submit_decision(decision)

        ex.decision_required.connect(handler, Qt.DirectConnection)
        return ex, asks

    def test_skip_continues_remaining_actions(self):
        ex, asks = self._executor("skip")
        self._run_threaded(ex)

        self.assertEqual(len(asks), 1)
        self.assertEqual(asks[0][0], "不存在的动作")
        self.assertIn("无法识别", asks[0][1])
        # 两个动作都执行了：失败项 + 后续的 sleep
        self.assertEqual(len(ex._results), 2)
        self.assertFalse(ex._results[0][1])
        self.assertTrue(ex._results[1][1])

    def test_stop_aborts_remaining_actions(self):
        ex, asks = self._executor("stop")
        self._run_threaded(ex)

        self.assertEqual(len(asks), 1)
        # 只执行了失败的那一项，后面的动作被中止
        self.assertEqual(len(ex._results), 1)
        self.assertFalse(ex._results[0][1])

    def test_stop_button_while_waiting_ends_run(self):
        # 弹窗打开时用户点主界面「停止执行」：必须立即结束，不能卡住线程
        ex, asks = self._executor("stop_now")
        self._run_threaded(ex)

        self.assertEqual(len(ex._results), 1)

    def test_no_wait_when_disabled(self):
        ex, asks = self._executor(None, ask_on_failure=False)
        self._run_threaded(ex)

        self.assertEqual(asks, [])          # 不询问，保持旧的「记录后继续」行为
        self.assertEqual(len(ex._results), 2)


class TestResolutionActionSafety(unittest.TestCase):
    """★ 回归：改分辨率动作不能把高刷显示器悄悄降级到 60Hz，且必须先快照后改。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def _cur(self):
        return {"w": 2560, "h": 1440, "hz": 165, "bpp": 32}

    def test_preserves_refresh_and_snapshots_before_change(self):
        order = []

        def fake_capture(pid, pname, kind, before):
            order.append(("capture", before))
            return True

        def fake_set(w, h, hz):
            order.append(("change", w, h, hz))
            return True, "ok"

        with patch.object(SnapshotStore, "capture", side_effect=fake_capture), \
             patch.object(sys_settings, "set_resolution", side_effect=fake_set), \
             patch.object(sys_settings, "get_current_resolution",
                          return_value=self._cur()), \
             patch.object(sys_settings, "preferred_hz", return_value=144):
            ex = ActionExecutor([], silent=True, profile_id="P1",
                                profile_name="测试")
            ok, msg = ex._do_resolution("1920x1080")

        self.assertTrue(ok)
        # ★ 快照先于修改：顺序必须是 capture → change
        self.assertEqual(order[0][0], "capture")
        self.assertEqual(order[1][0], "change")
        # ★ 刷新率被取为最高（144）而非降级到 60Hz
        self.assertEqual(order[1], ("change", 1920, 1080, 144))
        # ★ 快照记录的是修改前的真实原值，后续才靠它恢复
        self.assertEqual(order[0][1], self._cur())

    def test_no_change_when_snapshot_fails(self):
        order = []

        def fake_capture(*a):
            return False     # 模拟磁盘写失败

        def fake_set(w, h, hz):
            order.append(("change", w, h, hz))
            return True, "ok"

        with patch.object(SnapshotStore, "capture", side_effect=fake_capture), \
             patch.object(sys_settings, "set_resolution", side_effect=fake_set), \
             patch.object(sys_settings, "get_current_resolution",
                          return_value=self._cur()), \
             patch.object(sys_settings, "preferred_hz", return_value=144):
            ex = ActionExecutor([], silent=True, profile_id="P1",
                                profile_name="测试")
            ok, msg = ex._do_resolution("1920x1080")

        self.assertFalse(ok)
        self.assertIn("快照", msg)
        # ★ 快照失败绝不允许落到真改系统的步骤
        self.assertEqual(order, [])


class TestMonitorAction(unittest.TestCase):
    """监视器启停动作：参数构造、成功/失败分支、异常安全、非管理员拦截。
    全程 mock subprocess.run，绝不真实调用 PowerShell / PnP 设备。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    @staticmethod
    def _fake_run(returncode=0, stderr="", stdout=""):
        m = MagicMock()
        m.returncode = returncode
        m.stderr = stderr
        m.stdout = stdout
        return m

    def test_non_admin_auto_elevates(self):
        """非管理员不再要求重启程序：单次 UAC 提权执行这一条命令。"""
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=False), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   side_effect=[["A"], []]), \
             patch("core.monitor._run_elevated_powershell",
                   return_value=(0, None)) as elev, \
             patch("subprocess.run") as run_mock:
            ok, msg = ex._do_monitor("enable")
        self.assertTrue(ok, msg)
        elev.assert_called_once()
        run_mock.assert_not_called()   # 提权通路不走本进程 subprocess

    def test_non_admin_disable_refused_without_uac(self):
        """关闭显示器必须管理员：提权子进程的看门狗没权限救回，不冒黑屏风险。"""
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=False), \
             patch("core.monitor._run_elevated_powershell") as elev:
            ok, msg = ex._do_monitor("disable")
        self.assertFalse(ok)
        self.assertIn("管理员", msg)
        elev.assert_not_called()

    def test_non_admin_uac_cancelled_is_reported(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=False), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   return_value=["A"]), \
             patch("core.monitor._run_elevated_powershell",
                   return_value=(None, "已取消提权（UAC）")):
            ok, msg = ex._do_monitor("enable")
        self.assertFalse(ok)
        self.assertIn("取消", msg)

    def test_enable_success(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   side_effect=[["A"], []]), \
             patch("subprocess.run", return_value=self._fake_run(0, "")) as run_mock:
            ok, msg = ex._do_monitor("enable")
        self.assertTrue(ok)
        self.assertEqual(msg, "监视器已启用")
        # 命令必须针对 enable 分支（Enable-PnpDevice）
        cmd = run_mock.call_args.args[0][-1]
        self.assertIn("Enable-PnpDevice", cmd)
        self.assertNotIn("Disable-PnpDevice", cmd)

    def test_disable_success(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.list_active_monitors",
                   side_effect=[["A", "B"], ["A"]]), \
             patch("core.monitor_watchdog.start_watchdog") as start, \
             patch("subprocess.run", return_value=self._fake_run(0, "")) as run_mock:
            ok, msg = ex._do_monitor("disable")
        self.assertTrue(ok)
        # 第 92 轮：禁用不再自动恢复，也不再起看门狗
        self.assertEqual(msg, "监视器已禁用")
        start.assert_not_called()
        cmd = run_mock.call_args.args[0][-1]
        self.assertIn("Disable-PnpDevice", cmd)

    def test_enable_still_disabled_reports_failure(self):
        """跑完命令后仍处于「已禁用」→ 如实失败，但把原因指向真实设备。"""
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   return_value=["MONITOR\\X\\1"]), \
             patch("subprocess.run", return_value=self._fake_run(0, "常规故障")), \
             patch("core.executor.Logger.warn") as log_mock:
            ok, msg = ex._do_monitor("enable")
        self.assertFalse(ok)
        self.assertIn("未能启用", msg)
        self.assertIn("设备管理器", msg)
        self.assertTrue(log_mock.called)

    def test_disable_not_effective_reports_failure(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.list_active_monitors",
                   return_value=["A"]), \
             patch("subprocess.run", return_value=self._fake_run(2, "")):
            ok, msg = ex._do_monitor("disable")
        self.assertFalse(ok)
        self.assertIn("没能关闭", msg)

    def test_timeout(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   return_value=["A"]), \
             patch("core.executor.proc_text.run_text",
                   side_effect=subprocess.TimeoutExpired(["x"], 20)):
            ok, msg = ex._do_monitor("enable")
        self.assertFalse(ok)
        self.assertIn("超时", msg)

    def test_unexpected_exception(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   return_value=["A"]), \
             patch("core.executor.proc_text.run_text",
                   side_effect=RuntimeError("boom")), \
             patch("core.executor.Logger.error") as log_mock:
            ok, msg = ex._do_monitor("enable")
        self.assertFalse(ok)
        self.assertIn("出错", msg)
        self.assertNotIn("boom", msg)        # 异常细节不泄露给用户
        self.assertTrue(log_mock.called)     # 但写入内部日志


class TestICCAction(unittest.TestCase):
    """ICC 滤镜动作：文件校验、参数校验、应用分支、快照时机、失败留痕。
    全程 mock Config / os.path.exists / sys_settings / SnapshotStore / 子方法。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    @staticmethod
    def _cfg(icc_path):
        # dispwin_path 已废弃（第 66 轮删除通路），这里只 mock 还在用的键
        def getter(key, default=""):
            return {"icc_profile": icc_path}.get(key, default)
        return getter

    def test_restore_uses_baseline_first(self):
        """恢复动作先回「最初基线」；撤销上一次只是兜底。

        真机 bug：上一次的「应用前状态」本身就含目标 ICC 时，撤销原地打转，
        用户看到「选了恢复 ICC 但什么都没变」。
        """
        ex = ActionExecutor([], silent=True)
        with patch("core.icc_apply.restore_icc",
                   return_value=(True, "已还原为系统默认")) as restore, \
                patch("core.icc_library.cancel_icc") as cancel:
            ok, msg = ex._do_icc("restore")
        self.assertTrue(ok, msg)
        self.assertIn("还原", msg)
        restore.assert_called_once()
        cancel.assert_not_called()

    def test_restore_falls_back_to_undo_without_baseline(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.icc_apply.restore_icc",
                   return_value=(False, "没有基线")), \
                patch("core.icc_library.cancel_icc",
                      return_value=(True, "已撤销")) as cancel:
            ok, msg = ex._do_icc("restore")
        self.assertTrue(ok, msg)
        cancel.assert_called_once()

    def test_on_missing_path(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.config.Config.get", side_effect=self._cfg("")):
            ok, msg = ex._do_icc("on")
        self.assertFalse(ok)
        self.assertIn("ICC 文件", msg)
        self.assertIn("移动或删除", msg)   # 友好建议（文件被移动/删除）

    def test_on_file_not_exist(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.config.Config.get", side_effect=self._cfg(r"C:\x.icc")), \
             patch("os.path.exists", return_value=False):
            ok, msg = ex._do_icc("on")
        self.assertFalse(ok)
        self.assertIn("ICC 文件", msg)
        self.assertIn("移动或删除", msg)   # 友好建议（文件被移动/删除）

    def test_invalid_param_is_treated_as_missing_file(self):
        # 既不是 on/off，也不是合法存在的 .icc/.icm → 当作「文件不存在」友好报错
        # （旧「参数不对（应为打开/关闭）」语义已废弃，ICC 现在必须选具体文件）
        ex = ActionExecutor([], silent=True)
        with patch("os.path.exists", return_value=False):
            ok, msg = ex._do_icc("toggle")
        self.assertFalse(ok)
        self.assertIn("ICC 文件不存在", msg)

    def test_path_applies_via_icc_library_and_snapshots(self):
        # ★ 新模式：直接给 .icc 路径 → 委托 core.icc_library 应用，并留快照
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.sys_settings.get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(icc_library, "apply_icc",
                          return_value=(True, "已应用：x.icc")) as apply_mock, \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc(r"C:\x.icc")
        self.assertTrue(ok)
        apply_mock.assert_called_once_with(r"C:\x.icc")
        # 成功应用且原值不同 → 必须留快照（档案级自动恢复）
        cap_mock.assert_called_once_with("P1", "测试", "icc", r"C:\old.icc")

    def test_path_same_as_before_no_snapshot(self):
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.sys_settings.get_current_icc", return_value=r"C:\x.icc"), \
             patch.object(icc_library, "apply_icc",
                          return_value=(True, "已应用：x.icc")), \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc(r"C:\x.icc")
        self.assertTrue(ok)
        cap_mock.assert_not_called()

    def test_path_apply_failure_no_snapshot(self):
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.sys_settings.get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(icc_library, "apply_icc",
                          return_value=(False, "加载失败")), \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc(r"C:\x.icc")
        self.assertFalse(ok)
        cap_mock.assert_not_called()

    def test_structured_dict_param_applies(self):
        # 备选序列化格式：{"path": "..."} 也能解析为应用指定文件
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.sys_settings.get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(icc_library, "apply_icc",
                          return_value=(True, "已应用：x.icc")) as apply_mock:
            ok, msg = ex._do_icc({"path": r"C:\x.icc"})
        self.assertTrue(ok)
        apply_mock.assert_called_once_with(r"C:\x.icc")

    def test_restore_delegates_to_cancel_icc(self):
        # 第 31 轮：param="restore" → 委托 icc_library.cancel_icc
        # （恢复文件库记录的 previous，无记录则恢复系统默认）
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch.object(icc_library, "cancel_icc",
                          return_value=(True, "已恢复：old.icc")) as cancel_mock:
            ok, msg = ex._do_icc("restore")
        self.assertTrue(ok)
        self.assertEqual(msg, "已恢复：old.icc")
        cancel_mock.assert_called_once_with()

    def test_restore_failure_reported_honestly(self):
        ex = ActionExecutor([], silent=True)
        with patch.object(icc_library, "cancel_icc",
                          return_value=(False, "恢复原来的 ICC 色彩配置失败，请重试。详见日志。")):
            ok, msg = ex._do_icc("restore")
        self.assertFalse(ok)
        self.assertIn("失败", msg)

    def test_restore_dry_run_skips(self):
        # 演练模式：restore 也不真写系统
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.dry_run_enabled", return_value=True), \
             patch.object(icc_library, "cancel_icc") as cancel_mock:
            ok, msg = ex._do_icc("restore")
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)
        cancel_mock.assert_not_called()

    def test_on_via_api_success_and_snapshot(self):
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.config.Config.get", side_effect=self._cfg(r"C:\x.icc")), \
             patch("os.path.exists", return_value=True), \
             patch("core.sys_settings.get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(ex, "_icc_via_api",
                          return_value=(True, "ICC 已开启（x.icc）")) as api_mock, \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc("on")
        self.assertTrue(ok)
        api_mock.assert_called_once_with(r"C:\x.icc", "on")
        # 成功开启且原值不同 → 必须留快照（用于恢复）
        cap_mock.assert_called_once_with("P1", "测试", "icc", r"C:\old.icc")
    def test_on_same_as_before_no_snapshot(self):
        # 开启的正是当前已应用的 ICC → 无需留快照
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.config.Config.get", side_effect=self._cfg(r"C:\x.icc")), \
             patch("os.path.exists", return_value=True), \
             patch("core.sys_settings.get_current_icc", return_value=r"C:\x.icc"), \
             patch.object(ex, "_icc_via_api",
                          return_value=(True, "ICC 已开启（x.icc）")), \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc("on")
        self.assertTrue(ok)
        cap_mock.assert_not_called()

    def test_on_failure_no_snapshot(self):
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.config.Config.get", side_effect=self._cfg(r"C:\x.icc")), \
             patch("os.path.exists", return_value=True), \
             patch("core.sys_settings.get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(ex, "_icc_via_api",
                          return_value=(False, "调色文件加载失败，请重试")), \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc("on")
        self.assertFalse(ok)
        cap_mock.assert_not_called()

    def test_off_success_no_snapshot(self):
        ex = ActionExecutor([], silent=True, profile_id="P1", profile_name="测试")
        with patch("core.config.Config.get", side_effect=self._cfg(r"C:\x.icc")), \
             patch.object(ex, "_icc_via_api",
                          return_value=(True, "ICC 已关闭")) as api_mock, \
             patch("core.snapshot.SnapshotStore.capture") as cap_mock:
            ok, msg = ex._do_icc("off")
        self.assertTrue(ok)
        # ★ 新模式：off 只清校准（传空串给 set_icc），不需要具体文件
        api_mock.assert_called_once_with("", "off")
        cap_mock.assert_not_called()   # 「关闭」不记录原值


class TestRunAction(unittest.TestCase):
    """启动程序动作：路径校验、成功分支、启动异常被捕获。
    mock subprocess.Popen，绝不真实启动任何程序。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def test_empty_path(self):
        ex = ActionExecutor([], silent=True)
        with patch("os.path.exists", return_value=False):
            ok, msg = ex._do_run("")
        self.assertFalse(ok)
        self.assertIn("未指定程序路径", msg)

    def test_path_not_exist(self):
        ex = ActionExecutor([], silent=True)
        with patch("os.path.exists", return_value=False):
            ok, msg = ex._do_run(r"C:\no.exe")
        self.assertFalse(ok)
        self.assertIn("找不到这个程序", msg)
        self.assertIn("no.exe", msg)
        self.assertIn("启动程序", msg)

    def test_success(self):
        ex = ActionExecutor([], silent=True)
        with patch("os.path.exists", return_value=True), \
             patch("subprocess.Popen") as popen_mock:
            ok, msg = ex._do_run(r"C:\Games\game.exe")
        self.assertTrue(ok)
        self.assertEqual(msg, "已启动：game.exe")
        popen_mock.assert_called_once_with([r"C:\Games\game.exe"])

    def test_launch_exception(self):
        ex = ActionExecutor([], silent=True)
        with patch("os.path.exists", return_value=True), \
             patch("subprocess.Popen", side_effect=OSError("no access")), \
             patch("core.executor.Logger.error") as log_mock:
            ok, msg = ex._do_run(r"C:\Games\game.exe")
        self.assertFalse(ok)
        self.assertIn("无法启动这个程序", msg)
        self.assertNotIn("no access", msg)   # 异常细节不泄露给用户
        self.assertTrue(log_mock.called)      # 原始异常写入内部日志


class TestKillAction(unittest.TestCase):
    """结束进程动作：进程名校验、成功/失败分支、超时与异常安全。
    mock subprocess.run，绝不真实结束任何进程。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    @staticmethod
    def _fake_run(returncode=0, stdout="", stderr=""):
        m = MagicMock()
        m.returncode = returncode
        m.stdout = stdout
        m.stderr = stderr
        return m

    def test_empty_name(self):
        ex = ActionExecutor([], silent=True)
        ok, msg = ex._do_kill("")
        self.assertFalse(ok)
        self.assertIn("未指定进程名", msg)

    def test_success(self):
        ex = ActionExecutor([], silent=True)
        with patch("subprocess.run", return_value=self._fake_run(0)) as run_mock:
            ok, msg = ex._do_kill("game.exe")
        self.assertTrue(ok)
        self.assertEqual(msg, "已结束：game.exe")
        # 命令构造正确：taskkill /F /IM <name>
        self.assertEqual(run_mock.call_args.args[0],
                         ["taskkill", "/F", "/IM", "game.exe"])

    def test_process_not_found(self):
        ex = ActionExecutor([], silent=True)
        with patch("subprocess.run", return_value=self._fake_run(128)), \
             patch("core.executor.Logger.error") as log_mock:
            ok, msg = ex._do_kill("ghost.exe")
        self.assertFalse(ok)
        self.assertIn("没有找到名为", msg)
        self.assertIn("ghost.exe", msg)
        self.assertIn("管理员", msg)          # 提示可能是权限问题
        self.assertNotIn("未找到进程：ghost.exe", msg)  # 旧术语已去除
        self.assertTrue(log_mock.called)     # 原始 taskkill 输出写入日志

    def test_process_not_found_with_detail(self):
        ex = ActionExecutor([], silent=True)
        with patch("subprocess.run",
                   return_value=self._fake_run(128, stdout="错误: 找不到")), \
             patch("core.executor.Logger.error") as log_mock:
            ok, msg = ex._do_kill("ghost.exe")
        self.assertFalse(ok)
        self.assertIn("没有找到名为", msg)
        self.assertNotIn("错误: 找不到", msg)   # 原始输出不泄露给用户
        self.assertTrue(log_mock.called)        # 但保留在内部日志

    def test_timeout(self):
        ex = ActionExecutor([], silent=True)
        with patch("subprocess.run",
                   side_effect=subprocess.TimeoutExpired(["taskkill"], 15)):
            ok, msg = ex._do_kill("game.exe")
        self.assertFalse(ok)
        self.assertIn("超时", msg)

    def test_unexpected_exception(self):
        ex = ActionExecutor([], silent=True)
        with patch("subprocess.run", side_effect=RuntimeError("boom")), \
             patch("core.executor.Logger.error") as log_mock:
            ok, msg = ex._do_kill("game.exe")
        self.assertFalse(ok)
        self.assertIn("出错", msg)
        self.assertNotIn("boom", msg)
        self.assertTrue(log_mock.called)


class TestFriendlyErrorMessages(unittest.TestCase):
    """★ P4 回归：面向用户的报错不得含术语（错误码/dispwin/DC/原始异常/完整路径），
    且必须说明「发生了什么 + 用户能做什么」。原始技术细节由 Logger 保留，不泄露给用户。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    # 不应出现在「用户可见」消息里的术语
    JARGON = ["错误码", "dispwin", " DC", "stderr", "PowerShell",
              "taskkill", "PnP", "returncode", "Exception", "Traceback", "PID"]

    def setUp(self):
        self.ex = ActionExecutor([], silent=True)

    def _assert_friendly(self, msg):
        self.assertTrue(len(msg) >= 8, f"消息过短：{msg!r}")
        for term in self.JARGON:
            self.assertNotIn(term, msg, f"用户消息泄露术语：{term}（消息={msg!r}）")
        # 至少给一句可执行建议
        self.assertTrue(
            any(k in msg for k in ("请", "重试", "检查", "确认", "关闭", "管理员")),
            f"消息缺少可执行建议：{msg!r}",
        )

    @staticmethod
    def _cfg(icc_path=""):
        def getter(key, default=""):
            return {"icc_profile": icc_path}.get(key, default)
        return getter

    @staticmethod
    def _fake_run(returncode=0, stdout="", stderr=""):
        m = MagicMock()
        m.returncode = returncode
        m.stdout = stdout
        m.stderr = stderr
        return m

    def test_resolution_format(self):
        _, msg = self.ex._dispatch("resolution", "bad")
        self._assert_friendly(msg)

    def test_resolution_unsupported(self):
        with patch.object(sys_settings, "parse_resolution_full",
                          return_value=(9999, 9999, None)), \
             patch.object(sys_settings, "get_current_resolution",
                          return_value={"w": 2560, "h": 1440, "hz": 165, "bpp": 32}), \
             patch.object(sys_settings, "preferred_hz", return_value=None):
            _, msg = self.ex._do_resolution("9999x9999")
        self._assert_friendly(msg)

    def test_monitor_non_admin_elevates(self):
        """非管理员：走 UAC 提权成功后正常返回，不再让用户重开程序。"""
        with patch("core.executor.is_admin", return_value=False), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   side_effect=[["A"], []]), \
             patch("core.monitor._run_elevated_powershell",
                   return_value=(0, None)):
            ok, _msg = self.ex._do_monitor("enable")
        self.assertTrue(ok)

    def test_icc_missing_file(self):
        with patch("core.config.Config.get", side_effect=self._cfg("")):
            _, msg = self.ex._do_icc("on")
        self._assert_friendly(msg)

    def test_run_path_not_exist(self):
        with patch("os.path.exists", return_value=False):
            _, msg = self.ex._do_run(r"C:\Users\User\Games\deep\game.exe")
        self._assert_friendly(msg)
        self.assertNotIn(r"C:\Users", msg)   # 不暴露完整路径

    def test_openurl_failure(self):
        with patch("webbrowser.open", side_effect=RuntimeError("boom")), \
             patch("core.executor.Logger.error"):
            _, msg = self.ex._do_openurl("example.com")
        self._assert_friendly(msg)

    def test_kill_not_found(self):
        with patch("subprocess.run", return_value=self._fake_run(128)):
            _, msg = self._do_kill_friendly("app.exe")
        self._assert_friendly(msg)

    def _do_kill_friendly(self, name):
        return self.ex._do_kill(name)

    def test_sleep_bad_param(self):
        _, msg = self.ex._dispatch("sleep", "x")
        self._assert_friendly(msg)

    def test_unknown_action(self):
        _, msg = self.ex._dispatch("不存在的动作", "")
        self._assert_friendly(msg)


class TestRunTextRoutingAndGbk(unittest.TestCase):
    """★ T2 回归：executor 的所有子进程调用必须走 core.proc_text.run_text
    （按字节解码），不再用 subprocess(text=True)。即便控制台输出是 GBK 字节，
    stdout/stderr 也绝不变成 None。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    @staticmethod
    def _gbk(text):
        return text.encode("gbk")

    def test_kill_routes_through_run_text_without_text_true(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.proc_text.run_text",
                   return_value=(0, "", "")) as rt_mock:
            ok, msg = ex._do_kill("game.exe")
        self.assertTrue(ok)
        self.assertEqual(msg, "已结束：game.exe")
        rt_mock.assert_called_once()
        args, kwargs = rt_mock.call_args
        self.assertEqual(args[0], ["taskkill", "/F", "/IM", "game.exe"])
        self.assertNotIn("text", kwargs)
        self.assertNotIn("encoding", kwargs)

    def test_kill_gbk_stderr_does_not_become_none(self):
        # 失败输出是 GBK 字节（中文「错误: 找不到进程」），旧 text=True 会丢成 None
        ex = ActionExecutor([], silent=True)
        with patch.object(
            proc_text.subprocess, "run",
            return_value=SimpleNamespace(returncode=128, stdout=b"",
                                        stderr=self._gbk("错误: 找不到进程")),
        ):
            ok, msg = ex._do_kill("ghost.exe")
        self.assertFalse(ok)
        # 关键：detail 是已解码的 str 而非 None，用户消息友好且不含原始术语
        self.assertIn("没有找到名为", msg)
        self.assertNotIn("None", msg)

    def test_monitor_routes_through_run_text(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.proc_text.run_text",
                   return_value=(0, "", "")) as rt_mock, \
             patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   side_effect=[["A"], []]):
            ok, msg = ex._do_monitor("enable")
        self.assertTrue(ok)
        rt_mock.assert_called_once()
        self.assertNotIn("text", rt_mock.call_args.kwargs)

    def test_monitor_gbk_stderr_does_not_become_none(self):
        ex = ActionExecutor([], silent=True)
        with patch.object(
            proc_text.subprocess, "run",
            return_value=SimpleNamespace(returncode=1, stdout=b"",
                                        stderr=self._gbk("拒绝访问")),
        ), patch("core.executor.is_admin", return_value=True), \
             patch("core.monitor_watchdog.disabled_monitor_ids",
                   side_effect=[["A"], []]):
            ok, msg = ex._do_monitor("enable")
        self.assertTrue(ok, msg)
        self.assertNotIn("None", msg)

class TestClipboardAction(unittest.TestCase):
    """剪贴板动作：只认条目 id，空参数给可执行提示（第 93 轮）。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def test_applies_selected_item(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.clipboard_store.apply_item",
                   return_value=(True, "已放入剪贴板：话术（2 字）")) as ap:
            ok, msg = ex._do_clipboard("abc123")
        self.assertTrue(ok)
        self.assertIn("话术", msg)
        ap.assert_called_once_with("abc123")

    def test_empty_param_is_actionable(self):
        ex = ActionExecutor([], silent=True)
        ok, msg = ex._do_clipboard("")
        self.assertFalse(ok)
        self.assertIn("管理内容", msg)

    def test_dry_run_skips_real_clipboard(self):
        ex = ActionExecutor([], silent=True)
        with patch("core.executor.dry_run_enabled", return_value=True), \
                patch("core.executor.clipboard_store.apply_item") as ap:
            ok, msg = ex._do_clipboard("x")
        self.assertTrue(ok)
        self.assertIn("演练", msg)
        ap.assert_not_called()
