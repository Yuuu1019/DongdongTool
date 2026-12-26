"""
Windows 游戏设置读写层测试

winreg 被整体替换成内存假实现（FakeWinreg），subprocess 也全部 mock：
测试不会读写真实注册表、不会真的执行 powercfg。
"""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import win_settings  # noqa: E402


class FakeWinreg:
    """内存版 winreg：只实现 win_settings 用到的那部分接口"""

    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_DWORD = 4
    REG_SZ = 1

    def __init__(self):
        self.keys = set()
        self.values = {}   # (path, name) -> (value, regtype)
        self.raise_on_open = None

    class _Key:
        def __init__(self, fake, path):
            self._fake = fake
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def OpenKey(self, hive, path, reserved=0, access=0):
        if self.raise_on_open is not None:
            raise self.raise_on_open
        if path not in self.keys:
            raise FileNotFoundError(path)
        return FakeWinreg._Key(self, path)

    def CreateKeyEx(self, hive, path, reserved=0, access=0):
        if self.raise_on_open is not None:
            raise self.raise_on_open
        self.keys.add(path)
        return FakeWinreg._Key(self, path)

    def QueryValueEx(self, key, name):
        item = self.values.get((key.path, name))
        if item is None:
            raise FileNotFoundError(name)
        return item

    def SetValueEx(self, key, name, reserved, regtype, value):
        self.values[(key.path, name)] = (value, regtype)

    def DeleteValue(self, key, name):
        if (key.path, name) not in self.values:
            raise FileNotFoundError(name)
        del self.values[(key.path, name)]

    def QueryInfoKey(self, key):
        count = sum(1 for (path, _name) in self.values if path == key.path)
        return (0, count, 0)

    def EnumValue(self, key, index):
        names = sorted(name for (path, name) in self.values if path == key.path)
        if index >= len(names):
            raise OSError("没有更多值")
        name = names[index]
        return (name,) + self.values[(key.path, name)]


class WinSettingsTestBase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeWinreg()
        p = patch.object(win_settings, "winreg", self.fake)
        p.start()
        self.addCleanup(p.stop)

        # ★ 原生电源接口必须一并断开：否则会读到本机真实的活动电源计划，
        #   让「电源计划解析」类测试变成依赖开发机的随机结果。
        p2 = patch.object(win_settings.power_native, "get_active_scheme_guid",
                          return_value=None)
        p2.start()
        self.addCleanup(p2.stop)
        p3 = patch.object(win_settings.power_native, "get_friendly_name",
                          return_value=None)
        p3.start()
        self.addCleanup(p3.stop)

    def put(self, path, name, value, regtype=FakeWinreg.REG_DWORD):
        self.fake.keys.add(path)
        self.fake.values[(path, name)] = (value, regtype)


class TestRegistryReadWrite(WinSettingsTestBase):
    def test_read_existing_value(self):
        self.put(r"A\B", "Flag", 1)
        spec = win_settings.read_value(r"A\B", "Flag")
        self.assertEqual(spec["value"], 1)
        self.assertTrue(spec["exists"])

    def test_read_missing_value_reports_not_exists(self):
        self.put(r"A\B", "Other", 1)
        spec = win_settings.read_value(r"A\B", "Flag")
        self.assertFalse(spec["exists"])
        self.assertIsNone(spec["value"])

    def test_read_missing_key_reports_not_exists(self):
        spec = win_settings.read_value(r"No\Such\Key", "Flag")
        self.assertFalse(spec["exists"])

    def test_read_error_returns_none_not_default(self):
        """读取失败必须返回 None，不能伪装成「值不存在」"""
        self.fake.raise_on_open = PermissionError("拒绝访问")
        self.assertIsNone(win_settings.read_value(r"A\B", "Flag"))

    def test_write_dword_and_string_types(self):
        win_settings.write_value(r"A\B", "Num", 1)
        win_settings.write_value(r"A\B", "Text", "a=1;")
        self.assertEqual(self.fake.values[(r"A\B", "Num")],
                         (1, FakeWinreg.REG_DWORD))
        self.assertEqual(self.fake.values[(r"A\B", "Text")],
                         ("a=1;", FakeWinreg.REG_SZ))

    def test_write_creates_missing_key(self):
        ok, _ = win_settings.write_value(r"New\Key", "Flag", 0)
        self.assertTrue(ok)
        self.assertIn(r"New\Key", self.fake.keys)

    def test_delete_value(self):
        self.put(r"A\B", "Flag", 1)
        ok, _ = win_settings.delete_value(r"A\B", "Flag")
        self.assertTrue(ok)
        self.assertNotIn((r"A\B", "Flag"), self.fake.values)

    def test_delete_missing_value_is_ok(self):
        ok, _ = win_settings.delete_value(r"A\B", "Flag")
        self.assertTrue(ok)


