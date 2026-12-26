"""内核隔离开关「按需 UAC 提权」测试。

红线：绝不真实写 HKLM、绝不弹出真实 UAC。所有系统交互都 mock，
另有一条硬闸测试证明测试进程里连写入入口都被拦住。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import vbs_control, win_elevate  # noqa: E402
from core.vbs_control import (  # noqa: E402
    InMemoryBackend, RealVBSBackend,
    ST_INSUFFICIENT, ST_PENDING_REBOOT, ST_UNKNOWN,
)
from core.vbs_status import ST_OFF  # noqa: E402


class _ElevationFailedBackend(InMemoryBackend):
    """模拟「非管理员 + 用户取消 UAC」，写入口自己报告提权失败。"""

    def is_admin(self):
        return False

    def can_elevate(self):
        return True

    def set_hvci_enabled(self, value):
        self.elevation_failed = True
        return False, "已取消提权（UAC）；未能修改内存完整性"


class TestElevationContract(unittest.TestCase):
    def test_real_backend_can_elevate_inmemory_cannot(self):
        self.assertTrue(RealVBSBackend().can_elevate())
        self.assertFalse(InMemoryBackend().can_elevate())

    def test_non_admin_without_elevation_still_refused(self):
        """既有护栏不变：测试后端既非管理员又不能提权 → 权限不足。"""
        b = InMemoryBackend(current=ST_OFF, admin=False)
        r = vbs_control.apply_memory_integrity(True, confirmed=True, backend=b)
        self.assertFalse(r["ok"])
        self.assertEqual(r["state"], ST_INSUFFICIENT)
        self.assertIsNone(b.last_write)

    def test_non_admin_but_elevatable_reaches_write(self):
        """生产语义：主程序普通权限，但可按需提权 → 允许走到写入。"""
        b = InMemoryBackend(current=ST_OFF, admin=False)
        with patch.object(b, "can_elevate", return_value=True):
            r = vbs_control.apply_memory_integrity(True, confirmed=True, backend=b)
        self.assertTrue(r["ok"])
        self.assertEqual(r["state"], ST_PENDING_REBOOT)
        self.assertEqual(b.last_write, True)

    def test_uac_cancel_maps_to_insufficient_permission(self):
        b = _ElevationFailedBackend(current=ST_OFF)
        r = vbs_control.apply_memory_integrity(True, confirmed=True, backend=b)
        self.assertFalse(r["ok"])
        self.assertEqual(r["state"], ST_INSUFFICIENT)
        self.assertIsNone(b.last_write)

    def test_other_write_failure_stays_unknown(self):
        """普通写入失败不能冒充权限问题（保持既有状态机语义）。"""
        b = InMemoryBackend(current=ST_OFF, admin=True, write_ok=False)
        r = vbs_control.apply_memory_integrity(True, confirmed=True, backend=b)
        self.assertFalse(r["ok"])
        self.assertEqual(r["state"], ST_UNKNOWN)


class TestRealBackendWritePath(unittest.TestCase):
    def test_write_is_blocked_in_test_process(self):
        """★ 硬闸：跑测试时绝不碰开发机内核隔离，也不弹 UAC。"""
        b = RealVBSBackend()
        ok, msg = b.set_hvci_enabled(True)
        self.assertFalse(ok)
        self.assertIn("已跳过真实内存完整性写入", msg)

    def test_permission_error_falls_back_to_elevated_child(self):
        """普通权限直写被拒 → 提权子进程写 → 读回确认成功。"""
        b = RealVBSBackend()
        with patch.object(vbs_control, "write_blocked_reason", return_value=None), \
             patch("winreg.CreateKeyEx", side_effect=PermissionError("denied")), \
             patch.object(win_elevate, "run_elevated_powershell",
                          return_value=(0, None)) as run, \
             patch.object(b, "_verify_written", return_value=(True, "")):
            ok, msg = b.set_hvci_enabled(True)
        self.assertTrue(ok)
        self.assertIn("管理员权限", msg)
        self.assertTrue(run.called)
        self.assertFalse(b.elevation_failed)

    def test_elevated_child_failure_is_not_success(self):
        b = RealVBSBackend()
        with patch.object(vbs_control, "write_blocked_reason", return_value=None), \
             patch("winreg.CreateKeyEx", side_effect=PermissionError("denied")), \
             patch.object(win_elevate, "run_elevated_powershell",
                          return_value=(None, "已取消提权（UAC）")):
            ok, msg = b.set_hvci_enabled(True)
        self.assertFalse(ok)
        self.assertTrue(b.elevation_failed)
        self.assertIn("取消", msg)

    def test_write_must_be_read_back_before_reporting_success(self):
        """只靠子进程退出码谎报成功是不允许的。"""
        b = RealVBSBackend()
        with patch.object(vbs_control, "write_blocked_reason", return_value=None), \
             patch("winreg.CreateKeyEx", side_effect=PermissionError("denied")), \
             patch.object(win_elevate, "run_elevated_powershell",
                          return_value=(0, None)), \
             patch.object(b, "_verify_written",
                          return_value=(False, "写入后读回的值不符")):
            ok, msg = b.set_hvci_enabled(True)
        self.assertFalse(ok)
        self.assertIn("读回", msg)


class TestElevationHelper(unittest.TestCase):
    def test_script_targets_the_same_key_that_status_reads(self):
        on = win_elevate.hvci_registry_script(True)
        off = win_elevate.hvci_registry_script(False)
        for s in (on, off):
            self.assertIn("HypervisorEnforcedCodeIntegrity", s)
            self.assertIn("'Enabled'", s)
            self.assertIn("exit 0", s)
            self.assertNotIn("Remove-Item", s)
        self.assertIn("-Value 1", on)
        self.assertIn("-Value 0", off)

    def test_uac_cancel_is_reported_not_swallowed(self):
        fake = MagicMock()
        fake.shell32.ShellExecuteExW.return_value = 0
        fake.kernel32.GetLastError.return_value = 1223
        with patch.object(win_elevate.ctypes, "windll", fake):
            rc, err = win_elevate.run_elevated_powershell("exit 0")
        self.assertIsNone(rc)
        self.assertIn("取消", err)

    def test_warning_no_longer_asks_user_to_restart_as_admin(self):
        for target in (True, False):
            w = vbs_control.warning_for(target)
            self.assertIn("UAC", w)
            self.assertNotIn("需要管理员权限", w)


if __name__ == "__main__":
    unittest.main()
