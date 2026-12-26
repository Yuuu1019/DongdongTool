"""core/api.py 只读门面测试（zh / en 两套）。

重点：
- list_action_types / get_profile 必须按 lang 返回对应语言，不能跟随全局状态；
- 英文模式下不许出现中文；
- 中文模式下与 lite（ACTION_TYPES 原文 / i18n zh）逐字一致。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import api                      # noqa: E402
from core.config import Config            # noqa: E402
from core.i18n import set_language        # noqa: E402

PROFILE = {
    "id": "P1",
    "name": "测试档案",
    "launcher_process": "launcher.exe",
    "game_process": "game.exe",
    "extra_processes": "a.exe;b.exe",
    "launcher_path": "D:/x/launcher.exe",
    "game_path": "D:/x/game.exe",
    "trigger_mode": "start",
    "actions": [
        {"type": "resolution", "param": "1920x1080"},
        {"type": "sleep", "param": "1000"},
    ],
    "exit_actions": [{"type": "kill", "param": "game.exe"}],
    "exit_after_complete": True,
    "auto_restore": False,
}

CJK = lambda s: any("\u4e00" <= ch <= "\u9fff" for ch in s or "")   # noqa: E731


class ApiReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self._old_lang = "zh"
        self.tmp = tempfile.mkdtemp(prefix="dd_api_")
        cfg = Path(self.tmp) / "config.json"
        cfg.write_text(json.dumps({
            "profiles": [PROFILE],
            "current_profile_id": "P1",
            "next_profile_id": 2,
        }, ensure_ascii=False), encoding="utf-8")
        Config.init(str(cfg))
        self.addCleanup(set_language, "zh")
        self.addCleanup(lambda: Config.init(str(Path(self.tmp) / "config.json")))

    # ── 档案 ──
    def test_list_profiles_shape(self):
        rows = api.list_profiles()
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), {"id", "name", "active"})
        self.assertTrue(rows[0]["active"], "current_profile_id 应标成 active")

    def test_get_profile_fields(self):
        p = api.get_profile("P1")
        self.assertEqual(p["game_process"], "game.exe")
        self.assertEqual(len(p["actions_enter"]), 2)
        self.assertEqual(len(p["actions_exit"]), 1)
        self.assertTrue(p["exit_after_complete"])

    def test_get_profile_missing_raises(self):
        with self.assertRaises(KeyError):
            api.get_profile("NOPE")

    # ── 动作名 i18n ──
    def test_action_types_zh_matches_lite(self):
        rows = {r["type"]: r for r in api.list_action_types("zh")}
        self.assertEqual(rows["resolution"]["name"], "改分辨率")
        self.assertEqual(rows["resolution"]["hint"], "宽x高，如 1920x1080")
        self.assertEqual(rows["sleep"]["name"], "等待")
        for r in rows.values():
            self.assertFalse(r["name_key"].endswith(".name."), "key 拼错了")
            self.assertTrue(r["name_key"].startswith("act.type."))

    def test_action_types_en_has_no_cjk(self):
        rows = api.list_action_types("en")
        self.assertGreaterEqual(len(rows), 10)
        for r in rows:
            self.assertFalse(CJK(r["name"]), f"英文名里混了中文：{r['type']} {r['name']}")
            self.assertFalse(CJK(r["hint"]), f"英文提示里混了中文：{r['type']} {r['hint']}")
        by_type = {r["type"]: r for r in rows}
        self.assertEqual(by_type["resolution"]["name"], "Change Resolution")

    def test_language_param_wins_over_global(self):
        """显式传 en 时，即使全局语言是 zh，也必须返回英文。"""
        set_language("zh")
        rows = {r["type"]: r for r in api.list_action_types("en")}
        self.assertEqual(rows["sleep"]["name"], "Wait")

        set_language("en")
        rows = {r["type"]: r for r in api.list_action_types("zh")}
        self.assertEqual(rows["sleep"]["name"], "等待")

    def test_profile_actions_follow_lang(self):
        zh = api.get_profile("P1", "zh")
        en = api.get_profile("P1", "en")
        self.assertEqual(zh["actions_enter"][0]["name"], "改分辨率")
        self.assertEqual(en["actions_enter"][0]["name"], "Change Resolution")
        for a in en["actions_enter"] + en["actions_exit"]:
            self.assertFalse(CJK(a["name"]), a)

    # ── 监控 ──
    def test_monitor_status_defaults_to_not_running(self):
        st = api.get_monitor_status()
        self.assertFalse(st["running"])
        self.assertEqual(st["profile_id"], "P1")
        self.assertEqual(st["last_error"], "")

    def test_monitor_provider_is_used(self):
        api.set_monitor_provider(lambda: {"running": True, "profile_id": "P9"})
        self.addCleanup(api.set_monitor_provider, None)
        st = api.get_monitor_status()
        self.assertTrue(st["running"])
        self.assertEqual(st["profile_id"], "P9")

    def test_broken_provider_does_not_raise(self):
        api.set_monitor_provider(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.addCleanup(api.set_monitor_provider, None)
        st = api.get_monitor_status()
        self.assertFalse(st["running"])
        self.assertIn("boom", st["last_error"])


if __name__ == "__main__":
    unittest.main()