class TestRestoreValue(WinSettingsTestBase):
    def test_restores_existing_value(self):
        self.put(r"A\B", "Flag", 1)
        ok, msg = win_settings.restore_value(
            {"path": r"A\B", "name": "Flag", "value": 0, "exists": True}
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self.fake.values[(r"A\B", "Flag")][0], 0)

    def test_deletes_value_that_did_not_exist(self):
        self.put(r"A\B", "Flag", 1)
        ok, msg = win_settings.restore_value(
            {"path": r"A\B", "name": "Flag", "value": None, "exists": False}
        )
        self.assertTrue(ok, msg)
        self.assertNotIn((r"A\B", "Flag"), self.fake.values)

    def test_restore_reports_failure_when_write_fails(self):
        self.fake.raise_on_open = PermissionError("拒绝访问")
        ok, msg = win_settings.restore_value(
            {"path": r"A\B", "name": "Flag", "value": 0, "exists": True}
        )
        self.assertFalse(ok)
        self.assertIn("失败", msg)

    def test_restore_reports_failure_when_readback_mismatches(self):
        """写入后读回与记录不一致 → 必须报失败"""
        self.put(r"A\B", "Flag", 0)
        # 假装写入成功但实际没生效
        with patch.object(win_settings, "write_value",
                          return_value=(True, "已写入")):
            ok, _ = win_settings.restore_value(
                {"path": r"A\B", "name": "Flag", "value": 5, "exists": True}
            )
        self.assertFalse(ok, "读回不一致不能算恢复成功")

    def test_incomplete_spec_is_rejected(self):
        ok, _ = win_settings.restore_value({"path": r"A\B"})
        self.assertFalse(ok)


class TestDirectXFlags(unittest.TestCase):
    def test_parse_flags(self):
        flags = win_settings.parse_flags("AutoHDREnable=1;SwapEffectUpgradeEnable=0;")
        self.assertEqual(flags["AutoHDREnable"], "1")
        self.assertEqual(flags["SwapEffectUpgradeEnable"], "0")

    def test_parse_flags_ignores_junk(self):
        self.assertEqual(win_settings.parse_flags(";garbage;=;a=1;"), {"a": "1"})

    def test_merge_flag_replaces_existing(self):
        text = win_settings.merge_flag(
            "AutoHDREnable=1;SwapEffectUpgradeEnable=0;", "SwapEffectUpgradeEnable", "1"
        )
        flags = win_settings.parse_flags(text)
        self.assertEqual(flags["SwapEffectUpgradeEnable"], "1")
        self.assertEqual(flags["AutoHDREnable"], "1")

    def test_merge_flag_appends_when_missing(self):
        text = win_settings.merge_flag("AutoHDREnable=1;", "SwapEffectUpgradeEnable", "1")
        flags = win_settings.parse_flags(text)
        self.assertEqual(flags, {"AutoHDREnable": "1", "SwapEffectUpgradeEnable": "1"})

    def test_merge_flag_from_empty(self):
        text = win_settings.merge_flag("", "SwapEffectUpgradeEnable", "1")
        self.assertEqual(text, "SwapEffectUpgradeEnable=1;")


