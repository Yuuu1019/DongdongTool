"""全局设置页「启动」卡片（开机自启动 + 启动后自动启用监控）。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)

from core.config import Config  # noqa: E402
from ui.pages import settings_page as mod  # noqa: E402


class SettingsBootBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

        self.autostart = mock.MagicMock()
        self.autostart.is_enabled.return_value = False
        self.autostart.sync.return_value = (True, r'"C:\App\app.exe"')
        self.info = mock.MagicMock()
        self.warn = mock.MagicMock()
        self.logger = mock.MagicMock()

        for p in (
            mock.patch.object(mod, "autostart", self.autostart),
            mock.patch.object(mod, "notify_info", self.info),
            mock.patch.object(mod, "notify_warn", self.warn),
            mock.patch.object(mod, "Logger", self.logger),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(mock.patch.stopall)

        self.page = mod.SettingsPage()
        self.addCleanup(self.page.deleteLater)

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}


class TestBootCardLayout(SettingsBootBase):
    def test_checkboxes_exist(self):
        self.assertFalse(self.page.cb_autostart.isChecked())
        self.assertFalse(self.page.cb_auto_monitor.isChecked())
        self.assertEqual(self.page.cb_autostart.text(), "开机自启动")
        self.assertEqual(self.page.cb_auto_monitor.text(), "启动后自动启用监控")

    def test_load_reads_registry_state(self):
        self.autostart.is_enabled.return_value = True
        page = mod.SettingsPage()
        self.addCleanup(page.deleteLater)
        self.assertTrue(page.cb_autostart.isChecked(),
                        "自启动状态必须以注册表为准")

    def test_load_reads_config_flag(self):
        Config.set("auto_start_monitor", True)
        page = mod.SettingsPage()
        self.addCleanup(page.deleteLater)
        self.assertTrue(page.cb_auto_monitor.isChecked())


class TestAutostartToggle(SettingsBootBase):
    def test_enable_calls_sync(self):
        self.page.cb_autostart.setChecked(True)
        self.autostart.sync.assert_called_once_with(True)
        self.assertTrue(Config.get("autostart"))

    def test_disable_calls_sync(self):
        self.page.cb_autostart.setChecked(True)
        self.page.cb_autostart.setChecked(False)
        self.assertEqual(self.autostart.sync.call_args_list[-1],
                         mock.call(False))
        self.assertFalse(Config.get("autostart"))

    def test_failure_rolls_back_checkbox(self):
        self.autostart.sync.return_value = (False, "拒绝访问")
        self.page.cb_autostart.setChecked(True)
        self.assertFalse(self.page.cb_autostart.isChecked(),
                         "写注册表失败必须把勾选退回去，不能骗用户")
        self.warn.assert_called_once()

    def test_success_notifies(self):
        self.page.cb_autostart.setChecked(True)
        self.info.assert_called_once()
        args = self.info.call_args.args
        self.assertIn("已开启", args[1])


class TestAutoMonitorToggle(SettingsBootBase):
    def test_check_saves_flag(self):
        self.page.cb_auto_monitor.setChecked(True)
        self.assertTrue(Config.get("auto_start_monitor"))

    def test_uncheck_saves_flag(self):
        self.page.cb_auto_monitor.setChecked(True)
        self.page.cb_auto_monitor.setChecked(False)
        self.assertFalse(Config.get("auto_start_monitor"))


class TestRestorePromptOption(SettingsBootBase):
    """「系统恢复」卡：启动时是否提示恢复未还原的系统设置。"""

    def test_default_checked(self):
        self.assertTrue(self.page.cb_restore_prompt.isChecked(),
                        "默认应开启启动恢复提示")

    def test_uncheck_persists_config(self):
        self.page.cb_restore_prompt.setChecked(False)
        self.assertFalse(Config.get("restore_prompt"),
                         "取消勾选必须立刻写进配置，重启才生效")

    def test_load_reads_config(self):
        Config.set("restore_prompt", False)
        page = mod.SettingsPage()
        self.addCleanup(page.deleteLater)
        self.assertFalse(page.cb_restore_prompt.isChecked())

    def test_check_now_without_pending_shows_hint(self):
        from core import snapshot as snap_mod
        with mock.patch.object(snap_mod.SnapshotStore, "has_pending",
                               return_value=False), \
             mock.patch.object(mod, "notify_info") as info:
            self.page._on_check_restore()
        info.assert_called_once()

    def test_english_labels(self):
        from core.i18n import set_language
        try:
            set_language("en")
            self.page._retranslate()
            self.assertEqual(self.page.cb_restore_prompt.text(),
                             "Check and prompt on startup")
            self.assertEqual(self.page._btn_check_restore.text(), "Check now")
            self.assertEqual(self.page._lbl_recovery.text(), "System restore")
        finally:
            set_language("zh")
            self.page._retranslate()


class TestBootI18n(SettingsBootBase):
    def test_english_labels(self):
        from core.i18n import set_language
        try:
            set_language("en")
            self.page._retranslate()
            self.assertEqual(self.page.cb_autostart.text(), "Start with Windows")
            self.assertEqual(self.page.cb_auto_monitor.text(),
                             "Enable monitoring on startup")
        finally:
            set_language("zh")
            self.page._retranslate()

    def test_chinese_labels_restored(self):
        self.assertEqual(self.page.cb_autostart.text(), "开机自启动")


class TestPrivilegeRow(SettingsBootBase):
    """「当前权限」显示 + 以管理员重启按钮。"""

    def test_admin_hides_relaunch_button(self):
        with mock.patch.object(mod.elevate, "is_admin", return_value=True):
            page = mod.SettingsPage()
            self.addCleanup(page.deleteLater)
            page._refresh_privilege()
            self.assertEqual(page._lbl_priv.text(), "当前权限：管理员")
            self.assertTrue(page._btn_elevate.isHidden())

    def test_user_shows_relaunch_button(self):
        with mock.patch.object(mod.elevate, "is_admin", return_value=False):
            page = mod.SettingsPage()
            self.addCleanup(page.deleteLater)
            page._refresh_privilege()
            self.assertEqual(page._lbl_priv.text(), "当前权限：普通用户")
            self.assertFalse(page._btn_elevate.isHidden())

    def test_relaunch_success_quits(self):
        with mock.patch.object(mod.elevate, "relaunch_as_admin",
                               return_value=True) as relaunch, \
                mock.patch.object(mod.QApplication, "quit") as quit_mock:
            self.page._on_relaunch_admin()
        relaunch.assert_called_once()
        quit_mock.assert_called_once()

    def test_relaunch_cancel_warns(self):
        with mock.patch.object(mod.elevate, "relaunch_as_admin",
                               return_value=False), \
                mock.patch.object(mod, "notify_warn") as warn:
            self.page._on_relaunch_admin()
        warn.assert_called_once()

    def test_english_labels(self):
        from core.i18n import set_language
        try:
            set_language("en")
            with mock.patch.object(mod.elevate, "is_admin", return_value=False):
                self.page._retranslate()
            self.assertEqual(self.page._btn_elevate.text(),
                             "Restart as administrator")
            self.assertEqual(self.page._lbl_priv.text(),
                             "Privileges: standard user")
        finally:
            set_language("zh")
            self.page._retranslate()
