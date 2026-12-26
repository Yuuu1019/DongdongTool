"""实用工具页中英文切换回归（第 46 轮）。

覆盖：
- 默认中文：页头 / 启动卡片 / 详情页标题 / ← 返回 / 关键按钮；
- 切 English 即时重翻：页头、四张卡片、四个详情标题、返回按钮、
  定时关机按钮与状态行、电源计划下拉占位项、电源计划按钮；
- 切回中文复原；
- 「先切语言再建页面」也是英文（不是只在切换瞬间才生效）；
- 语言切换不检查系统、不查 powercfg、不安排/取消任何关机。

全程 offscreen + mock：pending_shutdown 返回 None（不读真实持久记录）、
is_power_plan_locked 返回 False（不读真实锁定状态文件）、
core.tools.subprocess.run 被替换（**任何**系统命令调用都会失败）。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.i18n import set_language, reset_for_test  # noqa: E402
import ui.pages.tools_page as tools_mod  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)


class _NoCommand:
    """任何系统命令调用都直接失败，保证测试绝不真的关机 / 改电源计划。"""

    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        raise AssertionError("测试期间不得调用任何系统命令：%r" % (args,))


class TestToolsPageI18n(unittest.TestCase):
    def setUp(self):
        reset_for_test()
        set_language("zh")
        self.no_cmd = _NoCommand()
        self._patches = [
            mock.patch.object(tools_mod, "pending_shutdown", return_value=None),
            mock.patch("core.power_plan.is_power_plan_locked", return_value=False),
            mock.patch("core.tools.subprocess.run", self.no_cmd),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        mock.patch.stopall()
        reset_for_test()

    def _page(self):
        page = tools_mod.ToolsPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.shutdown)
        return page

    # ── 默认中文 ──
    def test_default_chinese(self):
        page = self._page()
        self.assertEqual(page._shell.title_label.text(), "实用工具")
        self.assertIn("点卡片进入详情", page._shell.subtitle_label.text())
        titles = [label.text() for _key, label in page._detail_titles]
        expected = ["定时关机 / 取消关机", "内存工作集回收", "监视器开关",
                    "电源计划", "Windows 更新", "系统时间同步"]
        if hasattr(page, "_idx_vibrance") and page._idx_vibrance is not None:
            expected.append("数字振动")       # 第 166 轮新增工具
        self.assertEqual(titles, expected)
        self.assertEqual(page._back_buttons[0].text(), "← 返回")
        self.assertEqual(page.btn_schedule.text(), "安排关机")
        self.assertEqual(page.btn_cancel.text(), "取消关机")
        self.assertEqual(page.btn_clear.text(), "清除本地记录")
        self.assertIn("没有记录", page.countdown_label.text())

    def test_card_grid_chinese(self):
        page = self._page()
        cards = dict(page._tool_cards)
        self.assertEqual(cards["shutdown"]._title_label.text(), "定时关机")
        self.assertEqual(
            cards["shutdown"]._subtitle_label.text(), "到点自动关机 / 取消关机"
        )
        self.assertEqual(cards["memory"]._title_label.text(), "内存回收")
        self.assertEqual(cards["power"]._title_label.text(), "电源计划")
        self.assertEqual(cards["timesync"]._title_label.text(), "时间同步")
        self.assertEqual(
            cards["timesync"]._subtitle_label.text(), "与 Windows 时间服务同步"
        )

    # ── 切英文即时重翻 ──
    def test_switch_to_english(self):
        page = self._page()
        set_language("en")
        self.assertEqual(page._shell.title_label.text(), "Utilities")
        self.assertIn("click a card", page._shell.subtitle_label.text())
        titles = [label.text() for _key, label in page._detail_titles]
        expected = [
            "Timed Shutdown / Cancel",
            "Working-Set Cleanup",
            "Monitor On/Off",
            "Power Plans",
            "Windows Update",
            "System Time Sync",
        ]
        if hasattr(page, "_idx_vibrance") and page._idx_vibrance is not None:
            expected.append("Digital Vibrance")   # 第 166 轮新增工具
        self.assertEqual(titles, expected)
        self.assertEqual(page._back_buttons[0].text(), "← Back")
        self.assertEqual(page.btn_schedule.text(), "Schedule Shutdown")
        self.assertEqual(page.btn_cancel.text(), "Cancel Shutdown")
        self.assertEqual(page.btn_clear.text(), "Clear Local Record")
        self.assertIn("no pending shutdown", page.countdown_label.text())

    def test_card_grid_english(self):
        page = self._page()
        set_language("en")
        cards = dict(page._tool_cards)
        self.assertEqual(cards["shutdown"]._title_label.text(), "Timed Shutdown")
        self.assertEqual(
            cards["shutdown"]._subtitle_label.text(),
            "Auto shutdown at a set time / cancel it",
        )
        self.assertEqual(cards["monitor"]._title_label.text(), "Monitor On/Off")

    def test_power_labels_and_placeholder_english(self):
        page = self._page()
        set_language("en")
        self.assertEqual(page.btn_apply_power.text(), "Apply Selected Plan")
        self.assertEqual(page.btn_lock_power.text(), "Lock Power Plans")
        self.assertEqual(page.btn_apply_preset.text(), "Apply Preset")
        self.assertEqual(
            page.power_combo.itemText(0), "Select a power plan to switch to…"
        )
        # 切换语言后锁定行按真实锁定状态（mock 为未锁定）重绘
        self.assertIn("Unlocked", page.power_lock_label.text())

    # ── 切回中文 ──
    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertEqual(page.btn_schedule.text(), "Schedule Shutdown")
        set_language("zh")
        self.assertEqual(page.btn_schedule.text(), "安排关机")
        self.assertEqual(page._shell.title_label.text(), "实用工具")
        self.assertEqual(page._back_buttons[0].text(), "← 返回")

    # ── 先切语言再建页面 ──
    def test_page_built_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertEqual(page._shell.title_label.text(), "Utilities")
        self.assertEqual(page.btn_cancel.text(), "Cancel Shutdown")
        self.assertEqual(
            dict(page._tool_cards)["memory"]._title_label.text(), "Memory Cleanup"
        )

    # ── 安全：切换语言不碰系统 ──
    def test_language_switch_runs_no_system_command(self):
        page = self._page()
        set_language("en")
        set_language("zh")
        self.assertEqual(self.no_cmd.calls, [], "切换语言不得调用任何系统命令")
        # 状态行仍是「无记录」这一只读判定，说明没去查/改系统
        self.assertIn("没有记录", page.countdown_label.text())

    # ── 键必须有英文，不能靠回退 ──
    def test_no_missing_english_keys(self):
        """切英文后不得出现中文残留（开发者可见的回退信号）。"""
        page = self._page()
        set_language("en")
        texts = [page._shell.title_label.text(), page.btn_schedule.text()]
        texts += [label.text() for _key, label in page._detail_titles]
        texts += [c._title_label.text() for _tid, c in page._tool_cards]
        for t in texts:
            self.assertFalse(
                any("\u4e00" <= ch <= "\u9fff" for ch in t),
                "这些文案在英文下仍有中文：%r" % (t,),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
