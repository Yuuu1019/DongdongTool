"""
core.power_plan 服务层测试

所有 powercfg 写入均 mock，绝不切换真实电源计划。快照走 SnapshotStore 的
内存模式（_path=""），不落盘。覆盖 apply_power_plan / restore_power_plan
以及 list_power_schemes / get_active_power_scheme 的薄封装委托。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import win_settings
from core import power_plan
from core.snapshot import SnapshotStore

CURRENT = "381b4222-f694-41f0-9685-ff5bb260df2e"   # 平衡（当前活动）
TARGET = "9589a38f-7c11-40a5-8c3f-1138b7ba9baf"    # 卓越性能（目标）
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"      # 高性能
NEW_GUID = "aaaaaaaa-0000-0000-0000-000000000001"  # 克隆生成的新 GUID


class PowerPlanTestBase(unittest.TestCase):
    def setUp(self):
        # 内存模式快照：写盘被跳过，不触碰真实恢复状态文件
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}
        # 锁定状态复位，避免用例间串扰
        power_plan.reset_lock_state()

        # 注意：patch.object(...).start() 返回的就是被注入的 MagicMock 本身，
        # 把它存到 self.* 才能对真实 mock 做断言 / side_effect。
        self.set_active = patch.object(
            win_settings, "set_active_power_scheme",
            MagicMock(return_value=(True, "已切换"))).start()
        self.active = patch.object(
            win_settings, "get_active_power_scheme",
            MagicMock(return_value=(CURRENT, "平衡"))).start()
        self.schemes = patch.object(
            win_settings, "list_power_schemes",
            MagicMock(return_value=[(CURRENT, "平衡"),
                                    (TARGET, "卓越性能")])).start()
        self.addCleanup(patch.stopall)


class PowerPlanServiceTestBase(PowerPlanTestBase):
    """带真实落盘锁文件 + powercfg 写 mock 的服务层测试基类。"""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="ppt_lock_")
        self._lock_file = os.path.join(self._tmp, "power_lock.json")
        power_plan.init(lock_path=self._lock_file)
        # 服务层测试默认本机含 高性能 / 克隆生成的「竞技低延迟」计划
        self.schemes.return_value = [
            (CURRENT, "平衡"), (TARGET, "卓越性能"),
            (HIGH, "高性能"), (NEW_GUID, "竞技低延迟"),
        ]
        # powercfg 写命令统一 mock：默认成功，out 含新 GUID 供克隆解析
        self.powercfg = patch.object(
            win_settings, "_run_powercfg_raw",
            MagicMock(return_value=(0, NEW_GUID, ""))).start()
        self.addCleanup(patch.stopall)


class TestApplyPowerPlan(PowerPlanTestBase):
    """apply_power_plan：用户明确选择目标后才切换，并如实报告结果。"""

    def test_no_target_does_not_write(self):
        """未选择目标（None / 空）时不执行任何写入。"""
        ok, msg = power_plan.apply_power_plan(None)
        self.assertFalse(ok)
        self.assertIn("无效", msg)
        self.set_active.assert_not_called()

        ok, msg = power_plan.apply_power_plan("")
        self.assertFalse(ok)
        self.set_active.assert_not_called()

    def test_invalid_guid_does_not_write(self):
        ok, msg = power_plan.apply_power_plan("not-a-guid")
        self.assertFalse(ok)
        self.assertIn("无效", msg)
        self.set_active.assert_not_called()

    def test_snapshot_persist_failure_does_not_change(self):
        """快照持久化失败时不修改活动计划。"""
        with patch.object(SnapshotStore, "capture", return_value=False):
            ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertFalse(ok)
        self.assertIn("取消", msg)
        self.set_active.assert_not_called()
        self.assertFalse(SnapshotStore.has_pending())

    def test_apply_target_after_user_selection(self):
        """用户确认后应用目标计划，并记录原计划快照。"""
        self.active.side_effect = [
            (CURRENT, "平衡"),
            (TARGET, "卓越性能"),
        ]
        ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(TARGET, elevate=False)
        self.assertTrue(
            SnapshotStore.profile_has_pending(power_plan.POWER_PROFILE_ID))

    def test_command_failure_does_not_fake_success(self):
        """命令失败必须如实报告，不虚报成功。"""
        self.set_active.return_value = (
            False, "切换电源计划失败（powercfg 返回 1）：拒绝访问")
        ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertFalse(ok)
        self.assertIn("失败", msg)

    def test_readback_mismatch_reports_failure(self):
        """写回后读回 GUID 不一致必须报告失败。"""
        self.active.side_effect = [
            (CURRENT, "平衡"),
            (CURRENT, "平衡"),   # 读回没变
        ]
        ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertFalse(ok)
        self.assertIn("校验未通过", msg)


class TestRestorePowerPlan(PowerPlanTestBase):
    """restore_power_plan：恢复应用前记录的活动计划 GUID。"""

    def test_restore_original_plan(self):
        SnapshotStore.capture(power_plan.POWER_PROFILE_ID, "电源计划", "power",
                              {"guid": CURRENT, "name": "平衡"})
        self.active.return_value = (CURRENT, "平衡")
        ok, msg = power_plan.restore_power_plan()
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(CURRENT)
        self.assertFalse(
            SnapshotStore.profile_has_pending(power_plan.POWER_PROFILE_ID))

    def test_restore_without_snapshot_reports(self):
        # 第 76 轮起：没有待恢复快照时会看 power_last.json（手动切换留的）。
        # 这里把两边都清空，验证「真的没有记录」时的提示。
        with patch.object(power_plan, "load_last", return_value=None):
            ok, msg = power_plan.restore_power_plan()
        self.assertFalse(ok)
        self.assertIn("没有", msg)

    def test_restore_failure_keeps_snapshot(self):
        """原计划不存在 / 写入失败：如实报告且不删除快照。"""
        SnapshotStore.capture(power_plan.POWER_PROFILE_ID, "电源计划", "power",
                              {"guid": CURRENT, "name": "平衡"})
        self.set_active.return_value = (False, "计划不存在或已删除")
        ok, msg = power_plan.restore_power_plan()
        self.assertFalse(ok)
        self.assertTrue(
            SnapshotStore.profile_has_pending(power_plan.POWER_PROFILE_ID))


class TestPowerPlanWrappers(PowerPlanTestBase):
    """list_power_schemes / get_active_power_scheme 薄封装委托 win_settings。"""

    def test_list_schemes_delegates(self):
        result = power_plan.list_power_schemes()
        self.schemes.assert_called_once()
        self.assertEqual(result, [(CURRENT, "平衡"), (TARGET, "卓越性能")])

    def test_get_active_delegates(self):
        guid, name = power_plan.get_active_power_scheme()
        self.active.assert_called_once()
        self.assertEqual(guid, CURRENT)
        self.assertEqual(name, "平衡")


class TestLockUnlock(PowerPlanServiceTestBase):
    """锁定 / 解锁：持久化到应用私有 JSON，不改任何 GUID，且阻止写操作。"""

    def test_unlocked_by_default(self):
        self.assertFalse(power_plan.is_power_plan_locked())

    def test_lock_persists_to_file(self):
        ok, msg = power_plan.lock_power_plan()
        self.assertTrue(ok, msg)
        self.assertTrue(power_plan.is_power_plan_locked())
        # 重新从文件读出，确认真落盘
        with open(self._lock_file, "r", encoding="utf-8") as f:
            self.assertTrue(__import__("json").load(f).get("locked"))

    def test_unlock_persists(self):
        power_plan.lock_power_plan()
        ok, msg = power_plan.unlock_power_plan()
        self.assertTrue(ok, msg)
        self.assertFalse(power_plan.is_power_plan_locked())

    def test_lock_does_not_change_any_scheme(self):
        power_plan.lock_power_plan()
        # 锁定只写 JSON，绝不该触发 powercfg 写命令
        self.powercfg.assert_not_called()
        self.set_active.assert_not_called()

    def test_apply_blocked_when_locked(self):
        power_plan.lock_power_plan()
        ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertFalse(ok)
        self.assertIn("锁定", msg)
        self.set_active.assert_not_called()

    def test_clone_blocked_when_locked(self):
        power_plan.lock_power_plan()
        ok, msg = power_plan.clone_scheme(HIGH, "我的计划", {})
        self.assertFalse(ok)
        self.assertIn("锁定", msg)
        self.powercfg.assert_not_called()

    def test_apply_allowed_after_unlock(self):
        power_plan.lock_power_plan()
        power_plan.unlock_power_plan()
        self.active.side_effect = [(CURRENT, "平衡"), (TARGET, "卓越性能")]
        ok, msg = power_plan.apply_power_plan(TARGET)
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(TARGET, elevate=False)


class TestCloneScheme(PowerPlanServiceTestBase):
    """克隆电源计划：有限白名单参数（仅供内置预设复用）。"""

    def test_clone_uses_duplicatescheme_not_powercopy(self):
        """第 76 轮：powercfg 没有 /powercopy，必须用 -duplicatescheme。

        旧实现调 /powercopy，实测返回「参数无效」，所以「竞技低延迟」
        从来没成功过一次。
        """
        self.powercfg.side_effect = [
            (0, NEW_GUID, ""),
            (0, "", ""),
        ]
        ok, msg = power_plan.clone_scheme(HIGH, "我的电竞计划", {})
        self.assertTrue(ok, msg)
        calls = [c.args[0] for c in self.powercfg.call_args_list]
        self.assertEqual(calls[0][0], "-duplicatescheme")
        self.assertEqual(calls[1][:2], ["/changename", NEW_GUID])

    def test_clone_applies_whitelist_params(self):
        self.powercfg.side_effect = [
            (0, NEW_GUID, ""),
            (0, "", ""),
            (0, "", ""),   # processor_state_min_ac
            (0, "", ""),   # usb_selective_suspend
        ]
        ok, msg = power_plan.clone_scheme(
            HIGH, "低延迟副本",
            {"processor_state_min_ac": 100, "usb_selective_suspend": "off"})
        self.assertTrue(ok, msg)
        joined = " ".join(str(a) for c in self.powercfg.call_args_list for a in c.args[0])
        self.assertIn("893dee8e-2bef-41e0-89c6-b55d0929964c", joined)
        self.assertIn("48e6b7a6-50f5-4782-a5d4-53bb8f07e226", joined)
        self.assertIn("48e6b7a6-50f5-4782-a5d4-53bb8f07e226", joined)
        self.assertIn("100", joined)
        self.assertIn("0", joined)

    def test_clone_rejects_non_whitelisted_param(self):
        ok, msg = power_plan.clone_scheme(
            HIGH, "危险克隆", {"__dangerous_registry_key__": "x"})
        self.assertFalse(ok)
        self.assertIn("白名单", msg)
        self.assertIn("__dangerous_registry_key__", msg)
        self.powercfg.assert_not_called()

    def test_clone_rejects_bad_guid(self):
        ok, msg = power_plan.clone_scheme("not-a-guid", "新计划", {})
        self.assertFalse(ok)
        self.assertIn("GUID", msg)
        self.powercfg.assert_not_called()

    def test_clone_rejects_empty_name(self):
        ok, msg = power_plan.clone_scheme(HIGH, "", {})
        self.assertFalse(ok)
        self.assertIn("名称", msg)

    def test_clone_rejects_illegal_name_chars(self):
        ok, msg = power_plan.clone_scheme(HIGH, "坏/名", {})
        self.assertFalse(ok)
        self.assertIn("非法", msg)

    def test_clone_reports_powercopy_failure(self):
        self.powercfg.side_effect = [(1, "", "拒绝访问")]
        ok, msg = power_plan.clone_scheme(HIGH, "计划A", {})
        self.assertFalse(ok)
        self.assertIn("克隆", msg)

    def test_clone_reports_changename_failure(self):
        self.powercfg.side_effect = [(0, NEW_GUID, ""), (1, "", "失败")]
        ok, msg = power_plan.clone_scheme(HIGH, "计划B", {})
        self.assertFalse(ok)
        self.assertIn("重命名", msg)
        self.assertIn(NEW_GUID, msg)


class TestPresets(PowerPlanServiceTestBase):
    """内置常用方案预设：5 项，每项含说明 + 副作用。"""

    def test_list_presets_has_five(self):
        presets = power_plan.list_presets()
        self.assertEqual(len(presets), 5)
        keys = {p["key"] for p in presets}
        self.assertEqual(keys, {
            "balanced", "high_performance", "power_saver",
            "ultimate_performance", "competitive_low_latency",
        })

    def test_each_preset_has_description_and_side_effects(self):
        for p in power_plan.list_presets():
            self.assertTrue(p.get("name"))
            self.assertTrue(p.get("description"), p["key"])
            self.assertTrue(p.get("side_effects"), p["key"])

    def test_preset_guids_or_params_present(self):
        for p in power_plan.list_presets():
            has_target = "guid" in p or ("base_guid" in p and "params" in p)
            self.assertTrue(has_target, p["key"])

    def test_get_preset(self):
        p = power_plan.get_preset("high_performance")
        self.assertIsNotNone(p)
        self.assertEqual(p["guid"], HIGH)

    def test_get_preset_missing(self):
        self.assertIsNone(power_plan.get_preset("no_such_preset"))

    def test_apply_preset_guid_based(self):
        # 本机存在「高性能」→ 直接切换
        self.active.side_effect = [(CURRENT, "平衡"), (HIGH, "高性能")]
        ok, msg = power_plan.apply_preset("high_performance")
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(HIGH, elevate=True)

    def test_apply_preset_missing_guid_on_machine(self):
        # 本机没有该 GUID，克隆也失败 → 如实说明，绝不假装成功
        self.schemes.return_value = [(CURRENT, "平衡")]
        self.powercfg.return_value = (1, "", "拒绝访问")
        ok, msg = power_plan.apply_preset("ultimate_performance")
        self.assertFalse(ok)
        self.assertIn("没有", msg)
        self.assertIn("拒绝访问", msg)

    def test_apply_preset_missing_guid_clones_then_switches(self):
        # ★ 第 64 轮：Win11 默认不显示「卓越性能」→ 必须先用模板克隆出来再切，
        #   否则用户只会看到「本机没有该计划」，功能等于不可用。
        self.schemes.return_value = [(CURRENT, "平衡")]
        self.active.side_effect = [(CURRENT, "平衡"), (NEW_GUID, "卓越性能")]
        self.powercfg.return_value = (
            0, "电源方案 GUID: " + NEW_GUID + "  (卓越性能)", ""
        )
        ok, msg = power_plan.apply_preset("ultimate_performance")
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(NEW_GUID, elevate=True)

    def test_apply_preset_param_based_clones_and_applies(self):
        # 竞技低延迟：克隆高性能 → 套用参数 → 切到新计划
        # 基类 schemes.return_value 已含 (NEW_GUID, "竞技低延迟")，供克隆后查找切换
        # get_active 第一次返回原活动计划，第二次读回应返回新 GUID 通过校验
        self.active.side_effect = [
            (CURRENT, "平衡"),                 # apply_power_plan 读取当前活动
            (NEW_GUID, "竞技低延迟"),          # 写回后读回校验
        ]
        self.powercfg.side_effect = [
            (0, NEW_GUID, ""),     # /powercopy
            (0, "", ""),            # /changename
            (0, "", ""),            # processor_state_min_ac
            (0, "", ""),            # processor_state_max_ac
            (0, "", ""),            # usb_selective_suspend
            (0, "", ""),            # monitor_timeout_ac
            (0, "", ""),            # standby_timeout_ac
        ]
        ok, msg = power_plan.apply_preset("competitive_low_latency")
        self.assertTrue(ok, msg)
        # 最终应当切到克隆出的新 GUID
        self.set_active.assert_called_once_with(NEW_GUID, elevate=True)

    def test_apply_preset_unknown(self):
        ok, msg = power_plan.apply_preset("ghost")
        self.assertFalse(ok)
        self.assertIn("没有", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
