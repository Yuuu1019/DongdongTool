"""
自动化配置导出 / 导入的测试

覆盖：
- 导出→导入 往返一致（含中文与特殊字符路径）
- 非法 JSON / 错误版本 / 缺字段 被拒绝
- 重名策略（跳过 / 重命名 / 覆盖）行为明确，绝不静默覆盖
- 导入失败不破坏已有配置（事务性）
- 导入不会执行任何内容（字段注入无效）
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import automation_export as ae  # noqa: E402
from core.profile import Profile  # noqa: E402


def make_profile(pid="P1", name="游戏A", **kwargs):
    data = {
        "id": pid,
        "name": name,
        "launcher_process": "steam.exe",
        "game_process": "game.exe",
        "extra_processes": "overlay.exe; helper.exe",
        "launcher_path": r"C:\Program Files (x86)\Steam\steam.exe",
        "game_path": r"D:\游戏\某游戏 (中文) [v1.0]\game.exe",
        "trigger_mode": "start",
        "actions": [
            {"type": "run", "param": r"D:\游戏\某游戏 (中文) [v1.0]\game.exe"},
            {"type": "sleep", "param": "1500"},
        ],
        "exit_actions": [{"type": "kill", "param": "overlay.exe"}],
        "exit_after_complete": False,
        "auto_restore": True,
    }
    data.update(kwargs)
    return Profile(data)


class TestExport(unittest.TestCase):
    def test_roundtrip_preserves_rule(self):
        source = make_profile()
        payload = ae.build_export([source])
        parsed = ae.parse_payload(payload=payload)

        self.assertTrue(parsed["ok"], parsed["errors"])
        self.assertEqual(len(parsed["rules"]), 1)
        rule = parsed["rules"][0]
        self.assertEqual(rule["name"], "游戏A")
        self.assertEqual(rule["game_process"], "game.exe")
        # ★ 中文 + 空格 + 括号 + 方括号的路径必须原样保留
        self.assertEqual(rule["game_path"], r"D:\游戏\某游戏 (中文) [v1.0]\game.exe")
        self.assertEqual(rule["actions"][0]["type"], "run")
        self.assertEqual(rule["exit_actions"][0]["param"], "overlay.exe")

    def test_export_has_version_and_metadata(self):
        payload = ae.build_export([make_profile()], app_config_version=7)
        self.assertEqual(payload["kind"], ae.EXPORT_KIND)
        self.assertEqual(payload["format_version"], ae.EXPORT_VERSION)
        self.assertEqual(payload["scope"], "all")
        self.assertEqual(payload["generator"]["config_version"], 7)
        self.assertTrue(payload["exported_at"])
        self.assertTrue(payload["notes"])

    def test_export_selected_scope(self):
        profiles = [make_profile("P1", "A"), make_profile("P2", "B")]
        payload = ae.build_export(profiles, selected_ids=["P2"])
        self.assertEqual(payload["scope"], "selected")
        self.assertEqual([r["name"] for r in payload["rules"]], ["B"])

    def test_sensitive_fields_are_stripped(self):
        removals = []
        cleaned = ae.sanitize(
            {"name": "x", "password": "p", "nested": {"api_key": "k", "keep": 1},
             "list": [{"token": "t", "ok": True}]},
            removals,
        )
        self.assertNotIn("password", cleaned)
        self.assertNotIn("api_key", cleaned["nested"])
        self.assertNotIn("token", cleaned["list"][0])
        self.assertEqual(cleaned["nested"]["keep"], 1)
        self.assertEqual(sorted(removals), ["api_key", "password", "token"])

    def test_external_refs_flag_missing_files(self):
        payload = ae.build_export([make_profile()])
        refs = payload["external_refs"]
        self.assertTrue(refs)
        self.assertTrue(all("exists" in r for r in refs))
        # 这些路径在本机并不存在，应该被标成 exists=False（导入后要提示用户）
        self.assertTrue(any(r["exists"] is False for r in refs))


class TestParseValidation(unittest.TestCase):
    def test_invalid_json(self):
        result = ae.parse_payload(text="{not json")
        self.assertFalse(result["ok"])
        self.assertIn("JSON", result["errors"][0])

    def test_wrong_kind(self):
        result = ae.parse_payload(payload={"kind": "other", "format_version": 1})
        self.assertFalse(result["ok"])

    def test_newer_version_rejected(self):
        payload = ae.build_export([make_profile()])
        payload["format_version"] = ae.EXPORT_VERSION + 1
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])
        self.assertIn("更新版本", result["errors"][0])

    def test_missing_version_rejected(self):
        payload = ae.build_export([make_profile()])
        payload.pop("format_version")
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])
        self.assertIn("版本号", result["errors"][0])

    def test_missing_rules_rejected(self):
        payload = ae.build_export([make_profile()])
        payload.pop("rules")
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])

    def test_empty_rules_rejected(self):
        payload = ae.build_export([make_profile()])
        payload["rules"] = []
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])

    def test_unknown_action_type_rejected(self):
        payload = ae.build_export([make_profile()])
        payload["rules"][0]["actions"] = [{"type": "os.system", "param": "calc"}]
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])
        self.assertIn("不受支持", " ".join(result["errors"]))

    def test_bad_field_types_rejected(self):
        payload = ae.build_export([make_profile()])
        payload["rules"][0]["actions"] = [{"type": "run", "param": 123}]
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])
        self.assertIn("参数必须是文本", " ".join(result["errors"]))

    def test_missing_name_rejected(self):
        payload = ae.build_export([make_profile()])
        payload["rules"][0]["name"] = "   "
        result = ae.parse_payload(payload=payload)
        self.assertFalse(result["ok"])

    def test_unknown_fields_warned_not_fatal(self):
        payload = ae.build_export([make_profile()])
        payload["rules"][0]["evil_field"] = "x"
        result = ae.parse_payload(payload=payload)
        self.assertTrue(result["ok"])
        self.assertTrue(any("不认识" in w for w in result["warnings"]))

    def test_oversized_payload_rejected(self):
        result = ae.parse_payload(text="x" * (8 * 1024 * 1024 + 10))
        self.assertFalse(result["ok"])

    def test_load_file_missing(self):
        result = ae.load_file(os.path.join(tempfile.gettempdir(), "no_such_dyu.json"))
        self.assertFalse(result["ok"])

    def test_load_file_roundtrip(self):
        payload = ae.build_export([make_profile()])
        path = os.path.join(tempfile.mkdtemp(), "x.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(ae.to_json_text(payload))
        result = ae.load_file(path)
        self.assertTrue(result["ok"], result["errors"])


class TestIdentityInjection(unittest.TestCase):
    def test_rule_text_is_data_only(self):
        """导入只做数据校验，不会执行任何东西：危险字符串原样保留但不生效"""
        payload = ae.build_export([make_profile()])
        payload["rules"][0]["actions"] = [
            {"type": "run", "param": "calc.exe & del /q /s C:\\"}
        ]
        result = ae.parse_payload(payload=payload)
        self.assertTrue(result["ok"])
        rule = result["rules"][0]
        # 仍然只是一条数据
        self.assertEqual(rule["actions"][0]["type"], "run")
        self.assertIn("calc.exe", rule["actions"][0]["param"])

        from core import actions
        from core.actions import ActionContext
        ok, msg = actions.do_run(ActionContext(), rule["actions"][0]["param"])
        # 不是可执行文件 → 直接失败，绝不会被 shell 解释成两条命令
        self.assertFalse(ok)


class _FakeConfig:
    """最小 Config 替身：可注入保存失败，用来验证事务性"""

    def __init__(self, data, fail_save=False):
        self._data = data
        self._fail = fail_save
        self.saved = 0

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value

    def save(self):
        self.saved += 1
        if self._fail:
            raise OSError("磁盘已满")

    def config_path(self):
        return ""


class TestPlanAndApply(unittest.TestCase):
    def _rules(self, *names):
        return [{"name": n, "trigger_mode": "start", "actions": [],
                 "exit_actions": []} for n in names]

    def test_new_rule_gets_new_id(self):
        plan = ae.plan_import(self._rules("新规则"), [], next_profile_id=5)
        self.assertEqual(plan["items"][0]["status"], "new")
        self.assertEqual(plan["items"][0]["target_id"], "P5")

    def test_duplicate_policies(self):
        existing = [{"id": "P1", "name": "游戏A"}]

        plan_skip = ae.plan_import(self._rules("游戏A"), existing, policy=ae.POLICY_SKIP)
        self.assertEqual(plan_skip["items"][0]["status"], "skip")
        self.assertEqual(plan_skip["counts"]["skip"], 1)

        plan_rename = ae.plan_import(self._rules("游戏A"), existing, policy=ae.POLICY_RENAME)
        self.assertEqual(plan_rename["items"][0]["status"], "rename")
        self.assertEqual(plan_rename["items"][0]["name"], "游戏A (导入)")

        plan_over = ae.plan_import(self._rules("游戏A"), existing, policy=ae.POLICY_OVERWRITE)
        self.assertEqual(plan_over["items"][0]["status"], "overwrite")
        self.assertEqual(plan_over["items"][0]["target_id"], "P1")

    def test_rename_avoids_repeated_names(self):
        existing = [{"id": "P1", "name": "游戏A"}, {"id": "P2", "name": "游戏A (导入)"}]
        plan = ae.plan_import(self._rules("游戏A", "游戏A"), existing, policy=ae.POLICY_RENAME)
        names = [item["name"] for item in plan["items"]]
        self.assertEqual(len(set(names)), 2)
        self.assertNotIn("游戏A (导入)", names[:1])

    def test_apply_overwrite_keeps_id(self):
        existing = [{"id": "P1", "name": "游戏A", "game_process": "old.exe"}]
        rule = {"name": "游戏A", "game_process": "new.exe", "trigger_mode": "start",
                "actions": [], "exit_actions": []}
        plan = ae.plan_import([rule], existing, policy=ae.POLICY_OVERWRITE, next_profile_id=9)
        profiles, next_id, applied = ae.apply_plan(existing, plan)
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0]["id"], "P1")
        self.assertEqual(profiles[0]["game_process"], "new.exe")
        self.assertEqual(applied["replaced"], 1)
        self.assertEqual(next_id, 9)

    def test_apply_skip_changes_nothing(self):
        existing = [{"id": "P1", "name": "游戏A", "game_process": "old.exe"}]
        plan = ae.plan_import([{"name": "游戏A"}], existing, policy=ae.POLICY_SKIP)
        profiles, _, applied = ae.apply_plan(existing, plan)
        self.assertEqual(profiles, existing)
        self.assertEqual(applied["skipped"], 1)

    def test_apply_does_not_mutate_input(self):
        existing = [{"id": "P1", "name": "游戏A"}]
        before = json.dumps(existing, ensure_ascii=False)
        plan = ae.plan_import([{"name": "游戏B"}], existing, next_profile_id=2)
        ae.apply_plan(existing, plan)
        self.assertEqual(json.dumps(existing, ensure_ascii=False), before)


class TestTransactionalImport(unittest.TestCase):
    def test_import_adds_rule_and_bumps_next_id(self):
        config = _FakeConfig({"profiles": [{"id": "P1", "name": "A"}],
                              "next_profile_id": 2, "current_profile_id": "P1"})
        plan = ae.plan_import([{"name": "B", "trigger_mode": "start", "actions": []}],
                              config.get("profiles"), next_profile_id=2)
        result = ae.import_into_config(config, plan)
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(len(config.get("profiles")), 2)
        self.assertEqual(config.get("next_profile_id"), 3)
        self.assertEqual(config.saved, 1)

    def test_failed_save_rolls_back_memory(self):
        original = {"profiles": [{"id": "P1", "name": "A"}],
                    "next_profile_id": 2, "current_profile_id": "P1"}
        config = _FakeConfig(json.loads(json.dumps(original)), fail_save=True)
        plan = ae.plan_import([{"name": "B", "trigger_mode": "start", "actions": []}],
                              config.get("profiles"), next_profile_id=2)
        result = ae.import_into_config(config, plan)

        self.assertFalse(result["ok"])
        self.assertIn("未改动", result["message"])
        # ★ 内存状态必须回到导入前，不能留下半写入的配置
        self.assertEqual(config.get("profiles"), original["profiles"])
        self.assertEqual(config.get("next_profile_id"), 2)

    def test_backup_helper_copies_file(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{}")
        backup = ae.backup_config_file(path)
        self.assertTrue(backup and os.path.exists(backup))
        self.assertIn(".bak-", backup)


if __name__ == "__main__":
    unittest.main()
