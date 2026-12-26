"""core/api.py 档案写操作测试：新建 / 改名 / 删除 / 切换当前。

重点锁住三件事：
1. 校验（空名、重名、删最后一个）；
2. 每次写都真的落盘（重新读文件核对）；
3. 保存失败必须回滚内存并抛错，不能假装成功。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import api                      # noqa: E402
from core.config import Config            # noqa: E402


class ProfileCrudTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dd_crud_"))
        self.path = self.dir / "config.json"
        self.path.write_text(json.dumps({
            "profiles": [
                {"id": "P1", "name": "甲", "actions": [], "exit_actions": []},
                {"id": "P2", "name": "乙", "actions": [], "exit_actions": []},
            ],
            "current_profile_id": "P1",
            "next_profile_id": 3,
        }, ensure_ascii=False), encoding="utf-8")
        Config.init(str(self.path))

    # ── 读盘工具：确认真的写进去了 ──
    def _disk_names(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return [p["name"] for p in data["profiles"]]

    # ── 新建 ──
    def test_create_writes_to_disk(self):
        res = api.create_profile("  丙  ")
        self.assertEqual(res["name"], "丙")
        self.assertIn("丙", self._disk_names())
        self.assertEqual(len(api.list_profiles()), 3)

    def test_create_switches_active_to_new_profile(self):
        """与 lite 对齐：新建后 active 必须是新档案。"""
        res = api.create_profile("新建即当前")
        self.assertEqual(Config.get("current_profile_id"), res["id"])
        actives = [p["id"] for p in api.list_profiles() if p["active"]]
        self.assertEqual(actives, [res["id"]])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["current_profile_id"], res["id"])

    def test_read_operations_do_not_change_active(self):
        """B1：打开详情 / 列档案都不能改 active。"""
        api.set_active_profile("P1")
        before = Config.get("current_profile_id")
        api.get_profile("P2")
        api.list_profiles()
        api.list_action_types()
        api.get_monitor_status()
        self.assertEqual(Config.get("current_profile_id"), before)

    def test_create_rejects_empty_name(self):
        for bad in ("", "   ", None):
            with self.assertRaises(ValueError):
                api.create_profile(bad)
        self.assertEqual(len(api.list_profiles()), 2)

    def test_create_rejects_duplicate_name(self):
        with self.assertRaises(ValueError):
            api.create_profile("甲")
        with self.assertRaises(ValueError):
            api.create_profile(" 甲 ")
        self.assertEqual(self._disk_names(), ["甲", "乙"])

    def test_create_rejects_too_long_name(self):
        with self.assertRaises(ValueError):
            api.create_profile("长" * (api.MAX_NAME_LEN + 1))

    def test_create_rolls_back_when_save_fails(self):
        before = api.list_profiles()
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.create_profile("会失败")
        self.assertEqual(api.list_profiles(), before, "保存失败必须回滚内存")
        self.assertEqual(self._disk_names(), ["甲", "乙"])

    # ── 改名 ──
    def test_rename_updates_disk(self):
        api.rename_profile("P1", "甲改")
        self.assertIn("甲改", self._disk_names())
        self.assertNotIn("甲", self._disk_names())

    def test_rename_rejects_duplicate_and_empty(self):
        with self.assertRaises(ValueError):
            api.rename_profile("P1", "乙")
        with self.assertRaises(ValueError):
            api.rename_profile("P1", "  ")
        self.assertEqual(self._disk_names(), ["甲", "乙"])

    def test_rename_same_name_is_allowed(self):
        api.rename_profile("P1", "甲")           # 排除自身，不算重名
        self.assertEqual(self._disk_names(), ["甲", "乙"])

    def test_rename_missing_profile(self):
        with self.assertRaises(KeyError):
            api.rename_profile("NOPE", "随便")

    def test_rename_rolls_back_when_save_fails(self):
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.rename_profile("P1", "新名字")
        self.assertEqual(api.list_profiles()[0]["name"], "甲")
        self.assertEqual(self._disk_names(), ["甲", "乙"])

    # ── 删除 ──
    def test_delete_non_active(self):
        res = api.delete_profile("P2")
        self.assertEqual(res["deleted"], "P2")
        self.assertEqual(res["active"], "P1")
        self.assertEqual(self._disk_names(), ["甲"])

    def test_delete_active_falls_back_to_first(self):
        api.set_active_profile("P2")
        res = api.delete_profile("P2")
        self.assertEqual(res["active"], "P1")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["current_profile_id"], "P1")

    def test_delete_last_is_rejected(self):
        api.delete_profile("P2")
        with self.assertRaises(ValueError):
            api.delete_profile("P1")
        self.assertEqual(self._disk_names(), ["甲"])

    def test_delete_missing(self):
        with self.assertRaises(KeyError):
            api.delete_profile("NOPE")

    def test_delete_rolls_back_when_save_fails(self):
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.delete_profile("P2")
        self.assertIn("乙", self._disk_names())
        self.assertEqual(len(api.list_profiles()), 2)

    # ── 切换当前 ──
    def test_set_active_writes_disk(self):
        api.set_active_profile("P2")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["current_profile_id"], "P2")
        actives = [p["id"] for p in api.list_profiles() if p["active"]]
        self.assertEqual(actives, ["P2"])

    def test_set_active_missing(self):
        with self.assertRaises(KeyError):
            api.set_active_profile("NOPE")

    def test_set_active_rolls_back_when_save_fails(self):
        with mock.patch.object(Config, "save", return_value=False):
            with self.assertRaises(OSError):
                api.set_active_profile("P2")
        self.assertEqual(Config.get("current_profile_id"), "P1")


if __name__ == "__main__":
    unittest.main()