class TestGpuPreferences(WinSettingsTestBase):
    def test_lists_programs_but_not_global_settings(self):
        self.put(win_settings.DIRECTX_KEY, "D:/game.exe", "GpuPreference=2;",
                 FakeWinreg.REG_SZ)
        self.put(win_settings.DIRECTX_KEY, win_settings.DIRECTX_GLOBAL_VALUE,
                 "AutoHDREnable=1;", FakeWinreg.REG_SZ)

        prefs = win_settings.list_gpu_preferences()
        self.assertEqual(list(prefs), ["D:/game.exe"])

    def test_missing_key_returns_empty(self):
        self.assertEqual(win_settings.list_gpu_preferences(), {})

    def test_read_error_returns_none(self):
        self.fake.raise_on_open = PermissionError("拒绝访问")
        self.assertIsNone(win_settings.list_gpu_preferences())


class TestGetGpuPreference(WinSettingsTestBase):
    EXE = r"D:\Games\game.exe"

    def test_missing_value_is_default(self):
        info = win_settings.get_gpu_preference(self.EXE)
        self.assertEqual(info["state"], "default")
        self.assertFalse(info["spec"]["exists"])

    def test_high_performance(self):
        self.put(win_settings.DIRECTX_KEY, self.EXE, "GpuPreference=2;",
                 FakeWinreg.REG_SZ)
        self.assertEqual(win_settings.get_gpu_preference(self.EXE)["state"], "high")

    def test_power_saving(self):
        self.put(win_settings.DIRECTX_KEY, self.EXE, "GpuPreference=1;",
                 FakeWinreg.REG_SZ)
        self.assertEqual(
            win_settings.get_gpu_preference(self.EXE)["state"], "power_saving"
        )

    def test_explicit_system_default(self):
        self.put(win_settings.DIRECTX_KEY, self.EXE, "GpuPreference=0;",
                 FakeWinreg.REG_SZ)
        self.assertEqual(
            win_settings.get_gpu_preference(self.EXE)["state"], "default"
        )

    def test_other_flags_without_preference_is_unknown(self):
        """值存在但没有 GpuPreference（或无法识别）→ unknown，不能当作默认"""
        self.put(win_settings.DIRECTX_KEY, self.EXE, "AutoHDREnable=1;",
                 FakeWinreg.REG_SZ)
        self.assertEqual(
            win_settings.get_gpu_preference(self.EXE)["state"], "unknown"
        )

    def test_read_error_returns_none_not_default(self):
        self.fake.raise_on_open = PermissionError("拒绝访问")
        self.assertIsNone(win_settings.get_gpu_preference(self.EXE))


