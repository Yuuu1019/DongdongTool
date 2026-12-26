"""电源计划修复（第 64 轮）回归测试。

两个真实缺陷：
1. Windows 11 默认不显示「高性能」「卓越性能」，`powercfg /list` 里没有。
   老实现只按固定 GUID 找，找不到就报「本机没有该计划，需要先在系统里添加」，
   用户到这一步就卡死 —— 这是「电源计划用不了」的主因。
   修法：用 `powercfg -duplicatescheme <模板GUID>` 现场造出来再切。
2. 有些机器 powercfg /setactive 被组策略/厂商软件拦住，只吐一句
   「存在多个组策略覆盖设置」。修法：试原生 PowerSetActiveScheme，
   并把错误翻译成人话。

全程 mock，不执行真实 powercfg，不改开发机电源计划。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import power_native, power_plan, win_settings  # noqa: E402

CURRENT = "381b4222-f694-41f0-9685-ff5bb260df2e"
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
NEW = "ff259b07-a116-4515-afec-b83c7600676e"


class TestCloneBuiltinScheme(unittest.TestCase):
    def test_parses_new_guid_from_output(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, f"电源方案 GUID: {NEW}  (高性能)", "")):
            ok, guid, msg = power_plan._clone_builtin_scheme(HIGH, "高性能")
        self.assertTrue(ok, msg)
        self.assertEqual(guid, NEW)

    def test_case_insensitive_output(self):
        upper = NEW.upper()
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, f"Power Scheme GUID: {upper}  (High performance)", "")):
            ok, guid, _ = power_plan._clone_builtin_scheme(HIGH, "高性能")
        self.assertTrue(ok)
        self.assertEqual(guid, NEW)          # 统一小写

    def test_powercfg_failure_reports_reason(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(1, "", "拒绝访问")):
            ok, guid, msg = power_plan._clone_builtin_scheme(HIGH, "高性能")
        self.assertFalse(ok)
        self.assertEqual(guid, "")
        self.assertIn("拒绝访问", msg)

    def test_unparsable_output(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "命令已完成", "")):
            ok, _guid, msg = power_plan._clone_builtin_scheme(HIGH, "高性能")
        self.assertFalse(ok)
        self.assertIn("GUID", msg)


class TestErrorHint(unittest.TestCase):
    def test_group_policy(self):
        hint = win_settings._powercfg_error_hint(
            "对于此电源方案或电源设置，存在多个组策略覆盖设置。", 1
        )
        self.assertIn("组策略", hint)
        self.assertIn("厂商", hint)

    def test_access_denied(self):
        hint = win_settings._powercfg_error_hint("拒绝访问", 5)
        self.assertIn("管理员", hint)

    def test_missing_scheme(self):
        hint = win_settings._powercfg_error_hint("指定的电源方案不存在", 1)
        self.assertIn("没有这个电源计划", hint)

    def test_empty_reason_still_explains(self):
        hint = win_settings._powercfg_error_hint("", 1)
        self.assertIn("权限", hint)

    def test_unknown_returns_empty(self):
        self.assertEqual(win_settings._powercfg_error_hint("奇怪的问题", 99), "")


class TestSetActiveFallback(unittest.TestCase):
    """powercfg 被拒 → 试原生接口；原生也失败 → 报原文 + 人话提示。"""

    def test_native_fallback_success(self):
        # 放开测试闸，验证「powercfg 被拒 → 原生接口救场」
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(1, "", "拒绝访问")), \
                patch.object(win_settings, "_native_fallback_allowed",
                             return_value=True), \
                patch.object(power_native, "set_active_scheme",
                             return_value=(True, "已切换电源计划（原生接口）")):
            ok, msg = win_settings.set_active_power_scheme(HIGH)
        self.assertTrue(ok, msg)
        self.assertIn("原生", msg)

    def test_both_fail_reports_hint(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(1, "", "存在多个组策略覆盖设置")), \
                patch.object(win_settings, "_native_fallback_allowed",
                             return_value=True), \
                patch.object(power_native, "set_active_scheme",
                             return_value=(False, "被组策略禁止修改电源计划")):
            ok, msg = win_settings.set_active_power_scheme(HIGH)
        self.assertFalse(ok)
        self.assertIn("1", msg)               # 保留原始返回码
        self.assertIn("组策略", msg)           # 附带人话

    def test_invalid_guid_short_circuits(self):
        runner = MagicMock()
        with patch.object(win_settings, "_run_powercfg_raw", runner):
            ok, msg = win_settings.set_active_power_scheme("nope")
        self.assertFalse(ok)
        self.assertIn("无效", msg)
        runner.assert_not_called()


class TestNativeDescribe(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(power_native._describe_error(0), "")
        self.assertIn("权限", power_native._describe_error(5))
        self.assertIn("组策略", power_native._describe_error(1260))
        self.assertIn("参数", power_native._describe_error(87))

    def test_set_active_without_api(self):
        with patch.object(power_native, "_api", return_value=None), \
                patch.object(power_native, "_API_LOAD_ERROR", "没装"):
            ok, msg = power_native.set_active_scheme(HIGH)
        self.assertFalse(ok)
        self.assertIn("没装", msg)

    def test_set_active_success_via_api(self):
        fake = MagicMock()
        fake.set_active.return_value = (True, 0, "")
        with patch.object(power_native, "_api", return_value=fake):
            ok, msg = power_native.set_active_scheme(HIGH)
        self.assertTrue(ok, msg)
        fake.set_active.assert_called_once_with(HIGH)


if __name__ == "__main__":
    unittest.main()


class TestNoDuplicateSchemes(unittest.TestCase):
    """第 65 轮：反復点同一个预设不许堆出同名计划。

    `-duplicatescheme` / `/powercopy` 造出来的 GUID 和模板不同，下次按 GUID
    查不到，老逻辑会再建一个 —— 这是真实可复现的坑。
    """

    def test_existing_same_name_reused_not_cloned(self):
        """本机已有同名计划 → 直接切，绝不克隆。"""
        with patch.object(power_plan, "list_power_schemes",
                          return_value=[(CURRENT, "平衡"), (NEW, "卓越性能")]), \
                patch.object(power_plan, "_clone_builtin_scheme") as clone, \
                patch.object(power_plan, "apply_power_plan",
                             return_value=(True, "ok")) as apply:
            ok, _msg = power_plan.apply_preset("ultimate_performance")
        self.assertTrue(ok)
        clone.assert_not_called()
        apply.assert_called_once_with(NEW, record=False)

    def test_clone_then_second_call_reuses(self):
        """第一次没有 → 克隆；第二次已有同名 → 只切。"""
        state = {"schemes": [(CURRENT, "平衡")]}

        def fake_list():
            return list(state["schemes"])

        def fake_clone(template, name):
            state["schemes"].append((NEW, name))
            return True, NEW, ""

        with patch.object(power_plan, "list_power_schemes", side_effect=fake_list), \
                patch.object(win_settings, "list_power_schemes",
                             side_effect=fake_list), \
                patch.object(power_plan, "_clone_builtin_scheme",
                             side_effect=fake_clone) as clone, \
                patch.object(power_plan, "apply_power_plan",
                             return_value=(True, "ok")):
            power_plan.apply_preset("ultimate_performance")
            power_plan.apply_preset("ultimate_performance")
        self.assertEqual(clone.call_count, 1, "第二次不该再克隆")

    def test_param_preset_reuses_existing(self):
        """竞技低延迟已有同名 → 直接切，不再 /powercopy。"""
        with patch.object(power_plan, "list_power_schemes",
                          return_value=[(CURRENT, "平衡"), (NEW, "竞技低延迟")]), \
                patch.object(power_plan, "clone_scheme") as clone, \
                patch.object(power_plan, "apply_power_plan",
                             return_value=(True, "ok")) as apply:
            ok, _ = power_plan.apply_preset("competitive_low_latency")
        self.assertTrue(ok)
        clone.assert_not_called()
        apply.assert_called_once_with(NEW, record=False)


class TestCloneFallbacks(unittest.TestCase):
    def test_guid_from_list_diff_when_output_unparsable(self):
        """输出解析不出来时用列表差集兜底，避免留下拿不到 GUID 的孤儿计划。"""
        calls = {"n": 0}

        def fake_list():
            calls["n"] += 1
            return [(CURRENT, "平衡")] if calls["n"] == 1 else [
                (CURRENT, "平衡"), (NEW, "卓越性能")]

        with patch.object(win_settings, "_run_powercfg_raw",
                          return_value=(0, "命令已完成", "")), \
                patch.object(power_plan, "list_power_schemes", side_effect=fake_list):
            ok, guid, msg = power_plan._clone_builtin_scheme(HIGH, "高性能")
        self.assertTrue(ok, msg)
        self.assertEqual(guid, NEW)

    def test_rename_failure_rolls_back(self):
        """改名失败 → 删掉刚克隆的半成品。"""
        runner = MagicMock(side_effect=[
            (0, f"电源方案 GUID: {NEW}", ""),   # /powercopy 成功
            (1, "", "拒绝访问"),                 # /changename 失败
            (0, "", ""),                         # -delete 回滚
        ])
        with patch.object(win_settings, "_run_powercfg_raw", runner), \
                patch.object(power_plan, "_scheme_guids", return_value=set()):
            ok, msg = power_plan.clone_scheme(HIGH, "竞技低延迟", {})
        self.assertFalse(ok)
        self.assertIn("已删除", msg)
        self.assertEqual(runner.call_args_list[-1][0][0][0], "-delete")

    def test_param_failure_rolls_back(self):
        runner = MagicMock(side_effect=[
            (0, f"电源方案 GUID: {NEW}", ""),   # /powercopy
            (0, "", ""),                         # /changename
            (1, "", "参数不支持"),               # 第一个参数失败
            (0, "", ""),                         # -delete 回滚
        ])
        with patch.object(win_settings, "_run_powercfg_raw", runner), \
                patch.object(power_plan, "_scheme_guids", return_value=set()):
            ok, msg = power_plan.clone_scheme(
                HIGH, "竞技低延迟", {"processor_state_min_ac": 100})
        self.assertFalse(ok)
        self.assertIn("已删除", msg)

    def test_rollback_swallows_errors(self):
        with patch.object(win_settings, "_run_powercfg_raw",
                          side_effect=RuntimeError("boom")):
            self.assertFalse(power_plan._rollback_scheme(NEW))
