"""
添加 / 编辑动作对话框 i18n 回归测试 —— 第 48 轮

覆盖：
1. zh 默认态：标题 / 标签 / 按钮 / 「自定义」项与原文一致
2. 切 en：静态文案全部换语言（新建 + 已打开的对话框）
3. 各动作类型的说明文字（ACTION_HELP）、占位符随语言切换
4. 切语言不重置用户输入（路径 / 秒数 / 分辨率）
5. ICC 下拉项重翻后按 data 保留选中；restore 说明文字同步换语言
6. validate_action / validate_action_list 的提示随语言切换，占位符正确替换
7. 双轨锁死：ACTION_HELP / DROPDOWN_OPTIONS 的 zh 与 i18n 键逐字一致
8. 边界：动作类型名/hint 自第 49 轮起跟随语言（zh 与 ACTION_TYPES 逐字一致）

所有用例 offscreen + 全 mock，不碰文件库、不弹真实对话框、不改任何系统设置。
"""

import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import i18n  # noqa: E402
from core.i18n import _STRINGS, _  # noqa: E402
from core.logger import Logger  # noqa: E402
from core.profile import ACTION_TYPES  # noqa: E402
from ui.dialogs.action_dialog import (  # noqa: E402
    ACTION_HELP, DROPDOWN_LABEL_KEYS, DROPDOWN_OPTIONS, RESOLUTION_PRESETS,
    ActionDialog, validate_action, validate_action_list,
)

CJK = re.compile(r"[\u4e00-\u9fff]")


class _RecWarning:
    """记录 QMessageBox.warning 调用，不真正弹窗。"""

    calls = []

    @classmethod
    def warning(cls, *args, **kwargs):
        cls.calls.append(args)
        return None


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        i18n.reset_for_test()
        self.addCleanup(i18n.reset_for_test)

    def _select(self, dlg, action_type):
        idx = dlg.combo_type.findData(action_type)
        self.assertGreaterEqual(idx, 0, f"未知动作类型 {action_type}")
        dlg.combo_type.setCurrentIndex(idx)
        dlg._on_type_changed(idx)
        return dlg


class TestStaticTexts(_Base):
    def test_zh_defaults(self):
        dlg = ActionDialog(None)
        self.assertEqual(dlg.windowTitle(), "添加动作")
        self.assertEqual(dlg.title_label.text(), "添加动作")
        self.assertEqual(dlg.lbl_type.text(), "动作类型")
        self.assertEqual(dlg.lbl_param.text(), "参数")
        self.assertEqual(dlg.btn_cancel.text(), "取消")
        self.assertEqual(dlg.btn_ok.text(), "确定")
        self.assertEqual(dlg.btn_browse.text(), "浏览…")
        self.assertEqual(dlg.btn_icc_browse.text(), "浏览…")
        # 分辨率下拉的「自定义」项（其余项是数据，不翻译）
        custom = dlg.combo_res.findData("__custom__")
        self.assertGreaterEqual(custom, 0)
        self.assertEqual(dlg.combo_res.itemText(custom), "自定义")

    def test_edit_mode_title(self):
        dlg = ActionDialog({"type": "sleep", "param": "1000"})
        self.assertEqual(dlg.windowTitle(), "编辑动作")
        self.assertEqual(dlg.title_label.text(), "编辑动作")

    def test_switch_to_en_updates_open_dialog(self):
        dlg = ActionDialog(None)
        i18n.set_language("en")
        self.assertEqual(dlg.windowTitle(), "Add Action")
        self.assertEqual(dlg.title_label.text(), "Add Action")
        self.assertEqual(dlg.lbl_type.text(), "Action type")
        self.assertEqual(dlg.lbl_param.text(), "Parameter")
        self.assertEqual(dlg.btn_cancel.text(), "Cancel")
        self.assertEqual(dlg.btn_ok.text(), "OK")
        self.assertEqual(dlg.btn_browse.text(), "Browse…")
        custom = dlg.combo_res.findData("__custom__")
        self.assertEqual(dlg.combo_res.itemText(custom), "Custom")

    def test_dialog_created_after_switch_is_en(self):
        i18n.set_language("en")
        dlg = ActionDialog({"type": "kill", "param": "notepad"})
        self.assertEqual(dlg.windowTitle(), "Edit Action")
        self.assertEqual(dlg.btn_cancel.text(), "Cancel")

    def test_round_trip_back_to_zh(self):
        dlg = ActionDialog(None)
        i18n.set_language("en")
        i18n.set_language("zh")
        self.assertEqual(dlg.title_label.text(), "添加动作")
        self.assertEqual(dlg.btn_ok.text(), "确定")


