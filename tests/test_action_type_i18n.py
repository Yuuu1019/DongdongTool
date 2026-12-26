"""动作类型名 / hint / 参数摘要 i18n 回归测试 —— 第 49 轮。

背景：第 48 轮把对话框文案翻完了，但动作类型名仍来自 ``core.profile.ACTION_TYPES``
的中文字面量，导致英文态出现「对话框英文、动作列表/下拉中文」。第 49 轮改为
``get_action_name`` / ``get_action_hint`` / ``get_action_display_param`` 统一走
``act.type.<t>.name|hint`` 与 ``act.param.*``，zh 与原值逐字一致。

覆盖：
1. 键覆盖：每个 ACTION_TYPES 类型都有 name/hint 键，且没有多余键
2. zh 逐字一致（防止改文案时两处漂移）
3. en 存在且不含中文
4. get_action_name / get_action_hint 的 zh 默认态与未知类型回退
5. get_action_display_param 的 monitor / icc / sleep 中英切换
6. 英文态下动作类型名全部转英文（无 CJK）
7. 兜底：动作类型新增但没补键时，不把 key 本身显示到界面

全程 offscreen + 纯内存，不读写配置、不碰系统设置。
"""

import os
import re
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import i18n  # noqa: E402
from core.i18n import _STRINGS  # noqa: E402
from core.profile import (  # noqa: E402
    ACTION_TYPES, get_action_display_param, get_action_hint, get_action_name,
)

CJK = re.compile(r"[\u4e00-\u9fff]")


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset_for_test()
        i18n.set_language("zh")

    def tearDown(self):
        i18n.reset_for_test()


class TestKeyCoverage(_Base):
    def test_every_type_has_name_and_hint_keys(self):
        missing = []
        for t in ACTION_TYPES:
            for suffix in ("name", "hint"):
                key = f"act.type.{t['type']}.{suffix}"
                if key not in _STRINGS:
                    missing.append(key)
        self.assertEqual(missing, [], f"缺少动作类型键：{missing}")

    def test_no_orphan_type_keys(self):
        known = {f"act.type.{t['type']}.{s}" for t in ACTION_TYPES for s in ("name", "hint")}
        registered = {k for k in _STRINGS if k.startswith("act.type.")}
        self.assertEqual(sorted(registered - known), [], "登记了多余的动作类型键")

    def test_zh_matches_action_types_verbatim(self):
        """zh 必须与 ACTION_TYPES 的 name/hint 逐字一致（改一处必须改两处）。"""
        for t in ACTION_TYPES:
            self.assertEqual(_STRINGS[f"act.type.{t['type']}.name"]["zh"], t["name"])
            self.assertEqual(_STRINGS[f"act.type.{t['type']}.hint"]["zh"], t["hint"])

    def test_all_type_keys_have_clean_en(self):
        for t in ACTION_TYPES:
            for suffix in ("name", "hint"):
                key = f"act.type.{t['type']}.{suffix}"
                en = _STRINGS[key].get("en", "")
                self.assertTrue(en, f"{key} 缺 en")
                self.assertFalse(CJK.search(en), f"{key} 的 en 混入中文：{en}")


class TestZhDefault(_Base):
    def test_names_unchanged_in_zh(self):
        expected = {
            "resolution": "改分辨率", "monitor": "监视器", "icc": "ICC 滤镜",
            "cleanmem": "清理内存", "run": "启动程序", "openurl": "打开网页",
            "kill": "结束进程", "sleep": "等待", "exit": "结束本脚本",
        }
        for t, name in expected.items():
            self.assertEqual(get_action_name(t), name)

    def test_hints_unchanged_in_zh(self):
        self.assertEqual(get_action_hint("resolution"), "宽x高，如 1920x1080")
        self.assertEqual(get_action_hint("exit"), "无参数")

    def test_unknown_type_falls_back(self):
        self.assertEqual(get_action_name("不存在的类型"), "不存在的类型")
        self.assertEqual(get_action_hint("不存在的类型"), "")


class TestEnglish(_Base):
    def test_names_translated(self):
        i18n.set_language("en")
        self.assertEqual(get_action_name("resolution"), "Change Resolution")
        self.assertEqual(get_action_name("exit"), "Exit This Script")
        for t in ACTION_TYPES:
            name = get_action_name(t["type"])
            self.assertFalse(CJK.search(name), name)

    def test_hints_translated(self):
        i18n.set_language("en")
        self.assertEqual(get_action_hint("sleep"), "Seconds")
        for t in ACTION_TYPES:
            self.assertFalse(CJK.search(get_action_hint(t["type"])))

    def test_unknown_type_falls_back_in_en(self):
        i18n.set_language("en")
        self.assertEqual(get_action_name("nope"), "nope")
        self.assertEqual(get_action_hint("nope"), "")


class TestDisplayParam(_Base):
    def test_monitor_zh_and_en(self):
        self.assertEqual(
            get_action_display_param({"type": "monitor", "param": "enable"}), "启用")
        self.assertEqual(
            get_action_display_param({"type": "monitor", "param": "disable"}), "禁用")
        i18n.set_language("en")
        self.assertEqual(
            get_action_display_param({"type": "monitor", "param": "enable"}), "Enable")
        self.assertEqual(
            get_action_display_param({"type": "monitor", "param": "disable"}), "Disable")

    def test_icc_zh_and_en(self):
        self.assertEqual(
            get_action_display_param({"type": "icc", "param": "restore"}), "恢复原样")
        self.assertEqual(
            get_action_display_param({"type": "icc", "param": "on"}), "开启")
        i18n.set_language("en")
        self.assertEqual(
            get_action_display_param({"type": "icc", "param": "restore"}), "Restore original")
        self.assertEqual(
            get_action_display_param({"type": "icc", "param": "off"}), "Off")

    def test_sleep_formats_per_language(self):
        self.assertEqual(get_action_display_param({"type": "sleep", "param": "1500"}), "1.5 秒")
        i18n.set_language("en")
        self.assertEqual(get_action_display_param({"type": "sleep", "param": "1500"}), "1.5s")

    def test_language_neutral_values_unchanged(self):
        for lang in ("zh", "en"):
            i18n.set_language(lang)
            self.assertEqual(
                get_action_display_param({"type": "run", "param": r"C:\x\game.exe"}), "game.exe")
            self.assertEqual(get_action_display_param({"type": "cleanmem"}), "—")
            self.assertEqual(get_action_display_param({"type": "exit"}), "—")


class TestNoKeyLeak(_Base):
    def test_translated_or_falls_back_not_key(self):
        """动态拼接键缺失时回退原值，绝不把 key 本身显示到界面。"""
        from core.profile import _translated_or
        self.assertEqual(_translated_or("act.type.不存在.name", "原始名"), "原始名")


if __name__ == "__main__":
    unittest.main()
