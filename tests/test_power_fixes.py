"""第 76 轮电源计划修复的回归测试。

三件事：
1. 「竞技低延迟」用不了 —— 真因是 powercfg **没有 /powercopy**，而且参数白名单里
   好几个设置 GUID 是错的（AC/DC 还混用了不同 GUID）；
2. 重启后改的电源计划失效 —— 手动切换写了「待恢复快照」，下次启动点恢复就退回原样；
3. 参数切换不该进恢复队列。
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import power_plan  # noqa: E402

CURRENT = "381b4222-f694-41f0-9685-ff5bb260df2e"
NEW = "aaaaaaaa-0000-0000-0000-000000000001"
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"

#: 真机 `powercfg -query <方案>` 输出里核对过的设置 GUID（Windows 11 26100）。
#: 这些值不要凭记忆改 —— 改错就是「子组或设置不存在」，功能直接不可用。
REAL_SETTING_GUIDS = {
    "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",   # 在此时间后关闭显示
    "29f6c1db-86da-48c5-9fdb-f2b67b1f44da",   # 在此时间后睡眠
    "6738e2c4-e8a5-4a42-b16a-e040e769756e",   # 在此时间后关闭硬盘
    "48e6b7a6-50f5-4782-a5d4-53bb8f07e226",   # USB 选择性暂停
    "893dee8e-2bef-41e0-89c6-b55d0929964c",   # 最小处理器状态
    "bc5038f7-23e0-4960-96da-33abaf5935ec",   # 最大处理器状态
}


class TestParamGuids(unittest.TestCase):
    """白名单里的设置 GUID 必须都是真机存在的那些。"""

    def _guid_of(self, key):
        args = power_plan._POWER_PARAM_DEFS[key][1]("G", 60)[0]
        return args[3].lower()

    def test_all_settings_exist_on_real_windows(self):
        for key in power_plan._POWER_PARAM_DEFS:
            guid = self._guid_of(key)
            self.assertIn(guid, REAL_SETTING_GUIDS,
                          f"{key} 用了系统里不存在的设置 GUID {guid}，"
                          "powercfg 会返回「子组或设置不存在」")

    def test_ac_and_dc_share_same_setting_guid(self):
        """AC / DC 靠 setac/setdc 区分，设置 GUID 必须同一个。"""
        pairs = [
            ("monitor_timeout_ac", "monitor_timeout_dc"),
            ("standby_timeout_ac", "standby_timeout_dc"),
            ("disk_timeout_ac", "disk_timeout_dc"),
            ("processor_state_min_ac", "processor_state_min_dc"),
            ("processor_state_max_ac", "processor_state_max_dc"),
        ]
        for ac, dc in pairs:
            self.assertEqual(self._guid_of(ac), self._guid_of(dc),
                             f"{ac}/{dc} 必须用同一个设置 GUID")

    def test_ac_uses_setac_dc_uses_setdc(self):
        for key in power_plan._POWER_PARAM_DEFS:
            verb = power_plan._POWER_PARAM_DEFS[key][1]("G", 60)[0][0]
            if key.endswith("_ac"):
                self.assertEqual(verb, "/setacvalueindex", key)
            elif key.endswith("_dc"):
                self.assertEqual(verb, "/setdcvalueindex", key)


class TestCloneUsesDuplicateScheme(unittest.TestCase):
    def setUp(self):
        self.powercfg = MagicMock(return_value=(0, "", ""))
        self.addCleanup(patch.stopall)
        patch.object(power_plan.win_settings, "_run_powercfg_raw",
                     self.powercfg).start()
        patch.object(power_plan, "_scheme_guids",
                     return_value={CURRENT}).start()

    def test_first_call_is_duplicatescheme(self):
        self.powercfg.side_effect = [(0, f"电源方案 GUID: {NEW}", ""), (0, "", "")]
        ok, msg = power_plan.clone_scheme(HIGH, "竞技低延迟", {})
        self.assertTrue(ok, msg)
        first = self.powercfg.call_args_list[0].args[0]
        self.assertEqual(first[0], "-duplicatescheme")
        self.assertNotIn("/powercopy",
                         " ".join(str(a) for c in self.powercfg.call_args_list
                                  for a in c.args[0]))

    def test_params_applied_after_rename(self):
        self.powercfg.side_effect = [
            (0, f"电源方案 GUID: {NEW}", ""),
            (0, "", ""),
            (0, "", ""),
            (0, "", ""),
        ]
        ok, msg = power_plan.clone_scheme(
            HIGH, "竞技低延迟",
            {"processor_state_min_ac": 100, "processor_state_max_ac": 100})
        self.assertTrue(ok, msg)
        joined = " ".join(str(a) for c in self.powercfg.call_args_list for a in c.args[0])
        self.assertIn("893dee8e-2bef-41e0-89c6-b55d0929964c", joined)
        self.assertIn("bc5038f7-23e0-4960-96da-33abaf5935ec", joined)


class TestManualSwitchDoesNotEnterRecoveryQueue(unittest.TestCase):
    """核心修复：手动切换 ≠ 待恢复的临时改动。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(patch.stopall)
        patch.object(power_plan, "_last_path",
                     return_value=str(self.tmp / "power_last.json")).start()
        patch.object(power_plan, "is_power_plan_locked",
                     return_value=False).start()
        # 模拟真实系统：set 之后再 get 必须读到新值，否则读回校验永远不过
        self._state = {"guid": NEW}

        def _get():
            return (self._state["guid"], "高性能")

        def _set(guid, **_kw):
            self._state["guid"] = str(guid).strip().lower()
            return True, "已切换"

        patch.object(power_plan.win_settings, "get_active_power_scheme",
                     side_effect=_get).start()
        self.set_active = patch.object(power_plan.win_settings,
                                       "set_active_power_scheme",
                                       side_effect=_set).start()
        self.capture = patch.object(power_plan.SnapshotStore, "capture",
                                    return_value=True).start()

    def test_record_false_skips_snapshot(self):
        ok, msg = power_plan.apply_power_plan(CURRENT, record=False)
        self.assertTrue(ok, msg)
        self.capture.assert_not_called()
        self.assertEqual(power_plan.load_last()["guid"], NEW,
                         "手动切换要留「上一个」给恢复按钮用")

    def test_record_true_still_snapshots(self):
        ok, _msg = power_plan.apply_power_plan(CURRENT, record=True)
        self.assertTrue(ok)
        self.capture.assert_called_once()

    def test_preset_uses_record_false(self):
        with patch.object(power_plan, "_scheme_guids",
                          return_value={CURRENT, HIGH}), \
                patch.object(power_plan, "apply_power_plan",
                             return_value=(True, "ok")) as apply:
            power_plan.apply_preset("high_performance")
        apply.assert_called_once_with(HIGH, record=False)


