"""开机自启动（core/autostart.py）测试。

不碰真实注册表：用一个内存版 winreg 替身，验证写入 / 读回 / 删除 / 修路径。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import autostart  # noqa: E402


class _FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeReg:
    """够用的 winreg 替身：单键、单值。"""

    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        return _FakeKey()

    def OpenKey(self, root, path, reserved=0, access=0):
        return _FakeKey()

    def SetValueEx(self, key, name, reserved, type_, value):
        self.values[name] = value

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class AutostartBase(unittest.TestCase):
    def setUp(self):
        self.reg = _FakeReg()
        for p in (
            patch.object(autostart, "winreg", self.reg),
            patch.object(autostart, "_writes_blocked", return_value=False),
            # 默认模拟「没有管理员权限」：建计划任务失败 → 退回 Run 项
            patch.object(autostart, "_run_schtasks",
                         return_value=(1, "", "拒绝访问")),
        ):
            p.start()
            self.addCleanup(p.stop)


class TestCommands(AutostartBase):
    def test_frozen_uses_exe_path(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", r"C:\Apps\咚咚游戏助手.exe"):
            cmd = autostart.build_command()
        self.assertEqual(cmd, r'"C:\Apps\咚咚游戏助手.exe" --autostart')

    def test_source_uses_pythonw_and_main(self):
        tmp = Path(os.environ.get("TEMP", ".")) / "fake_py"
        with patch.object(sys, "frozen", False, create=True), \
                patch.object(sys, "executable", str(tmp / "python.exe")), \
                patch.object(os.path, "exists", return_value=True):
            cmd = autostart.build_command()
        self.assertIn("pythonw.exe", cmd)
        self.assertIn("main.py", cmd)

    def test_source_without_pythonw_falls_back(self):
        with patch.object(sys, "frozen", False, create=True), \
                patch.object(sys, "executable", r"C:\Python\python.exe"), \
                patch.object(os.path, "exists", return_value=False):
            cmd = autostart.build_command()
        self.assertIn("python.exe", cmd)


class TestTaskDefinition(AutostartBase):
    """计划任务要「登录即触发 + 高优先级 + 静默参数」。"""

    def test_xml_has_priority_and_no_delay(self):
        xml = autostart._task_xml()
        self.assertIn("<Priority>4</Priority>", xml)
        self.assertNotIn("<Delay>", xml, "登录触发器不该带延迟")
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", xml)
        self.assertIn("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>", xml)

    def test_xml_passes_autostart_flag(self):
        xml = autostart._task_xml()
        self.assertIn(autostart.AUTOSTART_FLAG, xml)

    def test_command_target_exists_handles_unquoted(self):
        exe = Path(os.environ.get("TEMP", ".")) / "exists_unquoted.exe"
        exe.write_text("x")
        self.addCleanup(lambda: exe.unlink(missing_ok=True))
        self.assertTrue(autostart._command_target_exists(f"{exe} --autostart"))
        self.assertFalse(autostart._command_target_exists(r"C://nope//gone.exe --autostart"))


class TestEnableDisable(AutostartBase):
    def test_enable_falls_back_to_run_without_admin(self):
        ok, msg = autostart.enable()
        self.assertTrue(ok, msg)
        self.assertIn("普通权限", msg, "没管理员时要如实说明这次是普通自启")
        self.assertTrue(autostart.is_enabled())
        self.assertEqual(self.reg.values[autostart.VALUE_NAME],
                         autostart.build_command())

    def test_enable_is_idempotent(self):
        autostart.enable()
        ok, cmd = autostart.enable()
        self.assertTrue(ok)
        self.assertEqual(len(self.reg.values), 1)

    def test_disable_removes_value(self):
        autostart.enable()
        ok, msg = autostart.disable()
        self.assertTrue(ok, msg)
        self.assertFalse(autostart.is_enabled())
        self.assertEqual(self.reg.values, {})

    def test_disable_when_absent_is_ok(self):
        ok, msg = autostart.disable()
        self.assertTrue(ok)
        self.assertIn("已关闭", msg)

    def test_write_blocked_in_tests(self):
        with patch.object(autostart, "_writes_blocked", return_value=True):
            ok, msg = autostart.enable()
        self.assertFalse(ok)
        self.assertIn("测试进程", msg)
        self.assertEqual(self.reg.values, {}, "测试进程绝不许写真实注册表")

    def test_sync_respects_flag(self):
        self.assertTrue(autostart.sync(True)[0])
        self.assertTrue(autostart.is_enabled())
        self.assertTrue(autostart.sync(False)[0])
        self.assertFalse(autostart.is_enabled())

    def test_readback_mismatch_reports_failure(self):
        """注册表没接受（写后读不回）→ 如实报失败。"""
        with patch.object(autostart, "current_command", return_value=""):
            ok, msg = autostart.enable()
        self.assertFalse(ok)
        self.assertIn("读回不一致", msg)


class TestAsAdminTask(AutostartBase):
    """有管理员权限时优先建「最高权限计划任务」，开机即管理员、不弹 UAC。"""

    def test_enable_prefers_task_and_drops_run_key(self):
        with patch.object(autostart, "_create_task",
                          return_value=(True, '"C:////App////x.exe"')), \
                patch.object(autostart, "_remove_run_key") as remove_run:
            self.reg.values[autostart.VALUE_NAME] = '"C:////old////x.exe"'
            ok, msg = autostart.enable()
        self.assertTrue(ok, msg)
        self.assertIn("管理员权限", msg)
        remove_run.assert_called_once()

    def test_enable_reports_task_failure_then_run(self):
        with patch.object(autostart, "_create_task",
                          return_value=(False, "拒绝访问")):
            ok, msg = autostart.enable()
        self.assertTrue(ok, msg)
        self.assertIn("普通权限", msg)

    def test_task_counts_as_enabled(self):
        with patch.object(autostart, "_run_schtasks",
                          return_value=(0, "任务名", "")):
            self.assertTrue(autostart.is_enabled())

    def test_disable_deletes_task_and_run(self):
        with patch.object(autostart, "_delete_task",
                          return_value=(True, "")) as delete_task:
            ok, msg = autostart.disable()
        self.assertTrue(ok, msg)
        delete_task.assert_called_once()


class TestRepair(AutostartBase):
    def test_noop_when_disabled(self):
        changed, msg = autostart.repair_if_needed()
        self.assertFalse(changed)
        self.assertEqual(msg, "")

    def test_noop_when_target_exists_and_flag_present(self):
        exe = Path(os.environ.get("TEMP", ".")) / "exists.exe"
        self.reg.values[autostart.VALUE_NAME] = f'"{exe}" {autostart.AUTOSTART_FLAG}'
        with patch.object(autostart, "_command_target_exists", return_value=True):
            changed, _msg = autostart.repair_if_needed()
        self.assertFalse(changed)

    def test_repairs_old_entry_without_flag(self):
        """老版本写进去的启动项没有 --autostart，要自动补上，否则开机弹窗口。"""
        exe = Path(os.environ.get("TEMP", ".")) / "exists.exe"
        self.reg.values[autostart.VALUE_NAME] = f'"{exe}"'
        with patch.object(autostart, "_command_target_exists", return_value=True):
            changed, msg = autostart.repair_if_needed()
        self.assertTrue(changed, msg)
        self.assertIn(autostart.AUTOSTART_FLAG,
                      self.reg.values[autostart.VALUE_NAME])

    def test_repairs_stale_path(self):
        self.reg.values[autostart.VALUE_NAME] = r'"C:\old\gone.exe"'
        with patch.object(autostart, "_command_target_exists", return_value=False):
            changed, msg = autostart.repair_if_needed()
        self.assertTrue(changed, msg)
        self.assertIn("已更新", msg)
        self.assertNotIn("gone.exe", self.reg.values[autostart.VALUE_NAME])


class TestCommandParsing(AutostartBase):
    def test_quoted_path_with_spaces(self):
        p = r"C:\Program Files\App\app.exe"
        self.assertTrue(autostart._command_target_exists(f'"{p}"')
                        is not None)   # 不存在也不该抛异常

    def test_empty_command(self):
        self.assertFalse(autostart._command_target_exists(""))
