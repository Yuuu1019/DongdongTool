"""
档案设置对话框 i18n 回归测试 —— 第 48 轮

覆盖：
1. zh 默认态：标题 / 副标题 / 表单标签 / 占位符 / 勾选框 / 按钮 / 触发项与原文一致
2. 切 en：静态文案整体换语言（含已打开的对话框）
3. 触发时机下拉按 data 保留选中，白话说明随语言切换
4. 已选文件路径行、状态与建议提示随语言切换
5. validate_profile_inputs / is_valid_process_name 提示随语言切换，zh 关键字不丢
6. 切语言不重置用户已填内容（三个输入框 / 触发项 / 两个勾选框）
7. 边界：core.proc_query 的 friendly_summary 状态文案属 core 数据，英文态仍为中文

全部 offscreen + 全 mock（进程查询被替换），不触真实进程、不改任何系统设置。
"""

import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import i18n  # noqa: E402
from core.logger import Logger  # noqa: E402
from core.profile import Profile  # noqa: E402
from ui.dialogs.profile_settings_dialog import (  # noqa: E402
    ProfileSettingsDialog, is_valid_process_name, validate_profile_inputs,
)

CJK = re.compile(r"[\u4e00-\u9fff]")


def _empty_status(targets):
    return []


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        i18n.reset_for_test()
        self.addCleanup(i18n.reset_for_test)
        # 进程查询保持 mock：不读取本机真实进程列表
        patcher = mock.patch(
            "ui.dialogs.profile_settings_dialog.query_status", _empty_status
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _dlg(self, data=None):
        profile = Profile(data or {"id": "P1", "name": "t"})
        return ProfileSettingsDialog(profile)


class TestStaticTexts(_Base):
    def test_zh_defaults(self):
        d = self._dlg()
        self.assertEqual(d.windowTitle(), "档案设置")
        self.assertEqual(d.title_label.text(), "档案设置")
        self.assertEqual(d.subtitle_label.text(), "选择要监控的程序和触发时机")
        self.assertEqual(d._lbl_launcher.text(), "启动器程序")
        self.assertEqual(d._lbl_game.text(), "游戏程序")
        self.assertEqual(d._lbl_extra.text(), "附加程序")
        self.assertEqual(d._lbl_trigger.text(), "触发时机")
        self.assertEqual(d.btn_cancel.text(), "取消")
        self.assertEqual(d.btn_ok.text(), "确定")
        self.assertEqual(d.btn_refresh.text(), "刷新")
        self.assertEqual(d.head_title.text(), "当前运行状态")
        # 第 134 轮起「请选择触发时机」只做 placeholder，不再是可选项
        self.assertEqual(d.combo_trigger.count(), 3)
        self.assertEqual(d.combo_trigger.itemText(0), "程序启动时")
        self.assertEqual(d.combo_trigger.itemText(1), "程序全部关闭时")
        self.assertEqual(d.combo_trigger.itemText(2), "仅手动")
        # 新档案默认带 trigger_mode="start"，所以第一项就是真实选中项；
        # placeholder 只在 index = -1（未选）时显示
        self.assertEqual(d.combo_trigger.currentIndex(), 0)
        self.assertEqual(d.combo_trigger.currentData(), "start")
        self.assertEqual(d.combo_trigger.placeholderText(), "请选择触发时机（必选）")

    def test_switch_to_en_updates_open_dialog(self):
        d = self._dlg()
        i18n.set_language("en")
        self.assertEqual(d.windowTitle(), "Profile Settings")
        self.assertEqual(d.title_label.text(), "Profile Settings")
        self.assertEqual(d._lbl_launcher.text(), "Launcher program")
        self.assertEqual(d._lbl_game.text(), "Game program")
        self.assertEqual(d._lbl_extra.text(), "Extra programs")
        self.assertEqual(d._lbl_trigger.text(), "Trigger")
        self.assertEqual(d.btn_cancel.text(), "Cancel")
        self.assertEqual(d.btn_ok.text(), "OK")
        self.assertEqual(d.btn_refresh.text(), "Refresh")
        self.assertEqual(d.combo_trigger.itemText(0), "When the program starts")
        self.assertEqual(d.combo_trigger.placeholderText(),
                         "Choose a trigger (required)")
        self.assertIn("Quit this app", d.cb_exit.text())
        self.assertIn("Restore the settings", d.cb_auto_restore.text())

    def test_help_labels_translated(self):
        d = self._dlg()
        i18n.set_language("en")
        for label in (d.launcher_help, d.game_help, d.extra_help,
                      d.exit_hint, d.restore_hint, d.hint_label):
            self.assertTrue(label.text(), "说明文案为空")
            self.assertFalse(CJK.search(label.text()),
                             f"英文态仍有中文：{label.text()[:40]}")

    def test_info_dots_translated(self):
        """标签旁的 i 图标说明也要跟着切语言。"""
        d = self._dlg()
        zh = [dot.tip_text() for dot, _src in d._info_dots]
        self.assertTrue(all(zh), "有 i 图标没挂说明")
        i18n.set_language("en")
        en = [dot.tip_text() for dot, _src in d._info_dots]
        for text in en:
            self.assertFalse(CJK.search(text), f"英文态 i 图标里还有中文：{text[:30]}")
        self.assertNotEqual(zh, en)

    def test_placeholders_translated(self):
        d = self._dlg()
        i18n.set_language("en")
        # 占位符改成短示例（长说明挪到 tooltip），这里只验「是英文且是示例」
        self.assertIn("e.g.", d.edit_launcher.placeholderText())
        self.assertIn("Naraka", d.edit_game.placeholderText())
        self.assertIn("semicolons", d.edit_extra.placeholderText())
        for edit in (d.edit_launcher, d.edit_game, d.edit_extra):
            self.assertFalse(CJK.search(edit.placeholderText()))

    def test_round_trip_back_to_zh(self):
        d = self._dlg()
        i18n.set_language("en")
        i18n.set_language("zh")
        self.assertEqual(d.title_label.text(), "档案设置")
        self.assertEqual(d.btn_ok.text(), "确定")
        self.assertEqual(d._lbl_trigger.text(), "触发时机")


class TestTriggerHelp(_Base):
    def test_help_follows_selection(self):
        d = self._dlg()
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("start"))
        self.assertIn("启动检测", d.label_trigger_help.text())
        i18n.set_language("en")
        self.assertIn("Start detection", d.label_trigger_help.text())

    def test_selection_preserved(self):
        d = self._dlg()
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("close"))
        i18n.set_language("en")
        self.assertEqual(d.combo_trigger.currentData(), "close")
        self.assertIn("Close detection", d.label_trigger_help.text())

    def test_empty_placeholder_help_translated(self):
        d = self._dlg()
        d.combo_trigger.setCurrentIndex(-1)   # 未选：回到 placeholder
        self.assertIn("还没选", d.label_trigger_help.text())
        i18n.set_language("en")
        self.assertIn("Nothing selected", d.label_trigger_help.text())


