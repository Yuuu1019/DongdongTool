"""对话框中英文切换回归 —— 选择性恢复 / 运行中程序扫描。

验证默认中文、切 English 即时重翻、切回中文复原。全程 offscreen + mock：
- SnapshotStore.pending_items → []（不读真实快照、不恢复任何系统设置）
- scan_running_processes → []（不枚举真实进程）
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
import ui.dialogs.recovery_dialog as rec_mod  # noqa: E402
import ui.dialogs.process_scan_dialog as scan_mod  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)


class TestRecoveryDialogI18n(unittest.TestCase):
    def setUp(self):
        reset_for_test()
        set_language("zh")
        self.store = mock.MagicMock()
        self.store.pending_items.return_value = []
        self._p = mock.patch.object(rec_mod, "SnapshotStore", self.store)
        self._p.start()

    def tearDown(self):
        mock.patch.stopall()
        reset_for_test()

    def _dialog(self):
        d = rec_mod.RecoveryDialog()
        self.addCleanup(d.deleteLater)
        return d

    def test_default_chinese(self):
        d = self._dialog()
        self.assertEqual(d.windowTitle(), "恢复系统设置")
        self.assertEqual(d._info.text().split("\n")[0], "检测到上次运行时有未恢复的系统设置")
        self.assertEqual(d.b_sel.text(), "恢复选中项")
        self.assertEqual(d.select_all.text(), "全选")

    def test_switch_to_english(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.windowTitle(), "Restore System Settings")
        self.assertTrue(d._info.text().startswith("Unrestored system settings"))
        self.assertEqual(d.b_sel.text(), "Restore Selected")
        self.assertEqual(d.select_all.text(), "Select All")
        self.assertEqual(d.b_discard.text(), "Discard")

    def test_switch_back(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.b_sel.text(), "Restore Selected")
        set_language("zh")
        self.assertEqual(d.b_sel.text(), "恢复选中项")


class TestProcessScanDialogI18n(unittest.TestCase):
    def setUp(self):
        reset_for_test()
        set_language("zh")
        self._p = mock.patch.object(scan_mod, "scan_running_processes",
                                    return_value=[])
        self._p.start()

    def tearDown(self):
        mock.patch.stopall()
        reset_for_test()

    def _dialog(self):
        d = scan_mod.ProcessScanDialog()
        self.addCleanup(d.deleteLater)
        return d

    def test_default_chinese(self):
        d = self._dialog()
        self.assertEqual(d.windowTitle(), "选择要监控的程序")
        self.assertEqual(d._title_label.text(), "选择要监控的程序")
        self.assertEqual(d.btn_ok.text(), "选这个")
        self.assertIn("搜索程序名", d.search.placeholderText())

    def test_switch_to_english(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.windowTitle(), "Choose a Program to Watch")
        self.assertEqual(d._title_label.text(), "Choose a Program to Watch")
        self.assertEqual(d.btn_ok.text(), "Use This")
        self.assertEqual(d.btn_cancel.text(), "Cancel")
        self.assertIn("Search by name", d.search.placeholderText())

    def test_switch_back(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.btn_ok.text(), "Use This")
        set_language("zh")
        self.assertEqual(d.btn_ok.text(), "选这个")


class TestImportPreviewDialogI18n(unittest.TestCase):
    """导入配置预览：静态文案 + 策略下拉 + 规则卡片状态标签都要能重翻。"""

    PARSED = {
        "meta": {
            "format_version": 1,
            "exported_at": "2026-10-27 10:00",
            "rule_count": 1,
        },
        "rules": [{
            "name": "测试档案",
            "launcher_process": "steam.exe",
            "game_process": "game.exe",
            "extra_processes": "",
            "trigger_mode": "start",
            "actions": [],
        }],
        "errors": [],
        "warnings": [],
    }

    def setUp(self):
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        reset_for_test()

    def _dialog(self):
        import ui.dialogs.import_preview_dialog as imp_mod
        d = imp_mod.ImportPreviewDialog(self.PARSED, [])
        self.addCleanup(d.deleteLater)
        return d

    def test_default_chinese(self):
        d = self._dialog()
        self.assertEqual(d.windowTitle(), "导入自动化配置")
        self.assertEqual(d._title_label.text(), "导入自动化配置")
        self.assertIn("格式版本 1", d._subtitle_label.text())
        self.assertEqual(d._policy_label.text(), "与现有规则重名时：")
        self.assertEqual(d.combo_policy.itemText(0), "自动重命名（安全）")
        self.assertEqual(d.btn_import.text(), "导入")
        self.assertEqual(d.btn_cancel.text(), "取消")
        self.assertIn("新增 1 条", d.label_summary.text())

    def test_switch_to_english(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.windowTitle(), "Import Automation Config")
        self.assertEqual(d._title_label.text(), "Import Automation Config")
        self.assertIn("Format v1", d._subtitle_label.text())
        self.assertEqual(d._policy_label.text(), "When a name already exists:")
        self.assertEqual(d.combo_policy.itemText(0), "Auto-rename (safe)")
        self.assertEqual(d.btn_import.text(), "Import")
        self.assertEqual(d.btn_cancel.text(), "Cancel")
        self.assertIn("1 new", d.label_summary.text())

    def test_card_status_label_translated(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        d = self._dialog()
        set_language("en")
        # _recompute 用 deleteLater 丢掉旧卡片，先把延迟删除跑完再看控件树
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        labels = [w.text() for w in d.findChildren(type(d._title_label))]
        self.assertIn("New", labels, "规则卡片的状态标签应为英文")
        self.assertNotIn("新增", labels, "切英文后不应残留中文状态标签")

    def test_policy_choice_survives_language_switch(self):
        from core import automation_export as export
        d = self._dialog()
        idx = d.combo_policy.findData(export.POLICY_OVERWRITE)
        d.combo_policy.setCurrentIndex(idx)
        self.assertEqual(d.policy, export.POLICY_OVERWRITE)
        set_language("en")
        # 重填下拉后必须仍指向「覆盖同名规则」，不能把用户的选择重置掉
        self.assertEqual(d.combo_policy.currentData(), export.POLICY_OVERWRITE)
        self.assertEqual(d.combo_policy.currentText(), "Overwrite same-name rules")

    def test_switch_back(self):
        d = self._dialog()
        set_language("en")
        self.assertEqual(d.btn_import.text(), "Import")
        set_language("zh")
        self.assertEqual(d.btn_import.text(), "导入")
        self.assertEqual(d.combo_policy.itemText(0), "自动重命名（安全）")


if __name__ == "__main__":
    unittest.main()
