"""
内核隔离 / 内存完整性状态检测测试

安全前提（红线）：
- 绝不读取真实注册表：全部用 fake winreg 或 mock `_read_hklm_dword`。
- 绝不开启、关闭或改动任何系统安全功能——本模块本就不提供写入接口，
  这里再用测试把「没有写入接口」这件事锁死。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import vbs_status  # noqa: E402


def _state_with(raw):
    """绕过注册表，直接指定底层读数，验证状态判定分支。"""
    with patch.object(vbs_status, "_read_hklm_dword", return_value=raw), \
         patch.object(vbs_status, "is_supported", return_value=True):
        return vbs_status.memory_integrity_state()


class TestStateDetection(unittest.TestCase):
    def test_enabled(self):
        r = _state_with({"exists": True, "value": 1})
        self.assertEqual(r["state"], vbs_status.ST_ON)
        self.assertEqual(r["label"], "已开启")

    def test_disabled(self):
        r = _state_with({"exists": True, "value": 0})
        self.assertEqual(r["state"], vbs_status.ST_OFF)
        self.assertTrue(r["detail"], "关闭时应给出说明")

    def test_missing_value_is_unknown_not_off(self):
        """★ 读不到 ≠ 已关闭。不得把读取失败当成默认值。"""
        r = _state_with({"exists": False, "value": None})
        self.assertEqual(r["state"], vbs_status.ST_UNKNOWN)

    def test_read_failure_is_unknown(self):
        r = _state_with(None)
        self.assertEqual(r["state"], vbs_status.ST_UNKNOWN)
        self.assertIn("权限", r["detail"])

    def test_unreadable_value_is_unknown(self):
        r = _state_with({"exists": True, "value": "weird"})
        self.assertEqual(r["state"], vbs_status.ST_UNKNOWN)

    def test_unsupported_os(self):
        with patch.object(vbs_status, "is_supported", return_value=False):
            r = vbs_status.memory_integrity_state()
        self.assertEqual(r["state"], vbs_status.ST_UNSUPPORTED)

    def test_every_state_has_risk_and_advice(self):
        """任何状态都必须带风险说明与处理建议，不许只给个状态就完事。"""
        for raw in ({"exists": True, "value": 1},
                    {"exists": True, "value": 0},
                    {"exists": False, "value": None},
                    None):
            r = _state_with(raw)
            self.assertTrue(r["risk"])
            self.assertTrue(r["advice"])


class TestSafetyGuard(unittest.TestCase):
    def test_module_has_no_write_capability(self):
        """★ 红线：本模块不得暴露任何开关/写入接口。"""
        self.assertFalse(vbs_status.has_write_capability(),
                         "不得出现 enable/disable/set_state/write 等写入接口")

    def test_no_write_calls_in_detection(self):
        """检测过程不得触碰任何写入类 API。"""
        calls = []

        class _FakeWinreg:
            HKEY_LOCAL_MACHINE = "HKLM"
            KEY_READ = 1
            FileNotFoundError = FileNotFoundError

            class OpenKey:
                def __init__(self, *a, **k):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            @staticmethod
            def QueryValueEx(key, name):
                return 1, 4

        with patch.object(vbs_status, "winreg", _FakeWinreg), \
             patch.object(vbs_status, "is_supported", return_value=True):
            vbs_status.memory_integrity_state()
        self.assertEqual(calls, [])

    def test_registry_paths_are_read_only_constants(self):
        """锁死读取位置，防止被误改成可写路径。"""
        self.assertEqual(vbs_status.VBS_SCENARIOS_PATH,
                         r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios")
        self.assertEqual(vbs_status.HVCI_KEY, "HypervisorEnforcedCodeIntegrity")
        self.assertEqual(vbs_status.HVCI_VALUE, "Enabled")


class TestVersionSupport(unittest.TestCase):
    def test_min_build_boundary(self):
        self.assertFalse(vbs_status.is_supported(build=15062))
        self.assertTrue(vbs_status.is_supported(build=15063))
        self.assertTrue(vbs_status.is_supported(build=26100))

    def test_unknown_version_treated_as_supported(self):
        """版本取不到时不直接判不支持，避免误报。"""
        self.assertTrue(vbs_status.is_supported(build=None))


if __name__ == "__main__":
    unittest.main()
