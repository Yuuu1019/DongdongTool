"""ICC「假成功」回归测试（第 62 轮）。

背景：`SetICMProfileW` 在 Windows 11 24H2 上对显示器是**假成功** —— 返回 TRUE，
但只改了临时 DC 的关联，ReleaseDC 后就没了，系统当前色彩配置一点没变。
实测：v2 / v4 两种 profile、色彩目录内 / 外两种位置，四种组合全部「返回成功、
读回未变」。所以 set_icc 必须读回校验，不能再把「调用成功」当成「已生效」。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import sys_settings  # noqa: E402


class TestSameProfileName(unittest.TestCase):
    def test_basename_match_ignores_case(self):
        a = r"C:\Windows\System32\spool\drivers\color\Foo.ICC"
        b = r"C:\WINDOWS\system32\SPOOL\drivers\color\foo.icc"
        self.assertTrue(sys_settings._same_profile_name(a, b))

    def test_basename_only(self):
        """GetICMProfileW 有时只给文件名，必须按文件名比。"""
        self.assertTrue(sys_settings._same_profile_name("foo.icc", r"D:\x\foo.icc"))

    def test_different_profiles(self):
        self.assertFalse(sys_settings._same_profile_name("a.icc", "b.icc"))

    def test_empty_is_false(self):
        self.assertFalse(sys_settings._same_profile_name("", "a.icc"))
        self.assertFalse(sys_settings._same_profile_name("a.icc", ""))


class TestApplyVerification(unittest.TestCase):
    """读回与目标不一致 → 必须报失败，不能返回「已应用」。"""

    def _call(self, set_ok, current, target):
        with patch.object(sys_settings, "_set_icc_win32",
                          return_value=(set_ok, "ICC 已应用")), \
                patch.object(sys_settings, "get_current_icc", return_value=current), \
                patch.object(sys_settings, "write_blocked_reason", return_value=None):
            return sys_settings.set_icc(target)

    def test_unchanged_profile_reports_failure(self):
        ok, msg = self._call(True, r"C:\color\old.icc", r"C:\color\new.icc")
        self.assertFalse(ok, "读回没变却报成功 = 骗用户")
        self.assertIn("old.icc", msg)
        self.assertIn("没有生效", msg)

    def test_changed_profile_reports_success(self):
        ok, msg = self._call(True, r"C:\color\new.icc", r"C:\color\new.icc")
        self.assertTrue(ok, msg)

    def test_unreadable_current_does_not_claim_success_change(self):
        """读不到当前配置（返回空）时不做否定，保持原有语义。"""
        ok, msg = self._call(True, "", r"C:\color\new.icc")
        self.assertTrue(ok, msg)

    def test_set_failed_is_untouched(self):
        ok, msg = self._call(False, r"C:\color\now.icc", r"C:\color\new.icc")
        self.assertFalse(ok)
        self.assertNotIn("没有生效", msg, "本来就是失败，不该再叠一层校验文案")

    def test_restore_empty_path_skips_verification(self):
        """path 为空 = 清除关联，没有目标可比，不做校验。"""
        ok, _msg = self._call(True, r"C:\color\old.icc", "")
        self.assertTrue(ok)


class TestDefinitiveReasonNotMasked(unittest.TestCase):
    """文件级失败（不存在/非显示器 profile）必须原样返回，不能被 ACM 提示盖掉。"""

    def test_missing_file_reason_passthrough(self):
        with patch.object(sys_settings, "write_blocked_reason", return_value=None), \
                patch("core.icc_apply.apply_icc",
                      return_value=(False, r"文件不存在：C:\a.icc")), \
                patch.object(sys_settings, "_set_icc_win32") as legacy:
            ok, msg = sys_settings.set_icc(r"C:\a.icc")
        self.assertFalse(ok)
        self.assertIn("文件不存在", msg)
        self.assertNotIn("ACM", msg)
        legacy.assert_not_called()

    def test_non_monitor_profile_reason_passthrough(self):
        with patch.object(sys_settings, "write_blocked_reason", return_value=None), \
                patch("core.icc_apply.apply_icc",
                      return_value=(False, "这不是显示器用的 ICC（设备类别是「prtr」）")), \
                patch.object(sys_settings, "_set_icc_win32") as legacy:
            ok, msg = sys_settings.set_icc(r"C:\a.icc")
        self.assertFalse(ok)
        self.assertIn("显示器", msg)
        legacy.assert_not_called()


class TestVerificationLeavesNoDisplayTouch(unittest.TestCase):
    def test_no_real_api_calls_in_tests(self):
        """确认默认（非 mock）路径在测试进程里被拦截，不碰真机。"""
        blocked = sys_settings.write_blocked_reason()
        self.assertIsNotNone(blocked, "测试进程必须被闸拦住")


if __name__ == "__main__":
    unittest.main()
