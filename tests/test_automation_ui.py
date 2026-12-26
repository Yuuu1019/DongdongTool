"""
自动化编辑器（动作配置）易用性回归测试 —— 任务 P2

覆盖：
1. 单个动作参数校验 validate_action：缺失 / 格式错误 / 越界 给出小白友好提示
2. 列表级冲突检测 validate_action_list：如「结束本脚本」不在末尾
3. ActionDialog 行为：非法参数被拦截（不 accept），合法参数正常返回；sleep 秒→毫秒换算
4. AutomationPage 易用性入口：上移 / 下移 / 显式删除动作 + 列表级警告刷新

所有真实系统写入路径均未触及（仅内存对象与 Config 临时文件）。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.logger import Logger  # noqa: E402
from core.config import Config  # noqa: E402
from core.profile import ProfileManager  # noqa: E402
from ui.dialogs.action_dialog import (  # noqa: E402
    ActionDialog,
    validate_action,
    validate_action_list,
)


class TestValidateAction(unittest.TestCase):
    """纯函数校验：缺失 / 格式错误 / 越界都有友好提示。"""

    def test_resolution_missing(self):
        ok, msg = validate_action("resolution", "")
        self.assertFalse(ok)
        self.assertIn("分辨率", msg)

    def test_resolution_bad_format(self):
        ok, msg = validate_action("resolution", "1920*1080")
        self.assertFalse(ok)
        self.assertIn("宽x高", msg)

    def test_resolution_non_numeric(self):
        ok, msg = validate_action("resolution", "abcxdef")
        self.assertFalse(ok)
        self.assertIn("数字", msg)

    def test_resolution_fullwidth_x_ok(self):
        ok, msg = validate_action("resolution", "1920×1080")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_resolution_unreasonable(self):
        ok, msg = validate_action("resolution", "0x0")
        self.assertFalse(ok)

    def test_resolution_valid(self):
        ok, msg = validate_action("resolution", "2560x1440")
        self.assertTrue(ok)

    def test_run_missing(self):
        ok, msg = validate_action("run", "")
        self.assertFalse(ok)
        self.assertIn("浏览", msg)

    def test_run_valid(self):
        ok, msg = validate_action("run", "C:/Games/launcher.exe")
        self.assertTrue(ok)

    def test_sleep_missing(self):
        ok, msg = validate_action("sleep", "")
        self.assertFalse(ok)
        self.assertIn("等待时间", msg)

    def test_sleep_non_numeric(self):
        ok, msg = validate_action("sleep", "abc")
        self.assertFalse(ok)
        self.assertIn("数字", msg)

    def test_sleep_negative(self):
        ok, msg = validate_action("sleep", "-1")
        self.assertFalse(ok)
        self.assertIn("负数", msg)

    def test_sleep_too_long(self):
        ok, msg = validate_action("sleep", "7200")  # 2 小时
        self.assertFalse(ok)
        self.assertIn("太长", msg)

    def test_sleep_valid(self):
        ok, msg = validate_action("sleep", "1")
        self.assertTrue(ok)

    def test_openurl_missing(self):
        ok, msg = validate_action("openurl", "")
        self.assertFalse(ok)

    def test_openurl_no_scheme(self):
        ok, msg = validate_action("openurl", "example.com")
        self.assertFalse(ok)
        self.assertIn("http", msg)

    def test_openurl_valid(self):
        ok, msg = validate_action("openurl", "https://www.example.com")
        self.assertTrue(ok)

    def test_kill_missing(self):
        ok, msg = validate_action("kill", "")
        self.assertFalse(ok)

    def test_kill_valid(self):
        ok, msg = validate_action("kill", "notepad")
        self.assertTrue(ok)

    def test_dropdown_valid(self):
        ok, msg = validate_action("monitor", "enable")
        self.assertTrue(ok)
        # ★ ICC 现在是「选文件」语义：需要一个真实存在的 .icc/.icm 路径
        tmp = tempfile.NamedTemporaryFile(suffix=".icc", delete=False)
        tmp.close()
        try:
            ok2, _ = validate_action("icc", tmp.name)
            self.assertTrue(ok2)
        finally:
            os.unlink(tmp.name)
        # 旧布尔语义（on/off）在编辑器侧视为未配置 → 不通过
        self.assertFalse(validate_action("icc", "on")[0])
        self.assertFalse(validate_action("icc", "off")[0])
        # 第 31 轮：「恢复 ICC 滤镜」是合法参数（无文件）
        self.assertTrue(validate_action("icc", "restore")[0])
        # 错误扩展名 / 不存在 → 不通过
        self.assertFalse(validate_action("icc", "C:/x.txt")[0])
        self.assertFalse(validate_action("icc", "C:/nope.icc")[0])

    def test_dropdown_missing(self):
        ok, msg = validate_action("monitor", "")
        self.assertFalse(ok)

    def test_no_param_actions_ok(self):
        self.assertTrue(validate_action("cleanmem", "")[0])
        self.assertTrue(validate_action("exit", "")[0])


class TestValidateActionList(unittest.TestCase):
    """列表级冲突检测。"""

    def test_exit_in_middle_warns(self):
        actions = [{"type": "exit"}, {"type": "sleep", "param": "100"}]
        warns = validate_action_list(actions)
        self.assertEqual(len(warns), 1)
        self.assertIn("最后", warns[0])

    def test_exit_at_end_ok(self):
        actions = [{"type": "sleep", "param": "100"}, {"type": "exit"}]
        self.assertEqual(validate_action_list(actions), [])

    def test_multiple_exits_each_warn(self):
        actions = [
            {"type": "exit"},
            {"type": "exit"},
            {"type": "sleep", "param": "100"},
        ]
        warns = validate_action_list(actions)
        self.assertEqual(len(warns), 2)

    def test_no_conflict(self):
        actions = [{"type": "resolution", "param": "1920x1080"}]
        self.assertEqual(validate_action_list(actions), [])


class _RecWarning:
    """记录 QMessageBox.warning 的调用，不真正弹窗。"""
    calls = []

    @classmethod
    def warning(cls, *args, **kwargs):
        cls.calls.append(args)
        return None


class TestActionDialogBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def test_invalid_resolution_blocked(self):
        _RecWarning.calls.clear()
        dlg = ActionDialog(None)  # 默认类型 resolution，默认 1920x1080
        dlg.edit_res.setText("")  # 清空 → 非法
        with patch(
            "ui.dialogs.action_dialog.notify_warn",
            lambda title, message, duration=None:
            _RecWarning.calls.append((None, title, message)),
        ):
            dlg._on_ok()
        self.assertFalse(hasattr(dlg, "result_action"))
        self.assertTrue(len(_RecWarning.calls) >= 1)
        # 提示是小白友好的（含「分辨率」）
        self.assertIn("分辨率", _RecWarning.calls[0][2])

    def test_valid_resolution_accepted(self):
        dlg = ActionDialog(None)
        dlg.edit_res.setText("2560x1440")
        dlg._on_ok()
        self.assertTrue(hasattr(dlg, "result_action"))
        self.assertEqual(
            dlg.result_action, {"type": "resolution", "param": "2560x1440"}
        )

    def test_sleep_converted_to_ms(self):
        dlg = ActionDialog(None)
        idx = dlg.combo_type.findData("sleep")
        dlg.combo_type.setCurrentIndex(idx)
        dlg._on_type_changed(idx)
        dlg.edit_text.setText("2")  # 2 秒
        dlg._on_ok()
        self.assertEqual(dlg.result_action["type"], "sleep")
        self.assertEqual(dlg.result_action["param"], "2000")  # 秒 → 毫秒

    def test_edit_mode_preserves_value(self):
        dlg = ActionDialog({"type": "kill", "param": "notepad"})
        self.assertEqual(dlg.combo_type.currentData(), "kill")
        self.assertEqual(dlg.edit_text.text(), "notepad")


class TestAutomationPageUsability(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        cfg = Path(self.tmpdir.name) / "config.json"
        Config.init(path_override=cfg)
        Config.set("notify_each_action", False)
        Config.set("notify_on_complete", False)

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def _make_page_with_actions(self, actions):
        ProfileManager.create("测试档案")
        p = ProfileManager.get_current()
        p.actions = list(actions)
        ProfileManager.update(p)
        page = __import__(
            "ui.pages.automation_page", fromlist=["AutomationPage"]
        ).AutomationPage()
        page.refresh_profiles()
        return page

    def test_move_up_changes_order(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "resolution", "param": "1920x1080"},
            {"type": "kill", "param": "notepad"},
        ])
        page.action_list.setCurrentRow(1)  # 选中 resolution
        page._on_move_up()
        got = ProfileManager.get_current().actions
        self.assertEqual(got[0]["type"], "resolution")
        self.assertEqual(got[1]["type"], "sleep")

    def test_move_down_changes_order(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "resolution", "param": "1920x1080"},
            {"type": "kill", "param": "notepad"},
        ])
        page.action_list.setCurrentRow(0)
        page._on_move_down()
        got = ProfileManager.get_current().actions
        self.assertEqual(got[1]["type"], "sleep")
        self.assertEqual(got[0]["type"], "resolution")

    def test_move_up_at_top_noop(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "kill", "param": "notepad"},
        ])
        page.action_list.setCurrentRow(0)
        page._on_move_up()
        got = ProfileManager.get_current().actions
        self.assertEqual(got[0]["type"], "sleep")

    def test_delete_selected_removes_action(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "kill", "param": "notepad"},
        ])
        page.action_list.setCurrentRow(1)

        # 用 fake ConfirmDialog.ask 直接返回 True（确认框已换成自绘外壳）
        class _Yes:
            @staticmethod
            def ask(*a, **k):
                return True

        with patch("ui.pages.automation_page.ConfirmDialog", _Yes):
            page._on_delete_selected()
        got = ProfileManager.get_current().actions
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["type"], "sleep")

    def test_warning_shown_for_exit_not_last(self):
        page = self._make_page_with_actions([
            {"type": "exit"},
            {"type": "sleep", "param": "100"},
        ])
        page.refresh_actions()
        self.assertIn("最后", page.warning_label.text())

    def test_warning_cleared_when_exit_last(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "exit"},
        ])
        page.refresh_actions()
        self.assertEqual(page.warning_label.text(), "")

    def test_quick_delete_still_works(self):
        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
            {"type": "kill", "param": "notepad"},
        ])
        page._quick_delete_action(0)
        got = ProfileManager.get_current().actions
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["type"], "kill")

    def test_export_hint_unsupported_list_matches_capabilities(self):
        """第 36 轮：导出卡「暂不支持独立运行」清单必须与能力矩阵一致。

        曾经把 ICC 写死在清单里，第 31 轮 icc 放行后文案过期=反向不诚实。
        现在文案由 export_unsupported_names() 动态生成，本测试锁死口径：
        icc 不允许再出现，真实不支持的三项必须出现。
        """
        from core import runner_export

        page = self._make_page_with_actions([
            {"type": "sleep", "param": "100"},
        ])
        text = page.label_export_hint.text()
        self.assertNotIn("ICC", text)
        for name in runner_export.export_unsupported_names():
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
