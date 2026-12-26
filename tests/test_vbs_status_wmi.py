"""内核隔离状态第二探测路径（Windows 安全中心 / WMI）测试。

红线：不读真实注册表、不启动真实 PowerShell 子进程、不改动任何系统设置。
注册表读数全部 mock；WMI 分类走纯函数，真实探测在测试进程里被硬隔离挡住。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import vbs_status  # noqa: E402

# 2026-11-04 开发机实测：VBS 未启用、HVCI 未配置未运行 → 内存完整性已关闭
LOCAL_WMI = {
    "VirtualizationBasedSecurityStatus": 0,
    "SecurityServicesConfigured": [0],
    "SecurityServicesRunning": [0],
}


class TestClassifyDeviceGuardWmi(unittest.TestCase):
    def test_hvci_running_is_on(self):
        r = vbs_status.classify_device_guard_wmi({
            "VirtualizationBasedSecurityStatus": 2,
            "SecurityServicesConfigured": [1],
            "SecurityServicesRunning": [1],
        })
        self.assertEqual(r["state"], vbs_status.ST_ON)
        self.assertIn("Windows 安全中心", r["detail"])

    def test_configured_but_not_running_is_on_pending_reboot(self):
        r = vbs_status.classify_device_guard_wmi({
            "VirtualizationBasedSecurityStatus": 1,
            "SecurityServicesConfigured": [1],
            "SecurityServicesRunning": [0],
        })
        self.assertEqual(r["state"], vbs_status.ST_ON)
        self.assertIn("重启", r["detail"])

    def test_local_machine_all_zero_is_definitely_off(self):
        """用户反馈「找不到本机状态」：这组读数必须给出明确的已关闭。"""
        r = vbs_status.classify_device_guard_wmi(LOCAL_WMI)
        self.assertEqual(r["state"], vbs_status.ST_OFF)
        self.assertIn("未配置", r["detail"])

    def test_scalar_fields_are_accepted(self):
        r = vbs_status.classify_device_guard_wmi({
            "SecurityServicesConfigured": 1,
            "SecurityServicesRunning": 0,
        })
        self.assertEqual(r["state"], vbs_status.ST_ON)

    def test_garbage_returns_none(self):
        for bad in (None, {}, "junk", {"VirtualizationBasedSecurityStatus": 0}):
            self.assertIsNone(vbs_status.classify_device_guard_wmi(bad))


class TestFallbackInStateDetection(unittest.TestCase):
    def _state(self, raw, wmi):
        with patch.object(vbs_status, "_read_hklm_dword", return_value=raw), \
             patch.object(vbs_status, "is_supported", return_value=True), \
             patch.object(vbs_status, "probe_device_guard_wmi", return_value=wmi):
            return vbs_status.memory_integrity_state()

    def test_missing_registry_key_uses_wmi_instead_of_unknown(self):
        """★ 核心修复：注册表键不存在 ≠ 找不到状态。"""
        r = self._state({"exists": False, "value": None}, LOCAL_WMI)
        self.assertEqual(r["state"], vbs_status.ST_OFF)
        self.assertIn("Windows 安全中心", r["detail"])
        self.assertTrue(r["risk"])
        self.assertTrue(r["advice"])

    def test_missing_registry_key_and_wmi_failure_is_unknown(self):
        r = self._state({"exists": False, "value": None}, None)
        self.assertEqual(r["state"], vbs_status.ST_UNKNOWN)
        self.assertIn("读取失败", r["detail"])

    def test_read_failure_still_reports_permission_reason(self):
        """读取异常（None）保持旧语义，别被 WMI 兜底覆盖掉。"""
        r = self._state(None, LOCAL_WMI)
        self.assertEqual(r["state"], vbs_status.ST_UNKNOWN)
        self.assertIn("权限", r["detail"])

    def test_registry_value_wins_over_wmi(self):
        """已显式配置的值优先：代表「用户刚改、重启后生效」的配置态。"""
        r = self._state({"exists": True, "value": 1}, LOCAL_WMI)
        self.assertEqual(r["state"], vbs_status.ST_ON)

    def test_probe_never_spawns_powershell_in_tests(self):
        self.assertIsNone(vbs_status.probe_device_guard_wmi())

    def test_probe_reads_stdout_as_bytes_not_text_mode(self):
        """中文 Windows 的 PowerShell stderr 是 GBK，text=True 会炸读取线程。"""
        fake = MagicMock()
        fake.return_value.returncode = 0
        fake.return_value.stdout = (
            b'{"VirtualizationBasedSecurityStatus":2,'
            b'"SecurityServicesConfigured":[1],'
            b'"SecurityServicesRunning":[1]}\n'
        )
        fake.return_value.stderr = b"\xd5\xd0\xce\xc4"   # 故意放非 UTF-8 字节
        with patch.object(vbs_status.subprocess, "run", fake), \
             patch.object(vbs_status, "_probe_blocked", return_value=False):
            r = vbs_status.probe_device_guard_wmi()
        self.assertEqual(r["SecurityServicesRunning"], [1])
        self.assertNotIn("text", fake.call_args.kwargs)

    def test_module_still_has_no_write_capability(self):
        self.assertFalse(vbs_status.has_write_capability())


if __name__ == "__main__":
    unittest.main()