class TestStatusAndPaths(_Base):
    def test_status_empty_translated(self):
        d = self._dlg()
        self.assertIn("还没选择", d.label_status.text())
        i18n.set_language("en")
        self.assertIn("No program selected", d.label_status.text())

    def test_path_label_translated(self):
        d = self._dlg()
        d.launcher_path = os.path.join("C:", "Games", "steam.exe")
        d._set_path_label(d.label_launcher_path, d.launcher_path)
        self.assertIn("已选文件", d.label_launcher_path.text())
        i18n.set_language("en")   # 走 _retranslate 重画路径行
        self.assertIn("Selected file", d.label_launcher_path.text())
        self.assertIn("steam.exe", d.label_launcher_path.text())

    def test_missing_path_advice_translated(self):
        d = self._dlg()
        d.game_path = os.path.join("C:", "Nope", "gone.exe")
        i18n.set_language("en")
        d._render_status()
        text = d.label_advice.text()
        self.assertIn("gone.exe", text)
        self.assertIn("no longer at its original location", text)
        self.assertIn("Browse", text)

    def test_switch_does_not_requery_processes(self):
        d = self._dlg()
        with mock.patch(
            "ui.dialogs.profile_settings_dialog.query_status"
        ) as q:
            i18n.set_language("en")
        q.assert_not_called()