class TestDescAndPlaceholders(_Base):
    def test_desc_help_switches_language(self):
        dlg = ActionDialog(None)
        self._select(dlg, "resolution")
        self.assertEqual(dlg.desc_label.text(), ACTION_HELP["resolution"])
        i18n.set_language("en")
        self.assertEqual(dlg.desc_label.text(), _STRINGS["act.help.resolution"]["en"])
        self.assertFalse(CJK.search(dlg.desc_label.text()))

    def test_every_type_desc_translated(self):
        i18n.set_language("en")
        dlg = ActionDialog(None)
        for t in ACTION_HELP:
            self._select(dlg, t)
            self.assertTrue(dlg.desc_label.text(), f"{t} 说明为空")
            self.assertFalse(
                CJK.search(dlg.desc_label.text()), f"{t} 说明仍有中文"
            )

    def test_placeholders_switch_language(self):
        i18n.set_language("en")
        dlg = ActionDialog(None)
        self._select(dlg, "run")
        self.assertIn("Browse", dlg.edit_file.placeholderText())
        self._select(dlg, "sleep")
        self.assertEqual(dlg.edit_text.placeholderText(), "Seconds, e.g. 1")
        self._select(dlg, "kill")
        self.assertIn("notepad", dlg.edit_text.placeholderText())
        self._select(dlg, "resolution")
        self.assertEqual(dlg.edit_res.placeholderText(), "WxH")
        self._select(dlg, "icc")
        self.assertIn("Browse", dlg.edit_icc.placeholderText())

    def test_all_types_switch_without_error(self):
        """英文态逐个切换全部动作类型（防 `_` 被遮蔽类崩溃）。"""
        i18n.set_language("en")
        dlg = ActionDialog(None)
        for t in ACTION_TYPES:
            idx = dlg.combo_type.findData(t["type"])
            dlg.combo_type.setCurrentIndex(idx)   # 走信号 → _on_type_changed
            self.assertEqual(dlg.combo_type.currentData(), t["type"])


class TestPreservesUserInput(_Base):
    def test_run_path_preserved(self):
        dlg = ActionDialog(None)
        self._select(dlg, "run")
        dlg.edit_file.setText(r"C:\Games\launcher.exe")
        i18n.set_language("en")
        self.assertEqual(dlg.edit_file.text(), r"C:\Games\launcher.exe")

    def test_sleep_value_preserved(self):
        dlg = ActionDialog(None)
        self._select(dlg, "sleep")
        dlg.edit_text.setText("2.5")
        i18n.set_language("en")
        self.assertEqual(dlg.edit_text.text(), "2.5")
        self.assertEqual(dlg._collect_param("sleep"), "2.5")

    def test_resolution_value_preserved(self):
        dlg = ActionDialog(None)
        self._select(dlg, "resolution")
        self.assertEqual(dlg.edit_res.text(), "1920x1080")   # 默认值
        i18n.set_language("en")
        self.assertEqual(dlg.edit_res.text(), "1920x1080")
        self.assertTrue(dlg.edit_res.isReadOnly())

    def test_dropdown_choice_preserved(self):
        dlg = ActionDialog(None)
        self._select(dlg, "monitor")
        di = dlg.combo_param.findData("disable")
        dlg.combo_param.setCurrentIndex(di)
        self.assertEqual(dlg._collect_param("monitor"), "disable")
        i18n.set_language("en")
        self.assertEqual(dlg._collect_param("monitor"), "disable")
        self.assertEqual(dlg.combo_param.currentText(), "Disable")


