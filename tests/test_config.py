"""
配置系统测试：默认值合并、旧配置兼容、损坏备份、原子写入
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Config, CONFIG_VERSION  # noqa: E402


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmpdir.name) / "config.json"
        # 重置为默认状态
        Config._path = ""
        Config._data = Config._defaults()

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def test_init_creates_defaults_when_no_file(self):
        Config.init(path_override=self.cfg_path)
        self.assertEqual(Config.get("profiles"), [])
        self.assertEqual(Config.get("check_interval"), 3)
        self.assertEqual(Config.get("config_version"), CONFIG_VERSION)
        self.assertFalse(self.cfg_path.exists())   # init 不写文件，save 才写

    def test_old_config_missing_fields_gets_defaults(self):
        # 模拟老版本配置：只有部分字段
        old = {"profiles": [{"id": "P1", "name": "测试"}],
               "next_profile_id": 2}
        self.cfg_path.write_text(json.dumps(old, ensure_ascii=False),
                                 encoding="utf-8")
        Config.init(path_override=self.cfg_path)
        self.assertEqual(len(Config.get("profiles")), 1)
        self.assertEqual(Config.get("next_profile_id"), 2)
        # 缺失字段用默认值，不抛异常
        self.assertEqual(Config.get("check_interval"), 3)
        # 第 66 轮：dispwin 通路已删除，老配置里的这个键会被 _strip_legacy 清掉
        self.assertIsNone(Config.get("dispwin_path"))
        self.assertEqual(Config.get("config_version"), CONFIG_VERSION)

    def test_legacy_dlss_fields_are_stripped(self):
        """旧版本配置里的 DLSS 字段加载后应被清理"""
        old = {
            "profiles": [
                {"id": "P1", "name": "测试", "npi_profile_name": "DeltaForce"},
            ],
            "dlss_games": [{"id": "D1", "name": "游戏", "preset": 13}],
            "dlss_global_preset": 0,
            "dlss_indicator_on": False,
            "dlss_game_presets": {"P1": 13},
            "next_dlss_id": 2,
            "npi_path": r"C:\npi\nvidiaProfileInspector.exe",
            "check_interval": 5,
        }
        self.cfg_path.write_text(json.dumps(old, ensure_ascii=False),
                                 encoding="utf-8")
        Config.init(path_override=self.cfg_path)

        self.assertEqual(Config.get("check_interval"), 5)   # 正常字段保留
        self.assertNotIn("dlss_games", Config._data)
        self.assertNotIn("dlss_global_preset", Config._data)
        self.assertNotIn("npi_path", Config._data)
        self.assertNotIn("npi_profile_name", Config.get("profiles")[0])

    def test_corrupt_config_is_backed_up_not_silently_lost(self):
        self.cfg_path.write_text("{ this is not valid json !!!",
                                 encoding="utf-8")
        Config.init(path_override=self.cfg_path)
        # 损坏文件被移走，默认值生效
        self.assertEqual(Config.get("profiles"), [])
        backups = list(self.cfg_path.parent.glob("config.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertFalse(self.cfg_path.exists())

    def test_non_dict_config_is_backed_up(self):
        self.cfg_path.write_text('["not", "an", "object"]', encoding="utf-8")
        Config.init(path_override=self.cfg_path)
        self.assertEqual(Config.get("profiles"), [])
        backups = list(self.cfg_path.parent.glob("config.json.corrupt-*"))
        self.assertEqual(len(backups), 1)

    def test_save_is_atomic_and_reloadable(self):
        Config.init(path_override=self.cfg_path)
        Config.set("check_interval", 10)
        Config.set("profiles", [{"id": "P1", "name": "三角洲"}])
        Config.save()

        self.assertTrue(self.cfg_path.exists())
        # 无残留临时文件
        self.assertFalse(Path(str(self.cfg_path) + ".tmp").exists())

        # 重新加载
        Config.init(path_override=self.cfg_path)
        self.assertEqual(Config.get("check_interval"), 10)
        self.assertEqual(Config.get("profiles")[0]["name"], "三角洲")

    def test_save_unicode_content(self):
        Config.init(path_override=self.cfg_path)
        Config.set("profiles", [{"id": "P1", "name": "永劫无间🎮"}])
        Config.save()
        Config.init(path_override=self.cfg_path)
        self.assertEqual(Config.get("profiles")[0]["name"], "永劫无间🎮")

    def test_save_without_init_does_not_crash(self):
        Config._path = ""
        Config._data = {}
        Config.save()   # 应打印提示而不抛异常


if __name__ == "__main__":
    unittest.main()


class TestSaveReturnsBool(unittest.TestCase):
    """第 70 轮：保存失败必须能被调用方感知（原来是静默 print）。"""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def test_success_returns_true(self):
        from core.config import Config
        Config.init(path_override=os.path.join(self.tmp, "c.json"))
        self.assertTrue(Config.save())

    def test_bad_path_returns_false(self):
        from core.config import Config
        Config.init(path_override=os.path.join(self.tmp, "c.json"))
        Config._path = Path("Z:/definitely/not/here/c.json")
        self.assertFalse(Config.save())
        Config.init(path_override=os.path.join(self.tmp, "restore.json"))
