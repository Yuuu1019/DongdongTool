"""
档案管理测试：CRUD、ID 与显示名分离、动作显示
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Config  # noqa: E402
from core.profile import (  # noqa: E402
    Profile, ProfileManager, get_action_name, get_action_display_param,
    resolve_action_list,
)


class TestProfile(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmpdir.name) / "config.json"
        Config.init(path_override=self.cfg_path)

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def test_create_uses_generated_id(self):
        p = ProfileManager.create("三角洲竞技")
        self.assertEqual(p.id, "P1")
        self.assertEqual(p.name, "三角洲竞技")
        self.assertEqual(ProfileManager.get_current().id, "P1")

    def test_rename_keeps_id_and_references(self):
        p = ProfileManager.create("旧名字")
        p.name = "低延迟模式"
        ProfileManager.update(p)

        all_p = ProfileManager.get_all()
        self.assertEqual(len(all_p), 1)
        self.assertEqual(all_p[0].id, "P1")          # ID 不变
        self.assertEqual(all_p[0].name, "低延迟模式")

        # 重新从磁盘加载，确认已持久化
        Config.init(path_override=self.cfg_path)
        self.assertEqual(ProfileManager.get_all()[0].name, "低延迟模式")

    def test_delete_last_profile_refused(self):
        ProfileManager.create("唯一档案")
        self.assertFalse(ProfileManager.delete("P1"))
        self.assertEqual(len(ProfileManager.get_all()), 1)

    def test_delete_profile_switches_current(self):
        ProfileManager.create("档案A")
        p2 = ProfileManager.create("档案B")
        ProfileManager.set_current(p2.id)
        self.assertTrue(ProfileManager.delete(p2.id))
        self.assertEqual(ProfileManager.get_current().id, "P1")

    def test_delete_profile_restores_its_snapshots(self):
        """回归：删除档案时自动恢复它改过的系统设置"""
        from unittest.mock import patch
        from core.snapshot import SnapshotStore

        ProfileManager.create("档案A")
        p2 = ProfileManager.create("档案B")

        before = {"w": 2560, "h": 1440, "hz": 165}
        SnapshotStore.capture(p2.id, p2.name, "resolution", before)

        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            ProfileManager.delete(p2.id)

        apply_mock.assert_called_once_with("resolution", before)
        self.assertFalse(SnapshotStore.profile_has_pending(p2.id))

    def test_get_current_falls_back_to_first(self):
        ProfileManager.create("档案A")
        Config.set("current_profile_id", "不存在的ID")
        self.assertEqual(ProfileManager.get_current().id, "P1")

    def test_profile_missing_fields_use_defaults(self):
        p = Profile({"id": "P9"})
        self.assertEqual(p.name, "新档案")
        self.assertEqual(p.trigger_mode, "start")
        self.assertEqual(p.actions, [])
        self.assertEqual(p.exit_actions, [])   # 老配置没有该字段 → 默认空
        self.assertFalse(p.exit_after_complete)
        # 老配置没有 auto_restore → 默认开启（安全性优先）
        self.assertTrue(p.auto_restore)

    def test_auto_restore_roundtrip(self):
        p = Profile({"id": "P1", "auto_restore": False})
        Config.set("profiles", [p.to_dict()])
        Config.save()
        Config.init(path_override=self.cfg_path)
        self.assertFalse(ProfileManager.get_all()[0].auto_restore)

    def test_exit_actions_roundtrip(self):
        p = Profile({
            "id": "P1", "name": "测试",
            "actions": [{"type": "sleep", "param": "1000"}],
            "exit_actions": [{"type": "resolution", "param": "2560x1440"}],
        })
        Config.set("profiles", [p.to_dict()])
        Config.save()
        Config.init(path_override=self.cfg_path)
        loaded = ProfileManager.get_all()[0]
        self.assertEqual(loaded.actions, [{"type": "sleep", "param": "1000"}])
        self.assertEqual(
            loaded.exit_actions,
            [{"type": "resolution", "param": "2560x1440"}],
        )

    def test_resolve_action_list(self):
        """触发原因 → 动作列表的映射规则"""
        start_p = Profile({
            "id": "P1", "trigger_mode": "start",
            "actions": [{"type": "a"}], "exit_actions": [{"type": "b"}],
        })
        # start 模式：启动=进入动作，关闭=退出动作
        self.assertEqual(resolve_action_list(start_p, "已启动"),
                         [{"type": "a"}])
        self.assertEqual(resolve_action_list(start_p, "已关闭"),
                         [{"type": "b"}])

        close_p = Profile({
            "id": "P2", "trigger_mode": "close",
            "actions": [{"type": "a"}], "exit_actions": [{"type": "b"}],
        })
        # close 模式：关闭=进入动作（桌面档案），启动=退出动作
        self.assertEqual(resolve_action_list(close_p, "已关闭"),
                         [{"type": "a"}])
        self.assertEqual(resolve_action_list(close_p, "已启动"),
                         [{"type": "b"}])

    def test_resolve_without_exit_actions(self):
        """老档案没有退出动作：退出原因返回空列表，不执行任何动作"""
        p = Profile({
            "id": "P1", "trigger_mode": "start",
            "actions": [{"type": "a"}],
        })
        self.assertEqual(resolve_action_list(p, "已关闭"), [])
        self.assertEqual(resolve_action_list(p, "已启动"), [{"type": "a"}])

    def test_profile_to_dict_roundtrip(self):
        p = Profile({
            "id": "P1", "name": "测试", "launcher_process": "a.exe",
            "actions": [{"type": "sleep", "param": "1000"}],
        })
        Config.set("profiles", [p.to_dict()])
        Config.save()
        Config.init(path_override=self.cfg_path)
        loaded = ProfileManager.get_all()[0]
        self.assertEqual(loaded.actions, [{"type": "sleep", "param": "1000"}])

    def test_action_display(self):
        self.assertEqual(get_action_name("resolution"), "改分辨率")
        self.assertEqual(get_action_name("不存在的类型"), "不存在的类型")
        self.assertEqual(
            get_action_display_param({"type": "monitor", "param": "enable"}),
            "启用"
        )
        self.assertEqual(
            get_action_display_param({"type": "sleep", "param": "1500"}),
            "1.5 秒"
        )
        self.assertEqual(
            get_action_display_param({"type": "run",
                                      "param": r"C:\x\game.exe"}),
            "game.exe"
        )


if __name__ == "__main__":
    unittest.main()