class TestIccCombo(_Base):
    def _dlg(self):
        dlg = ActionDialog(None)
        self._select(dlg, "icc")
        return dlg

    def test_items_translated(self):
        dlg = self._dlg()
        texts = [dlg.combo_icc.itemText(i) for i in range(dlg.combo_icc.count())]
        self.assertIn("（请选择 ICC 文件）", texts)
        self.assertIn("＋ 浏览其它文件…", texts)
        i18n.set_language("en")
        texts = [dlg.combo_icc.itemText(i) for i in range(dlg.combo_icc.count())]
        self.assertIn("(Select an ICC file)", texts)
        self.assertIn("+ Browse other files…", texts)
        self.assertIn(
            "Restore ICC filter (revert to the previous color setup)", texts
        )
        for t in texts:
            self.assertFalse(CJK.search(t), f"ICC 下拉项仍有中文：{t}")

    def test_selection_preserved_by_data(self):
        dlg = self._dlg()
        ri = dlg.combo_icc.findData("restore")
        dlg.combo_icc.setCurrentIndex(ri)
        i18n.set_language("en")
        self.assertEqual(dlg.combo_icc.currentData(), "restore")
        self.assertEqual(dlg._collect_param("icc"), "restore")

    def test_restore_text_switches_language(self):
        dlg = self._dlg()
        dlg.combo_icc.setCurrentIndex(dlg.combo_icc.findData("restore"))
        self.assertIn("恢复原来的 ICC", dlg.edit_icc.text())
        i18n.set_language("en")
        self.assertIn("previous ICC", dlg.edit_icc.text())

    def test_library_path_preserved(self):
        dlg = self._dlg()
        with patch("ui.dialogs.action_dialog.icc_library.list_icc",
                   return_value=[r"C:\lib\good.icc"]):
            dlg._populate_icc_combo()
        di = dlg.combo_icc.findData(r"C:\lib\good.icc")
        dlg.combo_icc.setCurrentIndex(di)
        i18n.set_language("en")
        self.assertEqual(dlg._collect_param("icc"), r"C:\lib\good.icc")


