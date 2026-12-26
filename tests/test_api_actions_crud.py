"""core/api.py 动作 CRUD 测试：新增 / 修改 / 删除 / 排序。

锁住：
1. 校验复用 core.action_rules（不在 api 里另写一套）；
2. 越界、非法类型、参数不合法 → 抛错，内存与磁盘都不变；
3. move 越界是**拒绝**（不是夹紧），补对应用例；
4. Config.save() 失败必须回滚。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import action_rules               # noqa: E402
from core import api                        # noqa: E402
from core.config import Config              # noqa: E402


class ActionCrudTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dd_act_"))
        self.path = self.dir / "config.json"
        self.path.write_text(json.dumps({
            "profiles": [{
                "id": "P1", "name": "甲",
                "actions": [{"type": "sleep", "param": "5"}],
                "exit_actions": [],
            }],
            "current_profile_id": "P1", "next_profile_id": 2,
        }, ensure_ascii=False), encoding="utf-8")
        Config.init(str(self.path))

    def _disk_actions(self, phase="enter"):
        key = "actions" if phase == "enter" else "exit_actions"
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return data["profiles"][0][key]

    def _mem_actions(self, phase="enter"):
        return api.get_profile("P1")[
            "actions_enter" if phase == "enter" else "actions_exit"]

    # ── 新增 ──
    def test_add_appends_and_persists(self):
        res = api.add_action("P1", "enter", "cleanmem")
        self.assertEqual(res["index"], 1)
        self.assertEqual(self._disk_actions()[-1]["type"], "cleanmem")
        self.assertEqual(len(self._mem_actions()), 2)

    def test_add_uses_schema_default_when_param_none(self):
        api.add_action("P1", "enter", "monitor")          # 默认 enable
        self.assertEqual(self._disk_actions()[-1]["param"], "enable")

    def test_add_rejects_unknown_type(self):
        with self.assertRaises(ValueError):
            api.add_action("P1", "enter", "not_a_type")
        self.assertEqual(len(self._disk_actions()), 1)

    def test_add_rejects_bad_param(self):
        with self.assertRaises(ValueError):
            api.add_action("P1", "enter", "sleep", "abc")
        self.assertEqual(len(self._disk_actions()), 1)

    def test_add_rejects_bad_phase(self):
        with self.assertRaises(ValueError):
            api.add_action("P1", "middle", "cleanmem")

    def test_add_rolls_back_when_save_fails(self):
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.add_action("P1", "enter", "cleanmem")
        self.assertEqual(len(self._mem_actions()), 1)
        self.assertEqual(len(self._disk_actions()), 1)

    # ── 修改 ──
    def test_update_replaces_in_place(self):
        api.update_action("P1", "enter", 0, "sleep", "9")
        self.assertEqual(self._disk_actions()[0], {"type": "sleep", "param": "9"})

    def test_update_rejects_bad_index(self):
        for bad in (-1, 5, 1):
            with self.assertRaises(IndexError):
                api.update_action("P1", "enter", bad, "cleanmem", None)
        self.assertEqual(len(self._disk_actions()), 1)

    def test_update_rolls_back_when_save_fails(self):
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.update_action("P1", "enter", 0, "sleep", "99")
        self.assertEqual(self._disk_actions()[0]["param"], "5")

    # ── 删除 ──
    def test_delete_removes_and_persists(self):
        api.add_action("P1", "enter", "cleanmem")
        res = api.delete_action("P1", "enter", 0)
        self.assertEqual(res["removed"]["type"], "sleep")
        self.assertEqual([a["type"] for a in self._disk_actions()], ["cleanmem"])

    def test_delete_rejects_bad_index(self):
        with self.assertRaises(IndexError):
            api.delete_action("P1", "enter", 3)
        self.assertEqual(len(self._disk_actions()), 1)

    def test_delete_rolls_back_when_save_fails(self):
        api.add_action("P1", "enter", "cleanmem")
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.delete_action("P1", "enter", 0)
        self.assertEqual(len(self._disk_actions()), 2)

    # ── 排序 ──
    def test_move_reorders(self):
        api.add_action("P1", "enter", "cleanmem")
        api.move_action("P1", "enter", 1, 0)
        self.assertEqual([a["type"] for a in self._disk_actions()],
                         ["cleanmem", "sleep"])

    def test_move_out_of_range_is_rejected(self):
        """边界选择：拒绝，不夹紧。"""
        api.add_action("P1", "enter", "cleanmem")
        for a, b in ((0, 5), (-1, 0), (0, -1), (2, 0)):
            with self.assertRaises(IndexError):
                api.move_action("P1", "enter", a, b)
        self.assertEqual([x["type"] for x in self._disk_actions()],
                         ["sleep", "cleanmem"])

    def test_move_same_index_is_noop(self):
        res = api.move_action("P1", "enter", 0, 0)
        self.assertEqual(res["from"], 0)
        self.assertEqual(len(self._disk_actions()), 1)

    def test_move_rolls_back_when_save_fails(self):
        api.add_action("P1", "enter", "cleanmem")
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.move_action("P1", "enter", 0, 1)
        self.assertEqual([a["type"] for a in self._disk_actions()],
                         ["sleep", "cleanmem"])

    # ── exit phase 独立 ──
    def test_exit_phase_is_separate_list(self):
        api.add_action("P1", "exit", "kill", "game.exe")
        self.assertEqual(len(self._disk_actions("exit")), 1)
        self.assertEqual(len(self._disk_actions("enter")), 1)

    # ── schema ──
    def test_schema_is_localized(self):
        zh = api.get_action_schema("sleep", "zh")
        en = api.get_action_schema("sleep", "en")
        self.assertEqual(zh["fields"][0]["label"], "等待秒数")
        self.assertEqual(en["fields"][0]["label"], "Wait seconds")
        self.assertEqual(en["fields"][0]["kind"], "number")

    def test_schema_unknown_type_raises(self):
        with self.assertRaises(ValueError):
            api.get_action_schema("nope")

    def test_api_reuses_core_rules(self):
        """api 的拒绝文案必须来自 action_rules，不是另写一套。"""
        with mock.patch.object(action_rules, "validate_action",
                               return_value=(False, "统一校验文案")) as m:
            with self.assertRaises(ValueError) as ctx:
                api.add_action("P1", "enter", "sleep", "5")
            self.assertIn("统一校验文案", str(ctx.exception))
            self.assertTrue(m.called)


if __name__ == "__main__":
    unittest.main()
