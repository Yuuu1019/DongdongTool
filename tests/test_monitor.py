"""core.monitor 单元测试：一键全开/全关，dry-run 与权限/执行分支。

纯逻辑、不依赖 Qt、不触碰真实监视器；与 core.executor._do_monitor 语义对齐。
"""

import os
import unittest
from unittest import mock

from core import monitor


class TestToggleAllMonitors(unittest.TestCase):
    def test_dry_run_skips_hardware(self):
        # 演练模式：开发/测试期只模拟，绝不改到真实电脑
        with mock.patch.dict(os.environ, {"DONGYU_DRY_RUN": "1"}):
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertTrue(ok)
        self.assertIn("演练", msg)
        self.assertIn("未修改系统", msg)

    def test_non_admin_elevated_success(self):
        # 普通权限运行：应走「按需 runas 提权」分支，提权成功后视为操作成功
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=False), \
             mock.patch.object(monitor, "_run_elevated_powershell",
                               return_value=(0, None)) as elev_mock:
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertTrue(ok)
        self.assertEqual(msg, "监视器已启用")
        # 必须真的请求了提权（runas），而不是静默放行
        elev_mock.assert_called_once()

    def test_non_admin_elevated_cancelled(self):
        # 用户取消 UAC：提权返回 (None, "已取消…")，操作失败且提示取消
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=False), \
             mock.patch.object(monitor, "_run_elevated_powershell",
                               return_value=(None, "已取消提权（UAC）")):
            ok, msg = monitor.toggle_all_monitors(False)
        self.assertFalse(ok)
        self.assertIn("取消", msg)

    def test_non_admin_elevated_failure(self):
        # 提权子进程返回非 0：归因为执行失败
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=False), \
             mock.patch.object(monitor, "_run_elevated_powershell",
                               return_value=(1, None)):
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertFalse(ok)
        self.assertIn("提权子进程返回 1", msg)

    def test_enable_success(self):
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=True), \
             mock.patch.object(monitor, "proc_text") as pt:
            pt.run_text.return_value = (0, "", "")
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertTrue(ok)
        self.assertEqual(msg, "监视器已启用")
        # 命令必须针对 enable 分支（Enable-PnpDevice）
        cmd = pt.run_text.call_args.args[0][-1]
        self.assertIn("Enable-PnpDevice", cmd)
        self.assertNotIn("Disable-PnpDevice", cmd)
        # ★ 修复：启用只匹配「状态不是 OK」的设备，避免对已启用的显示器
        #   执行 Enable-PnpDevice 触发「已启用」类错误被误判为失败
        self.assertIn("Status -ne 'OK'", cmd)
        self.assertNotIn("Error,Unknown,Degraded", cmd)

    def test_enable_noop_when_already_enabled_returns_success(self):
        # 显示器已全部 OK 时，Get 不返回任何设备、Enable-PnpDevice 不被调用，
        # 命令以 exit 0 结束 → 必须判为成功，而不是「已启用」类错误失败
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=True), \
             mock.patch.object(monitor, "proc_text") as pt:
            pt.run_text.return_value = (0, "", "")
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertTrue(ok)
        self.assertEqual(msg, "监视器已启用")

    def test_disable_success(self):
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=True), \
             mock.patch.object(monitor, "proc_text") as pt:
            pt.run_text.return_value = (0, "", "")
            ok, msg = monitor.toggle_all_monitors(False)
        self.assertTrue(ok)
        self.assertEqual(msg, "监视器已禁用")
        cmd = pt.run_text.call_args.args[0][-1]
        self.assertIn("Disable-PnpDevice", cmd)

    def test_failure_with_stderr(self):
        with mock.patch.dict(os.environ, {}), \
             mock.patch.object(monitor, "_is_admin", return_value=True), \
             mock.patch.object(monitor, "proc_text") as pt, \
             mock.patch.object(monitor, "Logger") as log_mock:
            pt.run_text.return_value = (1, "", "拒绝访问")
            ok, msg = monitor.toggle_all_monitors(True)
        self.assertFalse(ok)
        self.assertIn("需要管理员权限", msg)  # 命令被拒绝访问 → 归因为权限
        self.assertNotIn("拒绝访问", msg)   # 不向用户泄露原始 stderr
        self.assertTrue(log_mock.error.called)  # 原始细节保留到内部日志


if __name__ == "__main__":
    unittest.main()