class TestSystemLevelPowerWrite(unittest.TestCase):
    """电源计划系统级持久化：直接写 HKLM，重启后 Windows 自己加载。

    背景（第 83 轮真机定位）：策略项
    HKLM\\SOFTWARE\\Policies\\Microsoft\\Power\\PowerSettings:ActivePowerScheme
    存在时，powercfg /setactive 直接报「多个组策略覆盖设置」，而系统启动值
    HKLM\\SYSTEM\\...\\PowerSchemes:ActivePowerScheme 又是另一个计划 ——
    于是「重启后电源计划变了」。两条键都得写。
    """

    GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"

    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(win_settings, "_system_write_allowed",
                     return_value=True).start()
        self.admin = patch.object(win_settings, "is_admin",
                                  return_value=True).start()
        self.exists = patch.object(win_settings, "scheme_exists",
                                   return_value=True).start()
        self.policy = patch.object(win_settings, "read_policy_active_scheme",
                                   return_value=None).start()
        self.readback = patch.object(win_settings, "read_system_active_scheme",
                                     return_value=self.GUID).start()
        self.set_value = patch.object(win_settings.winreg, "SetValueEx").start()
        self.open_key = patch.object(win_settings.winreg, "OpenKey").start()

    def test_rejects_without_admin(self):
        self.admin.return_value = False
        # 系统启动值不是目标、又没给提权 → 如实拒绝
        self.readback.return_value = "aaaaaaaa-0000-0000-0000-000000000001"
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertFalse(ok)
        self.assertIn("管理员", msg)
        self.set_value.assert_not_called()

    def test_normal_user_already_persisted_needs_nothing(self):
        """普通用户：powercfg 已把系统启动值写好 → 直接算成功，不弹 UAC。"""
        self.admin.return_value = False
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertTrue(ok, msg)
        self.assertIn("无需额外写入", msg)
        self.set_value.assert_not_called()

    def test_rejects_unknown_scheme(self):
        self.exists.return_value = False
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertFalse(ok)
        self.assertIn("没有这个电源计划", msg)
        self.set_value.assert_not_called()

    def test_writes_system_value(self):
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertTrue(ok, msg)
        self.set_value.assert_called_once()
        args = self.set_value.call_args.args
        self.assertEqual(args[1], "ActivePowerScheme")
        self.assertEqual(args[-1], self.GUID)

    def test_syncs_existing_policy_value(self):
        """策略项存在时必须一起改，否则开机策略刷新会把计划刷回去。"""
        self.policy.return_value = "66666666-6666-6666-6666-666666666666"
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertTrue(ok, msg)
        self.assertEqual(self.set_value.call_count, 2)
        self.assertIn("组策略", msg)
        paths = [c.args[1] for c in self.open_key.call_args_list]
        self.assertTrue(any("Policies" in p for p in paths), paths)
        self.assertTrue(any("PowerSchemes" in p for p in paths), paths)

    def test_does_not_create_policy_when_absent(self):
        ok, _msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertTrue(ok)
        self.assertEqual(self.set_value.call_count, 1, "原本没有策略就不该新建")

    def test_readback_mismatch_reports_failure(self):
        self.readback.return_value = "aaaaaaaa-0000-0000-0000-000000000001"
        ok, msg = win_settings.write_active_scheme_system(self.GUID)
        self.assertFalse(ok)
        self.assertIn("读回", msg)

    def test_no_elevate_without_flag(self):
        """非管理员 + 有策略锁定 + 没允许提权 → 如实说需要管理员，不偷偷弹 UAC。"""
        self.admin.return_value = False
        self.policy.return_value = "66666666-6666-6666-6666-666666666666"
        self.readback.return_value = "aaaaaaaa-0000-0000-0000-000000000001"
        ok, msg = win_settings.write_active_scheme_system(self.GUID, elevate=False)
        self.assertFalse(ok)
        self.assertIn("管理员", msg)

    def test_elevated_path_writes_via_uac(self):
        """允许提权时走 PowerShell 提权写，成功后读回校验。"""
        self.admin.return_value = False
        self.policy.return_value = "66666666-6666-6666-6666-666666666666"
        # 提权前读回是旧值，提权写完后读回应变成目标
        self.readback.side_effect = [
            "aaaaaaaa-0000-0000-0000-000000000001", self.GUID]
        with patch("core.monitor._run_elevated_powershell",
                   return_value=(0, None)) as elev:
            ok, msg = win_settings.write_active_scheme_system(
                self.GUID, elevate=True)
        self.assertTrue(ok, msg)
        elev.assert_called_once()
        self.assertIn("管理员授权", msg)

    def test_elevated_cancel_reports(self):
        self.admin.return_value = False
        self.policy.return_value = "66666666-6666-6666-6666-666666666666"
        self.readback.return_value = "aaaaaaaa-0000-0000-0000-000000000001"
        with patch("core.monitor._run_elevated_powershell",
                   return_value=(None, "已取消提权（UAC）")):
            ok, msg = win_settings.write_active_scheme_system(
                self.GUID, elevate=True)
        self.assertFalse(ok)
        self.assertIn("UAC", msg)


