"""文案：「屏幕」→「监视器」只改监视器开关语境，不许波及 ICC 的屏幕颜色。

用源码扫描而不是逐个函数调用，好处是任何新增的同类文案也会被这条测试盯住。
"""

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SWITCH_FILES = ("core/monitor.py", "core/executor.py")
FORBIDDEN = ("屏幕开关", "屏幕切换", "屏幕状态")


class TestMonitorWording(unittest.TestCase):
    def _read(self, rel):
        with io.open(ROOT / rel, encoding="utf-8") as f:
            return f.read()

    def test_no_screen_switch_wording_left(self):
        for rel in SWITCH_FILES:
            text = self._read(rel)
            for word in FORBIDDEN:
                self.assertNotIn(word, text,
                                 f"{rel} 里还有「{word}」，应统一成「监视器」")

    def test_monitor_messages_use_monitor_wording(self):
        mon = self._read("core/monitor.py")
        self.assertIn("切换监视器状态", mon)
        exe = self._read("core/executor.py")
        self.assertIn("切换监视器状态", exe)
        self.assertIn("监视器当前已启用", exe)
        self.assertIn("本次监视器切换未执行", exe)

    def test_icc_screen_color_untouched(self):
        """ICC 语境里的「屏幕颜色」必须保留原样。"""
        i18n = self._read("core/i18n.py")
        self.assertIn("校准屏幕颜色", i18n)

    def test_action_hint_clarifies_not_power(self):
        from core.i18n import _STRINGS
        zh = _STRINGS["act.type.monitor.hint"]["zh"]
        en = _STRINGS["act.type.monitor.hint"]["en"]
        self.assertIn("监视器", zh)
        self.assertIn("不等于关显示器电源", zh)
        self.assertIn("Monitor", _STRINGS["act.type.monitor.name"]["en"])
        self.assertNotIn("Screen", en)
        self.assertIn("monitor devices", en)

    def test_action_types_hint_matches_i18n(self):
        from core.i18n import _STRINGS
        from core.profile import ACTION_TYPES
        hint = next(t["hint"] for t in ACTION_TYPES if t["type"] == "monitor")
        self.assertEqual(_STRINGS["act.type.monitor.hint"]["zh"], hint)


if __name__ == "__main__":
    unittest.main()
