"""
档案设置对话框易用性回归测试（任务 P5，第 19 轮）。

覆盖：
- 进程名合法性纯函数校验（含非法字符、路径容忍）。
- 保存前轻量校验（非法进程名 / 触发时机未选 → 友好提示，且阻止保存）。
- 字段说明、触发时机白话图文说明、勾选框明确文案等易用性落地。

安全：不真实改动任何系统设置——所有进程/文件/系统写入均 mock 或纯逻辑校验。
"""

import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication, QLabel, QDialog

from core.profile import Profile


# ─────────────────────────────── 纯函数校验（不依赖 Qt） ───────────────────────────────

class TestProcessNameValidation(unittest.TestCase):
    def test_empty_is_valid(self):
        from ui.dialogs.profile_settings_dialog import is_valid_process_name
        ok, msg = is_valid_process_name("")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_plain_name_valid(self):
        from ui.dialogs.profile_settings_dialog import is_valid_process_name
        self.assertTrue(is_valid_process_name("notepad.exe")[0])
        self.assertTrue(is_valid_process_name("Game")[0])

    def test_wildcard_is_illegal(self):
        from ui.dialogs.profile_settings_dialog import is_valid_process_name
        ok, msg = is_valid_process_name("game?.exe")
        self.assertFalse(ok)
        self.assertIn("?", msg)

    def test_path_is_tolerated(self):
        # 粘贴完整路径会被归一成文件名，不判非法
        from ui.dialogs.profile_settings_dialog import is_valid_process_name
        self.assertTrue(is_valid_process_name(r"C:\Games\foo.exe")[0])


class TestValidateProfileInputs(unittest.TestCase):
    def test_no_errors_when_valid(self):
        from ui.dialogs.profile_settings_dialog import validate_profile_inputs
        self.assertEqual(
            validate_profile_inputs("steam.exe", "game.exe", "anti.exe;b.exe", "start"),
            [],
        )

    def test_illegal_char_in_launcher(self):
        from ui.dialogs.profile_settings_dialog import validate_profile_inputs
        errs = validate_profile_inputs("a*.exe", "", "", "start")
        self.assertTrue(any("启动器" in e for e in errs))

    def test_illegal_char_in_extra(self):
        from ui.dialogs.profile_settings_dialog import validate_profile_inputs
        errs = validate_profile_inputs("", "", "good.exe;bad?.exe", "start")
        self.assertTrue(any("附加程序" in e for e in errs))

    def test_empty_trigger_mode(self):
        from ui.dialogs.profile_settings_dialog import validate_profile_inputs
        errs = validate_profile_inputs("game.exe", "", "", "")
        self.assertTrue(any("触发时机" in e for e in errs))


# ─────────────────────────────── UI 行为与文案（offscreen） ───────────────────────────────

class TestProfileSettingsDialogUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make(self, data=None):
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        return ProfileSettingsDialog(Profile(data or {"id": "P1", "name": "t"}))

    def test_field_help_present(self):
        """说明挂在标签旁的 i 图标上（第 135 轮），输入框本身不带 tooltip。"""
        d = self._make()
        joined = "\n".join(dot.tip_text() for dot, _src in d._info_dots)
        joined += "\n" + d.programs_hint.text()
        for kw in ("游戏客户端", "游戏主程序", "附加程序", "分号"):
            self.assertIn(kw, joined, "缺少字段说明文案（i 图标里也没有）")
        self.assertEqual(d.edit_launcher.toolTip(), "",
                         "输入框不该再挂说明，鼠标点进去会突然弹字")

    def test_info_dots_share_one_column(self):
        """★ ⓘ 必须竖着对齐成一列：标签列宽统一，不能各写各的。"""
        d = self._make()
        xs = [dot.mapTo(d, dot.rect().topLeft()).x() for dot, _src in d._info_dots[:4]]
        self.assertEqual(len(set(xs)), 1, f"ⓘ 没对齐：{xs}")

    def test_labels_not_clipped(self):
        """英文标签比中文长，列宽要按最宽的算，不能固定 72 裁字。"""
        d = self._make()
        from core.i18n import set_language
        try:
            set_language("en")
            for label in d._field_labels:
                self.assertGreaterEqual(label.width(), label.sizeHint().width(),
                                        f"标签被裁：{label.text()}")
        finally:
            set_language("zh")          # 语言是全局状态，别污染后续用例

    def test_trigger_help_updates_with_selection(self):
        d = self._make()
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("start"))
        self.assertIn("启动检测", d.label_trigger_help.text())
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("close"))
        self.assertIn("关闭检测", d.label_trigger_help.text())
        d.combo_trigger.setCurrentIndex(-1)  # 未选
        self.assertIn("还没选", d.label_trigger_help.text())

    def test_checkbox_clear_text(self):
        d = self._make()
        self.assertIn("退出时自动还原", d.cb_auto_restore.text())
        self.assertIn("序列完成后退出", d.cb_exit.text())

    def test_save_blocked_on_illegal_name(self):
        d = self._make()
        d.edit_launcher.setText("a*.exe")
        d._on_ok()
        self.assertNotEqual(d.result(), QDialog.Accepted)  # 未保存
        # 友好提示已写入（可见性是渲染层，未显示窗口下恒为 False，标 NEEDS_REVIEW）
        self.assertIn("启动器", d.label_advice.text())

    def test_save_blocked_on_empty_trigger(self):
        d = self._make()
        d.combo_trigger.setCurrentIndex(-1)  # 未选触发时机（placeholder 状态）
        self.assertIsNone(d.combo_trigger.currentData())
        d._on_ok()
        self.assertNotEqual(d.result(), QDialog.Accepted)
        self.assertIn("触发时机", d.label_advice.text())

    def test_save_proceeds_when_valid(self):
        d = self._make()
        d.edit_launcher.setText("steam.exe")
        d.edit_game.setText("game.exe")
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("start"))
        # 屏蔽真实进程查询，避免触碰系统
        with mock.patch.object(d, "_refresh_status"):
            d._on_ok()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(d.profile.launcher_process, "steam.exe")
        self.assertEqual(d.profile.game_process, "game.exe")
        self.assertEqual(d.profile.trigger_mode, "start")


if __name__ == "__main__":
    unittest.main()