class TestSetActivePersistsAcrossReboot(unittest.TestCase):
    """powercfg 被策略拦、但系统层写入成功 → 算成功（重启后生效）。"""

    GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"

    def test_policy_blocked_but_system_write_ok(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(1, "", "存在多个组策略覆盖设置")), \
                patch.object(win_settings, "_native_fallback_allowed",
                             return_value=False), \
                patch.object(win_settings, "write_active_scheme_system",
                             return_value=(True, "系统活动计划已写入")):
            ok, msg = win_settings.set_active_power_scheme(self.GUID)
        self.assertTrue(ok, msg)
        self.assertIn("重启后", msg)

    def test_session_and_system_both_ok(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "", "")), \
                patch.object(win_settings, "write_active_scheme_system",
                             return_value=(True, "系统活动计划已写入")):
            ok, msg = win_settings.set_active_power_scheme(self.GUID)
        self.assertTrue(ok, msg)
        self.assertIn("仍然生效", msg)

    def test_session_ok_but_no_admin_says_may_revert(self):
        # 会话切换成功但系统值写不进去（策略锁定 + 无权限）→ 如实提醒重启会回退
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "", "")), \
                patch.object(win_settings, "read_system_active_scheme",
                             return_value="aaaaaaaa-0000-0000-0000-000000000001"), \
                patch.object(win_settings, "read_policy_active_scheme",
                             return_value="66666666-6666-6666-6666-666666666666"), \
                patch.object(win_settings, "write_active_scheme_system",
                             return_value=(False, "需要管理员权限")):
            ok, msg = win_settings.set_active_power_scheme(self.GUID)
        self.assertTrue(ok)
        self.assertIn("重启后可能回到原计划", msg)

    def test_elevate_flag_forwarded(self):
        """用户主动应用 → elevate=True 透传到系统写入（可弹一次 UAC）。"""
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "", "")), \
                patch.object(win_settings, "read_system_active_scheme",
                             return_value="aaaaaaaa-0000-0000-0000-000000000001"), \
                patch.object(win_settings, "read_policy_active_scheme",
                             return_value="66666666-6666-6666-6666-666666666666"), \
                patch.object(win_settings, "write_active_scheme_system",
                             return_value=(True, "ok")) as writer:
            win_settings.set_active_power_scheme(self.GUID, elevate=True)
        writer.assert_called_once_with(self.GUID, elevate=True)

    def test_normal_user_powercfg_persisted_no_elevation(self):
        """普通用户（无策略）：powercfg 已把系统值写好 → 成功且不提管理员。"""
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "", "")), \
                patch.object(win_settings, "read_system_active_scheme",
                             return_value=self.GUID), \
                patch.object(win_settings, "write_active_scheme_system") as writer:
            ok, msg = win_settings.set_active_power_scheme(self.GUID, elevate=True)
        self.assertTrue(ok, msg)
        self.assertIn("仍然生效", msg)
        self.assertNotIn("管理员", msg)
        writer.assert_not_called()

    def test_powercfg_ok_without_policy_trusts_windows(self):
        """无策略 + powercfg 成功：持久化交给 Windows，读回时序差也不弹 UAC。"""
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "", "")), \
                patch.object(win_settings, "read_system_active_scheme",
                             return_value="aaaaaaaa-0000-0000-0000-000000000001"), \
                patch.object(win_settings, "read_policy_active_scheme",
                             return_value=None), \
                patch.object(win_settings, "write_active_scheme_system") as writer:
            ok, msg = win_settings.set_active_power_scheme(self.GUID, elevate=True)
        self.assertTrue(ok, msg)
        self.assertIn("仍然生效", msg)
        writer.assert_not_called()


