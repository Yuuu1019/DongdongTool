"""停止 / 恢复 Windows 更新的核心逻辑测试。

全部用假的服务表 + 假注册表，不碰真实系统：这模块会改服务启动类型，
真跑一遍等于把开发机的更新停掉。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import windows_update as wu  # noqa: E402

AU = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
WU_KEY = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate"


class _FakeSystem:
    """内存里的服务表 + 策略表，模拟一台 Windows 机器。"""

    def __init__(self, starts=None, policy=None, admin=True):
        self.starts = dict(starts if starts is not None else
                           {"wuauserv": 3, "UsoSvc": 2, "WaaSMedicSvc": 3})
        self.policy = dict(policy or {})
        self.admin = admin
        self.snapshot = None
        self.sc_calls = []

    # ── 模拟 sc ──
    def sc(self, *args):
        self.sc_calls.append(args)
        if args and args[0] == "config" and len(args) >= 4:
            name = args[1]
            arg = args[3] if len(args) > 3 else ""
            # 兼容 ("config", name, "start=", "disabled") 的传参形式
            value = {"auto": 2, "demand": 3, "disabled": 4}.get(arg)
            if value is None:
                return 87, ""
            if name not in self.starts:
                return 1060, ""
            self.starts[name] = value
            return 0, ""
        if args and args[0] == "stop":
            return 0, ""
        if args and args[0] == "start":
            return 0, ""
        return 0, ""

    def read_start(self, name):
        return self.starts.get(name)

    def read_policy(self, path, name):
        return self.policy.get(f"{path}|{name}")

    def write_policy(self, path, name, value):
        self.policy[f"{path}|{name}"] = int(value)
        return True

    def delete_policy(self, path, name):
        self.policy.pop(f"{path}|{name}", None)
        return True

    def save_snapshot(self, data):
        self.snapshot = data
        return True

    def load_snapshot(self):
        return self.snapshot

    def drop_snapshot(self):
        self.snapshot = None


def _patch(fs):
    return mock.patch.multiple(
        wu,
        elevate=mock.Mock(is_admin=lambda: fs.admin),
        _sc=fs.sc,
        _read_service_start=fs.read_start,
        _read_policy=fs.read_policy,
        _write_policy=fs.write_policy,
        _delete_policy=fs.delete_policy,
        _save_snapshot=fs.save_snapshot,
        _load_snapshot=fs.load_snapshot,
        _drop_snapshot=fs.drop_snapshot,
    )


class TestReadStatus(unittest.TestCase):
    def test_on_by_default(self):
        fs = _FakeSystem()
        with _patch(fs):
            st = wu.read_status()
        self.assertEqual(st["state"], "on")
        self.assertFalse(st["stopped"])

    def test_stopped_requires_policy_and_all_services_disabled(self):
        fs = _FakeSystem({"wuauserv": 4, "UsoSvc": 4, "WaaSMedicSvc": 4},
                         {f"{AU}|NoAutoUpdate": 1, f"{WU_KEY}|SetDisableUXWUAccess": 1})
        with _patch(fs):
            st = wu.read_status()
        self.assertEqual(st["state"], "stopped")
        self.assertTrue(st["stopped"])

    def test_half_done_is_partial(self):
        fs = _FakeSystem({"wuauserv": 4, "UsoSvc": 3, "WaaSMedicSvc": 3},
                         {f"{AU}|NoAutoUpdate": 1})
        with _patch(fs):
            st = wu.read_status()
        self.assertEqual(st["state"], "partial")

    def test_missing_service_does_not_break_status(self):
        """Win10 早期版本没有 UsoSvc / WaaSMedicSvc，不能因此判成未停。"""
        fs = _FakeSystem({"wuauserv": 4},
                         {f"{AU}|NoAutoUpdate": 1, f"{WU_KEY}|SetDisableUXWUAccess": 1})
        with _patch(fs):
            st = wu.read_status()
        self.assertEqual(st["state"], "stopped")


class TestStopUpdates(unittest.TestCase):
    def test_requires_admin(self):
        fs = _FakeSystem(admin=False)
        with _patch(fs):
            ok, code, _ = wu.stop_updates()
        self.assertFalse(ok)
        self.assertEqual(code, "need_admin")
        self.assertEqual(fs.sc_calls, [], "没权限时不该尝试改服务")

    def test_stops_services_and_writes_policy(self):
        fs = _FakeSystem()
        with _patch(fs):
            ok, code, _ = wu.stop_updates()
            st = wu.read_status()
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertEqual(st["state"], "stopped")
        self.assertEqual(fs.starts["wuauserv"], 4)
        self.assertEqual(fs.policy[f"{AU}|NoAutoUpdate"], 1)

    def test_snapshot_keeps_original_values(self):
        fs = _FakeSystem({"wuauserv": 3, "UsoSvc": 2, "WaaSMedicSvc": 3})
        with _patch(fs):
            wu.stop_updates()
        self.assertIsNotNone(fs.snapshot)
        self.assertEqual(fs.snapshot["services"]["wuauserv"], 3)
        self.assertEqual(fs.snapshot["services"]["UsoSvc"], 2)
        self.assertIsNone(fs.snapshot["policy"][f"{AU}|NoAutoUpdate"])

    def test_already_stopped_does_not_overwrite_snapshot(self):
        fs = _FakeSystem({"wuauserv": 4, "UsoSvc": 4, "WaaSMedicSvc": 4},
                         {f"{AU}|NoAutoUpdate": 1, f"{WU_KEY}|SetDisableUXWUAccess": 1})
        fs.snapshot = {"services": {"wuauserv": 3}}
        with _patch(fs):
            ok, code, _ = wu.stop_updates()
        self.assertTrue(ok)
        self.assertEqual(code, "already")
        self.assertEqual(fs.snapshot["services"]["wuauserv"], 3,
                         "已经是停止状态时不该重拍快照，否则恢复会恢复成停止")

    def test_partial_when_service_refuses(self):
        fs = _FakeSystem()
        fs.starts["WaaSMedicSvc"] = 3

        def stubborn(*args):
            if len(args) >= 2 and args[1] == "WaaSMedicSvc":
                return 5, "拒绝访问"
            return _FakeSystem.sc(fs, *args)

        with _patch(fs), mock.patch.object(wu, "_sc", stubborn):
            ok, code, detail = wu.stop_updates()
        self.assertFalse(ok)
        self.assertEqual(code, "partial")
        self.assertIn("WaaSMedicSvc", detail)


class TestResumeUpdates(unittest.TestCase):
    def test_restores_snapshot_values(self):
        fs = _FakeSystem({"wuauserv": 4, "UsoSvc": 4, "WaaSMedicSvc": 4},
                         {f"{AU}|NoAutoUpdate": 1, f"{WU_KEY}|SetDisableUXWUAccess": 1})
        fs.snapshot = {
            "services": {"wuauserv": 3, "UsoSvc": 2, "WaaSMedicSvc": 3},
            "policy": {f"{AU}|NoAutoUpdate": None,
                       f"{WU_KEY}|SetDisableUXWUAccess": None},
        }
        with _patch(fs):
            ok, code, _ = wu.resume_updates()
            st = wu.read_status()
        self.assertTrue(ok, code)
        self.assertEqual(st["state"], "on")
        self.assertEqual(fs.starts["wuauserv"], 3)
        self.assertEqual(fs.starts["UsoSvc"], 2)
        self.assertNotIn(f"{AU}|NoAutoUpdate", fs.policy, "原来不存在的策略值要删掉")

    def test_without_snapshot_falls_back_to_windows_defaults(self):
        fs = _FakeSystem({"wuauserv": 4, "UsoSvc": 4, "WaaSMedicSvc": 4},
                         {f"{AU}|NoAutoUpdate": 1, f"{WU_KEY}|SetDisableUXWUAccess": 1})
        with _patch(fs):
            ok, code, _ = wu.resume_updates()
        self.assertTrue(ok, code)
        self.assertEqual(fs.starts["wuauserv"], 3)
        self.assertEqual(fs.starts["UsoSvc"], 2)
        self.assertEqual(fs.starts["WaaSMedicSvc"], 3)
        self.assertEqual(fs.policy, {})

    def test_resume_requires_admin(self):
        fs = _FakeSystem(admin=False)
        with _patch(fs):
            ok, code, _ = wu.resume_updates()
        self.assertFalse(ok)
        self.assertEqual(code, "need_admin")


class TestSnapshotFile(unittest.TestCase):
    def test_round_trip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, wu.SNAPSHOT_NAME)
            with mock.patch.object(wu, "snapshot_path", return_value=path):
                self.assertIsNone(wu._load_snapshot())
                self.assertTrue(wu._save_snapshot({"services": {"wuauserv": 3}}))
                self.assertEqual(wu._load_snapshot()["services"]["wuauserv"], 3)
                wu._drop_snapshot()
                self.assertIsNone(wu._load_snapshot())


if __name__ == "__main__":
    unittest.main()