class TestRestoreFromLast(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(patch.stopall)
        patch.object(power_plan, "_last_path",
                     return_value=str(self.tmp / "power_last.json")).start()

    def test_no_pending_uses_last(self):
        power_plan.save_last({"guid": CURRENT, "name": "平衡"})
        with patch.object(power_plan.SnapshotStore, "profile_has_pending",
                          return_value=False), \
                patch.object(power_plan.win_settings, "set_active_power_scheme",
                             return_value=(True, "ok")), \
                patch.object(power_plan.win_settings, "get_active_power_scheme",
                             return_value=(CURRENT, "平衡")):
            ok, msg = power_plan.restore_power_plan()
        self.assertTrue(ok, msg)
        self.assertIn("平衡", msg)

    def test_pending_takes_priority(self):
        power_plan.save_last({"guid": CURRENT, "name": "平衡"})
        with patch.object(power_plan.SnapshotStore, "profile_has_pending",
                          return_value=True), \
                patch.object(power_plan.SnapshotStore, "peek_before",
                             return_value={"guid": CURRENT}), \
                patch.object(power_plan.SnapshotStore, "restore_for_profile",
                             return_value=[("power", True, "已恢复")]), \
                patch.object(power_plan.win_settings, "get_active_power_scheme",
                             return_value=(CURRENT, "平衡")):
            ok, msg = power_plan.restore_power_plan()
        self.assertTrue(ok)
        self.assertIn("已恢复", msg)

    def test_nothing_to_restore(self):
        with patch.object(power_plan.SnapshotStore, "profile_has_pending",
                          return_value=False):
            ok, msg = power_plan.restore_power_plan()
        self.assertFalse(ok)
        self.assertIn("没有", msg)


class TestPresetFailureMessage(unittest.TestCase):
    """计划建好但切不过去时，必须说清「已经建好了」。"""

    def test_activation_failure_mentions_created(self):
        with patch.object(power_plan, "apply_power_plan",
                          return_value=(False, "被组策略阻止")):
            ok, msg = power_plan._activate_created("竞技低延迟", NEW)
        self.assertFalse(ok)
        self.assertIn("已经创建", msg)
        self.assertIn("控制面板", msg)
        self.assertIn("被组策略阻止", msg)

    def test_activation_success_passthrough(self):
        with patch.object(power_plan, "apply_power_plan",
                          return_value=(True, "已切换为 竞技低延迟")):
            ok, msg = power_plan._activate_created("竞技低延迟", NEW)
        self.assertTrue(ok)
        self.assertEqual(msg, "已切换为 竞技低延迟")