class TestPowerSchemes(unittest.TestCase):
    ACTIVE_OUTPUT = (
        "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)\n"
    )
    LIST_OUTPUT = (
        "现有电源使用方案 (* Active)\n"
        "-----------------------------------\n"
        "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡) *\n"
        "电源方案 GUID: 9589a38f-7c11-40a5-8c3f-1138b7ba9baf  (卓越性能)\n"
    )

    def _fake_run(self, stdout, returncode=0):
        return MagicMock(return_value=SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=""
        ))

    def setUp(self):
        # 本类只验证「文本解析」这条回退路径：必须把原生接口断开，
        # 否则会读到开发机真实的活动电源计划（PowerX v2），断言随机失效。
        for fn in ("get_active_scheme_guid", "get_friendly_name"):
            p = patch.object(win_settings.power_native, fn, return_value=None)
            p.start()
            self.addCleanup(p.stop)

    def test_active_scheme_parsing(self):
        with patch.object(win_settings.subprocess, "run",
                          self._fake_run(self.ACTIVE_OUTPUT)):
            guid, name = win_settings.get_active_power_scheme()
        self.assertEqual(guid, "381b4222-f694-41f0-9685-ff5bb260df2e")
        self.assertEqual(name, "平衡")

    def test_list_schemes_parsing(self):
        with patch.object(win_settings.subprocess, "run",
                          self._fake_run(self.LIST_OUTPUT)):
            schemes = win_settings.list_power_schemes()
        self.assertEqual(len(schemes), 2)
        self.assertEqual(schemes[1][1], "卓越性能")

    def test_english_output_also_parses(self):
        text = ("Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  "
                "(Balanced)\n")
        with patch.object(win_settings.subprocess, "run", self._fake_run(text)):
            guid, name = win_settings.get_active_power_scheme()
        self.assertEqual(name, "Balanced")

    def test_command_failure_returns_empty(self):
        with patch.object(win_settings.subprocess, "run",
                          self._fake_run("", returncode=1)):
            self.assertEqual(win_settings.get_active_power_scheme(), (None, None))
            self.assertEqual(win_settings.list_power_schemes(), [])

    def test_command_exception_returns_empty(self):
        with patch.object(win_settings.subprocess, "run",
                          MagicMock(side_effect=OSError("powercfg 不存在"))):
            self.assertEqual(win_settings.get_active_power_scheme(), (None, None))

    # ── 不同 GUID 区分 ──
    def test_distinguishes_different_guids(self):
        text = (
            "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)\n"
            "电源方案 GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (高性能)\n"
            "电源方案 GUID: a1841308-3541-4fab-bc81-f71556f20b4a  (节能)\n"
        )
        with patch.object(win_settings.subprocess, "run",
                          MagicMock(return_value=SimpleNamespace(
                              returncode=0, stdout=text, stderr=""))):
            schemes = win_settings.list_power_schemes()
        guids = [g for g, _ in schemes]
        self.assertEqual(len(guids), 3)
        # 每个 GUID 与名称严格对应
        self.assertEqual(dict(schemes)["8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"], "高性能")
        self.assertEqual(dict(schemes)["a1841308-3541-4fab-bc81-f71556f20b4a"], "节能")

    # ── 用户确认后的切换：必须用参数列表，禁止 shell，失败不虚报 ──
    def test_setactive_valid_guid_uses_argument_list(self):
        guid = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
        runner = MagicMock(return_value=SimpleNamespace(
            returncode=0, stdout="", stderr=""))
        with patch.object(win_settings.subprocess, "run", runner):
            ok, msg = win_settings.set_active_power_scheme(guid)
        self.assertTrue(ok, msg)
        args, kwargs = runner.call_args
        # 参数列表形式，绝不使用 shell=True
        self.assertEqual(args[0], ["powercfg", "/setactive", guid])
        self.assertFalse(kwargs.get("shell", False))

    def test_setactive_invalid_guid_rejected_without_powercfg_call(self):
        runner = MagicMock()
        with patch.object(win_settings.subprocess, "run", runner):
            ok, msg = win_settings.set_active_power_scheme("not-a-guid")
        self.assertFalse(ok)
        self.assertIn("无效", msg)
        runner.assert_not_called()

    def test_setactive_command_failure_reports_real_reason(self):
        guid = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
        runner = MagicMock(return_value=SimpleNamespace(
            returncode=1, stdout="", stderr="拒绝访问"))
        with patch.object(win_settings.subprocess, "run", runner):
            ok, msg = win_settings.set_active_power_scheme(guid)
        self.assertFalse(ok)
        # 失败后如实报告，绝不伪装成功
        self.assertIn("失败", msg)
        self.assertIn("1", msg)

    def test_scan_is_read_only_no_setactive_invoked(self):
        """扫描（读活动计划 + 列计划）不得触发 /setactive 写入。"""
        runner = MagicMock(return_value=SimpleNamespace(
            returncode=0,
            stdout="电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)\n",
            stderr=""))
        with patch.object(win_settings.subprocess, "run", runner):
            win_settings.get_active_power_scheme()
            win_settings.list_power_schemes()
        for call in runner.call_args_list:
            self.assertNotIn("/setactive", call.args[0])