class TestValidationMessages(_Base):
    def test_zh_messages_unchanged(self):
        ok, msg = validate_action("resolution", "")
        self.assertFalse(ok)
        self.assertIn("分辨率", msg)
        ok, msg = validate_action("icc", "C:/x.txt")
        self.assertIn("格式", msg)
        ok, msg = validate_action("icc", "C:/nope.icc")
        self.assertIn("找不到", msg)

    def test_en_messages_have_no_chinese(self):
        i18n.set_language("en")
        cases = [
            ("resolution", ""),
            ("resolution", "abc"),
            ("resolution", "0x0"),
            ("monitor", "on"),
            ("run", ""),
            ("sleep", ""),
            ("sleep", "x"),
            ("sleep", "-1"),
            ("sleep", "99999"),
            ("openurl", ""),
            ("openurl", "www.example.com"),
            ("kill", ""),
            ("icc", ""),
            ("icc", "C:/x.txt"),
            ("icc", "C:/nope.icc"),
            ("weird", ""),
        ]
        for action_type, param in cases:
            ok, msg = validate_action(action_type, param)
            self.assertFalse(ok, f"{action_type}/{param} 应校验失败")
            self.assertFalse(
                CJK.search(msg), f"{action_type}/{param} 英文态仍有中文：{msg}"
            )

    def test_format_placeholder_substituted(self):
        ok, msg = validate_action("resolution", "1234")
        self.assertIn("1234", msg)
        i18n.set_language("en")
        ok, msg = validate_action("resolution", "1234")
        self.assertIn("1234", msg)
        ok, msg = validate_action("icc", r"C:\missing.icc")
        self.assertIn(r"C:\missing.icc", msg)

    def test_list_warning_switches_language(self):
        actions = [{"type": "exit", "param": ""},
                   {"type": "sleep", "param": "1000"}]
        warnings = validate_action_list(actions)
        self.assertEqual(len(warnings), 1)
        self.assertIn("结束本脚本", warnings[0])
        i18n.set_language("en")
        warnings = validate_action_list(actions)
        self.assertIn("End Script", warnings[0])
        self.assertFalse(CJK.search(warnings[0]))

    def test_ok_warning_uses_translated_title(self):
        _RecWarning.calls.clear()
        i18n.set_language("en")
        dlg = ActionDialog(None)
        self._select(dlg, "resolution")
        dlg.edit_res.setText("")
        dlg.edit_res.setReadOnly(False)
        with patch(
            "ui.dialogs.action_dialog.notify_warn",
            lambda title, message, duration=None:
            _RecWarning.calls.append((None, title, message)),
        ):
            dlg._on_ok()
        self.assertFalse(hasattr(dlg, "result_action"))
        self.assertTrue(_RecWarning.calls)
        title, body = _RecWarning.calls[0][1], _RecWarning.calls[0][2]
        self.assertEqual(title, "Almost there")
        self.assertFalse(CJK.search(body))


class TestDriftLocks(_Base):
    def test_action_help_matches_i18n_zh(self):
        for t, text in ACTION_HELP.items():
            self.assertEqual(text, _STRINGS[f"act.help.{t}"]["zh"], t)

    def test_dropdown_labels_match_i18n_zh(self):
        for action_type, options in DROPDOWN_OPTIONS.items():
            for label, value in options:
                key = DROPDOWN_LABEL_KEYS[action_type][value]
                self.assertEqual(label, _STRINGS[key]["zh"], value)

    def test_all_act_keys_have_en(self):
        for key, langs in _STRINGS.items():
            if key.startswith("act."):
                self.assertIn("en", langs, key)
                self.assertFalse(CJK.search(langs["en"]), key)


class TestCoreDataBoundary(_Base):
    def test_action_type_names_follow_language(self):
        """第 49 轮起：类型名与 hint 也走 i18n（act.type.<t>.name/.hint）。

        旧版此处断言「英文态仍是中文」——那是第 48 轮的过渡边界。改成断言
        「跟随语言」，同时反向锁死 zh 与 ACTION_TYPES 原值逐字一致。
        """
        dlg = ActionDialog(None)
        for t in ACTION_TYPES:
            idx = dlg.combo_type.findData(t["type"])
            self.assertEqual(dlg.combo_type.itemText(idx), t["name"])

        i18n.set_language("en")
        for t in ACTION_TYPES:
            idx = dlg.combo_type.findData(t["type"])
            text = dlg.combo_type.itemText(idx)
            self.assertFalse(CJK.search(text), f"{t['type']} 仍是中文：{text}")
            self.assertNotEqual(text, t["name"])
        self._select(dlg, "resolution")
        self.assertFalse(CJK.search(dlg.hint_label.text()), dlg.hint_label.text())

    def test_language_neutral_core_data_unchanged(self):
        """真正的 core 数据边界：与语言无关的返回值不受切换影响。"""
        from core.profile import get_action_display_param
        i18n.set_language("en")
        self.assertEqual(
            get_action_display_param({"type": "run", "param": r"C:\x\game.exe"}),
            "game.exe",
        )
        self.assertEqual(
            get_action_display_param({"type": "cleanmem", "param": ""}), "—"
        )


if __name__ == "__main__":
    unittest.main()