class TestUserInputPreserved(_Base):
    def test_fields_preserved(self):
        d = self._dlg()
        d.edit_launcher.setText("steam.exe")
        d.edit_game.setText("game.exe")
        d.edit_extra.setText("anti.exe;voice.exe")
        d.combo_trigger.setCurrentIndex(d.combo_trigger.findData("start"))
        d.cb_exit.setChecked(True)
        d.cb_auto_restore.setChecked(True)
        i18n.set_language("en")
        self.assertEqual(d.edit_launcher.text(), "steam.exe")
        self.assertEqual(d.edit_game.text(), "game.exe")
        self.assertEqual(d.edit_extra.text(), "anti.exe;voice.exe")
        self.assertEqual(d.combo_trigger.currentData(), "start")
        self.assertTrue(d.cb_exit.isChecked())
        self.assertTrue(d.cb_auto_restore.isChecked())


class TestValidation(_Base):
    def test_zh_labels_unchanged(self):
        errs = validate_profile_inputs("a*.exe", "", "", "start")
        self.assertTrue(any("启动器" in e for e in errs))
        errs = validate_profile_inputs("", "", "good.exe;bad?.exe", "start")
        self.assertTrue(any("附加程序" in e for e in errs))
        errs = validate_profile_inputs("game.exe", "", "", "")
        self.assertTrue(any("触发时机" in e for e in errs))

    def test_en_messages_have_no_chinese(self):
        i18n.set_language("en")
        errs = validate_profile_inputs("a*.exe", "b?.exe", "bad?.exe", "")
        self.assertEqual(len(errs), 4)
        for e in errs:
            self.assertFalse(CJK.search(e), e)
        ok, msg = is_valid_process_name("game?.exe")
        self.assertFalse(ok)
        self.assertFalse(CJK.search(msg), msg)

    def test_save_blocked_message_translated(self):
        d = self._dlg()
        i18n.set_language("en")
        d.edit_launcher.setText("a*.exe")
        d._on_ok()
        self.assertIn("Fix the following problems", d.label_advice.text())

    def test_zh_save_blocked_unchanged(self):
        d = self._dlg()
        d.edit_launcher.setText("a*.exe")
        d._on_ok()
        self.assertIn("保存前发现以下问题", d.label_advice.text())
        self.assertIn("启动器", d.label_advice.text())


class TestCoreDataBoundary(_Base):
    def test_friendly_summary_stays_chinese(self):
        """core.proc_query.friendly_summary 的文案属 core 数据，不随界面语言变。"""
        results = [{"name": "game.exe", "status": "running", "running": True,
                    "message": "", "suggestion": ""}]
        d = self._dlg()
        with mock.patch(
            "ui.dialogs.profile_settings_dialog.query_status",
            lambda targets: results,
        ):
            d._refresh_status()
        zh_text = d.label_status.text()
        self.assertTrue(CJK.search(zh_text), "core 状态文案本应为中文")
        i18n.set_language("en")
        self.assertEqual(d.label_status.text(), zh_text)

    def test_all_pset_keys_have_en(self):
        from core.i18n import _STRINGS
        for key, langs in _STRINGS.items():
            if key.startswith("pset."):
                self.assertIn("en", langs, key)


if __name__ == "__main__":
    unittest.main()