# ══════ 鼠标加速度（SystemParametersInfoW SPI_GETMOUSE / SPI_SETMOUSE） ══════
class TestMouseParams(unittest.TestCase):
    """全部走 mock 的 user32.SystemParametersInfoW，零真实系统调用。"""

    def _make_user32(self, state):
        """构造一个 user32 mock：state 字典里保存当前鼠标参数。"""
        u32 = MagicMock()

        def spi(action, _ui, pv, flags):
            if action == win_settings.SPI_GETMOUSE:
                if not state.get("get_return", True):
                    return False
                # pv 是 (c_int * 3) 数组：把当前状态写进去
                pv[0] = int(state["params"][0])
                pv[1] = int(state["params"][1])
                pv[2] = int(state["params"][2])
                return True
            if action == win_settings.SPI_SETMOUSE:
                if not state.get("set_return", True):
                    return False   # 失败：系统参数不改变
                state["params"] = [int(pv[0]), int(pv[1]), int(pv[2])]
                state["last_flags"] = int(flags)
                return True
            return False

        u32.SystemParametersInfoW.side_effect = spi
        return u32

    def test_read_returns_three_params(self):
        state = {"params": [3, 7, 1]}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            self.assertEqual(win_settings.read_mouse_params(), [3, 7, 1])

    def test_read_failure_returns_none(self):
        state = {"params": [0, 0, 0], "get_return": False}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            self.assertIsNone(win_settings.read_mouse_params())

    def test_read_exception_returns_none(self):
        u32 = MagicMock()
        u32.SystemParametersInfoW.side_effect = OSError("boom")
        with patch.object(win_settings, "_user32", return_value=u32):
            self.assertIsNone(win_settings.read_mouse_params())

    def test_mouse_acceleration_enabled_helper(self):
        state = {"params": [0, 0, 1]}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            self.assertTrue(win_settings.mouse_acceleration_enabled())
        state["params"] = [0, 0, 0]
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            self.assertFalse(win_settings.mouse_acceleration_enabled())
        with patch.object(win_settings, "_user32", return_value=self._make_user32(
            {"params": [0, 0, 0], "get_return": False}
        )):
            self.assertIsNone(win_settings.mouse_acceleration_enabled())

    def test_write_sends_full_params_with_inifile_and_sendchange(self):
        state = {"params": [1, 1, 1]}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            ok, msg = win_settings.write_mouse_params([5, 9, 0])
        self.assertTrue(ok, msg)
        self.assertEqual(state["params"], [5, 9, 0])
        self.assertEqual(
            state["last_flags"],
            win_settings.SPIF_UPDATEINIFILE | win_settings.SPIF_SENDCHANGE,
        )

    def test_write_rejects_incomplete_params(self):
        with patch.object(win_settings, "_user32") as u32:
            ok, msg = win_settings.write_mouse_params([1, 2])
        self.assertFalse(ok)
        self.assertIn("不完整", msg)
        u32.SystemParametersInfoW.assert_not_called()

    def test_write_system_call_failure_reported(self):
        state = {"params": [0, 0, 1], "set_return": False}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            ok, msg = win_settings.write_mouse_params([0, 0, 0])
        self.assertFalse(ok)
        self.assertIn("失败", msg)
        # 系统参数未改变
        self.assertEqual(state["params"], [0, 0, 1])

    def test_restore_writes_exact_snapshot_params(self):
        state = {"params": [0, 0, 0]}
        with patch.object(win_settings, "_user32",
                          return_value=self._make_user32(state)):
            ok, msg = win_settings.restore_mouse_params(
                {"params": [3, 7, 1]}
            )
        self.assertTrue(ok, msg)
        self.assertEqual(state["params"], [3, 7, 1])

    def test_restore_readback_mismatch_reports_failure(self):
        """读回与原值不一致 → 必须报告失败。"""
        u32 = MagicMock()

        def spi(action, _ui, pv, flags):
            if action == win_settings.SPI_SETMOUSE:
                # 假装写入但不实际改变系统状态
                return True
            if action == win_settings.SPI_GETMOUSE:
                return True   # 读回仍是默认值
            return False

        u32.SystemParametersInfoW.side_effect = spi
        with patch.object(win_settings, "_user32", return_value=u32):
            ok, msg = win_settings.restore_mouse_params(
                {"params": [3, 7, 1]}
            )
        self.assertFalse(ok)
        self.assertIn("不一致", msg)

    def test_restore_incomplete_spec_rejected(self):
        ok, msg = win_settings.restore_mouse_params({"params": [1, 2]})
        self.assertFalse(ok)
        self.assertIn("不完整", msg)


if __name__ == "__main__":
    unittest.main()
