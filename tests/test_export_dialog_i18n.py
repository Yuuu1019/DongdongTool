"""
导出自动化脚本向导 · 中英文切换回归测试（第 47 轮）

覆盖：
1. 默认中文：窗口标题 / 副标题 / 分区标题 / 模式单选 / 日志级别 / 按钮 / 占位符
2. 切到英文后静态文案即时重翻（含分区标题、动作预览、条件摘要、错误提示）
3. 切回中文复原
4. 重翻不丢用户状态：导出目录、文件名、扫描间隔、运行方式、已选日志级别
5. 英文态下新建向导，直接就是英文
6. 复用已有 bundle 的告警在英文态是英文
7. 中文常量 ICC_EXPORT_NOTICE / ICC_ROW_TOOLTIP 与 i18n zh 文案逐字一致（防漂移）

全部 offscreen + 全 mock：不探测真实 Python（打桩 _detect_python）、
不写真实导出目录、不写 Config（不调用 _on_export 成功路径）。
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

from core import i18n, runner_export  # noqa: E402
from ui.dialogs.export_script_dialog import (  # noqa: E402
    ICC_EXPORT_NOTICE, ICC_ROW_TOOLTIP, ExportScriptDialog,
)


class _FakeProfile:
    """只带导出向导会读到的属性，不触真实档案存储。"""

    def __init__(self, name="测试档案", trigger_mode="start",
                 launcher_process="game.exe", game_process="",
                 extra_processes="", actions=None):
        self.name = name
        self.trigger_mode = trigger_mode
        self.launcher_process = launcher_process
        self.game_process = game_process
        self.extra_processes = extra_processes
        self.actions = actions or []


class TestExportDialogI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        i18n.reset_for_test()
        # 打桩 Python 探测：不跑子进程、结果确定（未检测到）
        patcher = patch.object(
            ExportScriptDialog, "_detect_python",
            staticmethod(lambda: (None, None)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(i18n.reset_for_test)

    def _dlg(self, actions=None, **kwargs):
        profile = _FakeProfile(actions=actions if actions is not None
                               else [{"type": "run", "param": "game.exe"}],
                               **kwargs)
        return ExportScriptDialog(profile)

    # ── 默认中文 ──
    def test_zh_defaults(self):
        dlg = self._dlg()
        self.assertEqual(dlg.windowTitle(), "导出自动化脚本")
        self.assertEqual(dlg._title_label.text(), "导出自动化脚本")
        self.assertIn("双击即可运行", dlg._subtitle_label.text())
        self.assertEqual(
            [label.text() for label, _key in dlg._section_labels],
            ["Python 运行环境（必装）", "运行目标", "扫描间隔",
             "运行方式", "日志", "将执行的动作", "导出文件"],
        )
        self.assertEqual(dlg.radio_once.text(), "执行一次后退出")
        self.assertEqual(dlg.radio_tray.text(), "持续监控，驻留托盘")
        self.assertEqual(
            [dlg.combo_log.itemText(i) for i in range(dlg.combo_log.count())],
            ["只记录错误（推荐）", "完整运行日志", "不记录"],
        )
        self.assertEqual(dlg.btn_export.text(), "导出")
        self.assertEqual(dlg.btn_cancel.text(), "取消")
        self.assertIn("不用写扩展名", dlg.edit_name.placeholderText())
        self.assertEqual(dlg.spin_interval.suffix(), " 秒")
        self.assertIn("目标程序启动时触发", dlg.label_summary.text())
        # Python 未检测到 → 中文缺失提示 + 中文安装按钮
        self.assertIn("未检测到 Python", dlg.label_env.text())
        self.assertIn("一键安装", dlg.btn_install_python.text())

    # ── 切英文 ──
    def test_switch_to_en_retranslates(self):
        dlg = self._dlg()
        self.assertTrue(i18n.set_language("en"))
        self.assertEqual(dlg.windowTitle(), "Export Automation Script")
        self.assertEqual(dlg._title_label.text(), "Export Automation Script")
        self.assertIn("Double-click", dlg._subtitle_label.text())
        self.assertEqual(
            [label.text() for label, _key in dlg._section_labels],
            ["Python runtime (required)", "Target", "Scan interval",
             "Run mode", "Logging", "Actions to run", "Export files"],
        )
        self.assertEqual(dlg.radio_once.text(), "Run once, then exit")
        self.assertEqual(dlg.radio_loop.text(), "Keep monitoring, no tray icon")
        self.assertEqual(dlg.radio_tray.text(), "Keep monitoring in the tray")
        self.assertEqual(
            [dlg.combo_log.itemText(i) for i in range(dlg.combo_log.count())],
            ["Errors only (recommended)", "Full run log", "Off"],
        )
        self.assertEqual(dlg.btn_export.text(), "Export")
        self.assertEqual(dlg.btn_cancel.text(), "Cancel")
        self.assertEqual(dlg.btn_browse.text(), "Browse…")
        self.assertIn("no extension", dlg.edit_name.placeholderText())
        self.assertEqual(dlg.spin_interval.suffix(), " s")
        self.assertIn("Triggered when the target starts", dlg.label_summary.text())
        self.assertIn("Bundle:", dlg.label_summary.text())
        self.assertIn("No Python runtime found", dlg.label_env.text())
        self.assertIn("Install Python", dlg.btn_install_python.text())
        # 分区注释类 Hint 也换语言
        self.assertIn("polling interval", dlg._interval_hint.text())
        self.assertIn("tray menu", dlg._mode_hint.text())
        self.assertIn("runner\\logs", dlg._log_hint.text())
        self.assertIn("Python runtime", dlg._env_hint.text())

    def test_switch_back_to_zh_restores(self):
        dlg = self._dlg([{"type": "run", "param": "game.exe"},
                         {"type": "icc", "param": r"C:\icc\good.icc"}])
        i18n.set_language("en")
        self.assertIn('"ICC Filter"', dlg.label_icc_notice.text())
        i18n.set_language("zh")
        self.assertEqual(dlg.windowTitle(), "导出自动化脚本")
        self.assertEqual(dlg.label_icc_notice.text(), ICC_EXPORT_NOTICE)
        self.assertEqual(dlg.btn_export.text(), "导出")
        self.assertEqual(dlg.spin_interval.suffix(), " 秒")

    # ── 重翻不丢用户状态 ──
    def test_user_state_preserved_across_switch(self):
        dlg = self._dlg()
        with tempfile.TemporaryDirectory() as d:
            dlg.edit_dir.setText(d)
            dlg.edit_name.setText("我的监控")
            dlg.spin_interval.setValue(9)
            dlg.radio_once.setChecked(True)
            dlg.combo_log.setCurrentIndex(dlg.combo_log.findData("full"))

            i18n.set_language("en")

            self.assertEqual(dlg.edit_dir.text(), d)
            self.assertEqual(dlg.edit_name.text(), "我的监控")
            self.assertEqual(dlg.spin_interval.value(), 9)
            self.assertTrue(dlg.radio_once.isChecked())
            # 已选日志级别按 data 保留（不是按下标）
            self.assertEqual(dlg.combo_log.currentData(), "full")
            self.assertEqual(dlg.combo_log.currentText(), "Full run log")
            self.assertEqual(dlg.current_mode(), runner_export.MODE_ONCE)

    def test_log_level_preserved_when_off_selected(self):
        dlg = self._dlg()
        dlg.combo_log.setCurrentIndex(dlg.combo_log.findData("off"))
        i18n.set_language("en")
        self.assertEqual(dlg.combo_log.currentData(), "off")
        self.assertEqual(dlg.combo_log.currentText(), "Off")

    # ── 英文态下新建 ──
    def test_built_in_en_is_english(self):
        i18n.set_language("en")
        dlg = self._dlg()
        self.assertEqual(dlg.windowTitle(), "Export Automation Script")
        self.assertEqual(dlg.btn_export.text(), "Export")
        self.assertEqual(dlg._section_labels[0][0].text(), "Python runtime (required)")

    # ── 错误提示也本地化 ──
    def test_errors_localized(self):
        dlg = self._dlg(trigger_mode="manual", launcher_process="", actions=[])
        zh_errors = dlg._refresh_state()
        self.assertTrue(any("仅手动" in e for e in zh_errors))
        self.assertTrue(any("没有选择监控目标" in e for e in zh_errors))
        self.assertTrue(any("还没有动作" in e for e in zh_errors))

        i18n.set_language("en")
        en_errors = dlg._refresh_state()
        self.assertTrue(any('"manual only"' in e for e in en_errors))
        self.assertTrue(any("no monitored target program" in e for e in en_errors))
        self.assertTrue(any("has no actions yet" in e for e in en_errors))
        self.assertFalse(dlg.btn_export.isEnabled())

    def test_action_blocked_error_localized(self):
        dlg = self._dlg([{"type": "resolution", "param": "1920x1080"}])
        zh_errors = dlg._refresh_state()
        self.assertTrue(any("无法在独立运行器中执行" in e for e in zh_errors))
        i18n.set_language("en")
        en_errors = dlg._refresh_state()
        self.assertTrue(any("cannot run in the standalone runner" in e
                            for e in en_errors))

    # ── 动作预览 tooltip ──
    def test_icc_row_tooltip_localized(self):
        dlg = self._dlg([{"type": "run", "param": "game.exe"},
                         {"type": "icc", "param": r"C:\icc\good.icc"}])
        labels = [dlg.action_layout.itemAt(i).widget()
                  for i in range(dlg.action_layout.count())]
        icc_row = labels[-1]
        self.assertEqual(icc_row.toolTip(), ICC_ROW_TOOLTIP)
        i18n.set_language("en")
        labels = [dlg.action_layout.itemAt(i).widget()
                  for i in range(dlg.action_layout.count())]
        self.assertIn("colour profile", labels[-1].toolTip())

    # ── 复用已有 bundle 的告警 ──
    def test_reuse_notice_localized(self):
        with tempfile.TemporaryDirectory() as d:
            rule = runner_export.build_rule(
                name="旧监控", targets=["game.exe"], condition="start",
                actions=[{"type": "run", "param": "game.exe"}],
                interval=5, mode=runner_export.MODE_ONCE, log_level="error")
            self.assertTrue(runner_export.build_bundle(d, rule, base_name="old")["ok"])

            dlg = self._dlg()
            dlg.edit_dir.setText(d)
            self.assertEqual(dlg._refresh_state(), [])
            self.assertFalse(dlg.label_reuse_notice.isHidden())
            self.assertIn("已经有一套导出的监控文件", dlg.label_reuse_notice.text())

            i18n.set_language("en")
            self.assertEqual(dlg._refresh_state(), [])
            notice = dlg.label_reuse_notice.text()
            self.assertIn("already contains a set of exported monitoring files", notice)
            self.assertIn("cleaned up", notice)

    # ── 中文常量与 i18n zh 逐字一致（防漂移） ──
    def test_chinese_constants_match_i18n(self):
        self.assertEqual(ICC_EXPORT_NOTICE, i18n._("exp.icc_notice"))
        self.assertEqual(ICC_ROW_TOOLTIP, i18n._("exp.icc_tooltip"))

    # ── 重翻不重复订阅（同实例只挂一次） ──
    def test_retranslate_is_idempotent(self):
        dlg = self._dlg()
        i18n.set_language("en")
        dlg._retranslate()
        dlg._retranslate()
        self.assertEqual(dlg.btn_export.text(), "Export")
        self.assertEqual(len(dlg._section_labels), 7)


if __name__ == "__main__":
    unittest.main()
