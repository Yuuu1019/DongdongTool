"""
导出向导 ICC 提示接线回归测试 —— 第 32 轮

覆盖：
1. 纯函数 legacy_icc_actions 判定口径（与 validate_settings 同源，不漂移）
2. 含 icc 动作（路径 / restore）时向导显示诚实提示：
   会切换显示器色彩配置、原值自动记录、可配「恢复 ICC 滤镜」还原
3. icc 动作预览行带说明 tooltip
4. 旧 on/off 参数在 UI 侧提前拦截（导出按钮禁用 + 错误提示），
   点击导出不会走到 build_bundle（服务层仍有兜底，双重保险）
5. 无 icc 动作时不显示提示、不影响原有行为
6. 合法 icc 规则可正常走到 build_bundle（mock），完成信息含 ICC 说明
7. 旧参数 + 运行器不支持动作同时存在时两类错误都展示

全程 mock：不真实导出到系统目录、不真实应用 ICC、不弹真实消息框。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from core import runner_export  # noqa: E402
from ui.dialogs import export_script_dialog as export_mod  # noqa: E402
from ui.dialogs.export_script_dialog import (  # noqa: E402
    ICC_EXPORT_NOTICE, ExportScriptDialog,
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


class TestLegacyIccActions(unittest.TestCase):
    """legacy_icc_actions 纯函数判定口径（第 32 轮单一事实来源）"""

    def test_empty(self):
        self.assertEqual(runner_export.legacy_icc_actions(None), [])
        self.assertEqual(runner_export.legacy_icc_actions([]), [])

    def test_ignores_non_icc(self):
        self.assertEqual(
            runner_export.legacy_icc_actions(
                [{"type": "run", "param": "x"}, {"type": "kill", "param": "y"}]
            ),
            [],
        )

    def test_flags_on_off(self):
        for legacy in ("on", "off"):
            actions = [{"type": "icc", "param": legacy}]
            self.assertEqual(
                runner_export.legacy_icc_actions(actions), actions,
                f"{legacy} 应判为旧参数",
            )

    def test_path_restore_dict_not_legacy(self):
        self.assertEqual(
            runner_export.legacy_icc_actions([
                {"type": "icc", "param": r"C:\icc\good.icc"},
                {"type": "icc", "param": "restore"},
                {"type": "icc", "param": {"path": r"C:\icc\good.icc"}},
            ]),
            [],
        )

    def test_mixed_returns_only_legacy_and_skips_junk(self):
        legacy = {"type": "icc", "param": "on"}
        good = {"type": "icc", "param": "restore"}
        other = {"type": "kill", "param": "x"}
        self.assertEqual(
            runner_export.legacy_icc_actions([good, legacy, other, "junk", None]),
            [legacy],
        )


class TestServiceLayerConsistency(unittest.TestCase):
    """UI 与服务层校验同源：validate_settings 仍拦旧参数且文案不变"""

    def test_validate_settings_still_flags_legacy(self):
        for legacy in ("on", "off"):
            errs = runner_export.validate_settings(
                targets=["game.exe"],
                actions=[{"type": "icc", "param": legacy}],
                interval=5, mode=runner_export.MODE_ONCE, log_level="error",
            )
            self.assertTrue(
                any("ICC 滤镜" in e and "开启/关闭" in e for e in errs),
                f"{legacy} 应被拦截",
            )

    def test_validate_settings_allows_path_and_restore(self):
        errs = runner_export.validate_settings(
            targets=["game.exe"],
            actions=[
                {"type": "icc", "param": r"C:\icc\good.icc"},
                {"type": "icc", "param": "restore"},
            ],
            interval=5, mode=runner_export.MODE_ONCE, log_level="error",
        )
        self.assertEqual(errs, [])


class TestExportDialogIccNotice(unittest.TestCase):
    """导出向导 UI 接线（offscreen 实例化 + 逻辑断言）"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def _dlg(self, actions, **kw):
        # patch 掉 Python 环境探测（会起真实子进程），其余全真构造
        with patch.object(ExportScriptDialog, "_detect_python",
                          return_value=(None, None)):
            return ExportScriptDialog(_FakeProfile(actions=actions, **kw))

    def _rows(self, dlg):
        rows = []
        for i in range(dlg.action_layout.count()):
            w = dlg.action_layout.itemAt(i).widget()
            if w is not None:
                rows.append(w)
        return rows

    # ── 诚实提示 ──
    def test_no_icc_no_notice_and_unchanged_behavior(self):
        dlg = self._dlg([{"type": "run", "param": "game.exe"}])
        self.assertTrue(dlg.label_icc_notice.isHidden())
        self.assertEqual(dlg._refresh_state(), [])
        self.assertTrue(dlg.btn_export.isEnabled())

    def test_icc_path_shows_honest_notice(self):
        dlg = self._dlg([
            {"type": "run", "param": "game.exe"},
            {"type": "icc", "param": r"C:\icc\good.icc"},
        ])
        self.assertFalse(dlg.label_icc_notice.isHidden())
        text = dlg.label_icc_notice.text()
        self.assertEqual(text, ICC_EXPORT_NOTICE)
        self.assertIn("ICC 滤镜", text)
        self.assertIn("色彩配置", text)
        self.assertIn("恢复", text)
        # 合法 icc 不拦截导出
        self.assertEqual(dlg._refresh_state(), [])
        self.assertTrue(dlg.btn_export.isEnabled())

    def test_icc_restore_shows_notice(self):
        dlg = self._dlg([{"type": "icc", "param": "restore"}])
        self.assertFalse(dlg.label_icc_notice.isHidden())
        self.assertEqual(dlg._refresh_state(), [])

    def test_icc_row_tooltip_mentions_color_profile(self):
        dlg = self._dlg([
            {"type": "icc", "param": r"C:\icc\good.icc"},
            {"type": "run", "param": "game.exe"},
        ])
        icc_rows = [w for w in self._rows(dlg) if "ICC 滤镜" in w.text()]
        self.assertEqual(len(icc_rows), 1)
        self.assertIn("色彩配置", icc_rows[0].toolTip())
        self.assertIn("恢复", icc_rows[0].toolTip())
        # 非 icc 行不带该 tooltip
        run_rows = [w for w in self._rows(dlg) if "启动程序" in w.text()]
        self.assertEqual(len(run_rows), 1)
        self.assertEqual(run_rows[0].toolTip(), "")

    # ── 旧 on/off 参数 UI 预拦截 ──
    def test_legacy_on_off_blocked_in_ui(self):
        for legacy in ("on", "off"):
            dlg = self._dlg([{"type": "icc", "param": legacy}])
            errors = dlg._refresh_state()
            self.assertTrue(
                any("开启/关闭" in e for e in errors),
                f"{legacy} 应在 UI 侧被拦截",
            )
            self.assertFalse(dlg.btn_export.isEnabled())
            # 提示仍然展示（含 icc 动作），但导出被拦住，不静默成功
            self.assertFalse(dlg.label_icc_notice.isHidden())

    def test_legacy_export_never_reaches_build_bundle(self):
        """点导出也到不了 build_bundle——错误在向导层就拦下"""
        with tempfile.TemporaryDirectory() as d:
            dlg = self._dlg([{"type": "icc", "param": "on"}])
            dlg.edit_dir.setText(d)
            with patch("core.runner_export.build_bundle") as bb:
                dlg._on_export()
            bb.assert_not_called()

    def test_legacy_and_blocked_action_both_reported(self):
        dlg = self._dlg([
            {"type": "resolution", "param": "1920x1080"},
            {"type": "icc", "param": "off"},
        ])
        errors = dlg._refresh_state()
        self.assertTrue(
            any("无法在独立运行器中执行" in e for e in errors),
            "运行器不支持的动作仍要报",
        )
        self.assertTrue(
            any("开启/关闭" in e for e in errors),
            "旧 icc 参数也要报",
        )
        self.assertFalse(dlg.btn_export.isEnabled())

    # ── 合法 icc 正常导出（全 mock，不写任何真实文件）──
    def test_valid_icc_reaches_build_bundle_with_notice(self):
        fake = {"ok": True, "errors": [], "files": ["x.bat"],
                "bat": "x.bat", "dir": "C:/tmp"}
        with tempfile.TemporaryDirectory() as d:
            dlg = self._dlg([
                {"type": "run", "param": "game.exe"},
                {"type": "icc", "param": r"C:\icc\good.icc"},
            ])
            dlg.edit_dir.setText(d)
            with patch("core.runner_export.build_bundle",
                       return_value=fake) as bb, \
                 patch("ui.dialogs.export_script_dialog.notify_info") as info:
                dlg._on_export()
            bb.assert_called_once()
            self.assertEqual(dlg.exported, fake)
            # 导出完成信息含 ICC 诚实说明
            msg = info.call_args[0][1]
            self.assertIn("ICC 滤镜", msg)
            self.assertIn("色彩配置", msg)
            self.assertIn("恢复", msg)

    def test_no_icc_export_message_has_no_icc_note(self):
        fake = {"ok": True, "errors": [], "files": ["x.bat"],
                "bat": "x.bat", "dir": "C:/tmp"}
        with tempfile.TemporaryDirectory() as d:
            dlg = self._dlg([{"type": "run", "param": "game.exe"}])
            dlg.edit_dir.setText(d)
            with patch("core.runner_export.build_bundle",
                       return_value=fake), \
                 patch("ui.dialogs.export_script_dialog.notify_info") as info:
                dlg._on_export()
            msg = info.call_args[0][1]
            self.assertNotIn("ICC 滤镜", msg)


class TestExportDialogReuse(unittest.TestCase):
    """第 36 轮：导出向导复用目录的告知 / 确认 / 运行中拦截。

    旧行为：允许向任意已存在目录导出，只覆盖自身文件清单——旧名启动器、
    跨版本模块等残留没人管，用户可能双击到旧启动器。现在：检测到已有
    bundle 时显著告知 + 导出前确认；监控正在运行（实例锁活 PID）时
    直接拦住并指路 /stop。全程 mock，不写真实导出目录。
    """

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def _dlg(self, actions, **kw):
        with patch.object(ExportScriptDialog, "_detect_python",
                          return_value=(None, None)):
            return ExportScriptDialog(_FakeProfile(actions=actions, **kw))

    def _old_bundle(self, d):
        rule = runner_export.build_rule(
            name="旧监控", targets=["game.exe"], condition="start",
            actions=[{"type": "run", "param": "game.exe"}],
            interval=5, mode=runner_export.MODE_ONCE, log_level="error")
        res = runner_export.build_bundle(d, rule, base_name="old")
        self.assertTrue(res["ok"], res.get("errors"))
        return res

    def test_fresh_dir_no_notice_no_question(self):
        """新目录：无警告、无确认框，行为与以前完全一致"""
        with tempfile.TemporaryDirectory() as d:
            dlg = self._dlg([{"type": "run", "param": "game.exe"}])
            dlg.edit_dir.setText(d)
            self.assertEqual(dlg._refresh_state(), [])
            self.assertTrue(dlg.label_reuse_notice.isHidden())
            self.assertEqual(dlg._reuse_stale, [])
            fake = {"ok": True, "errors": [], "files": ["x.bat"],
                    "bat": "x.bat", "dir": d, "cleaned": []}
            with patch("core.runner_export.build_bundle",
                       return_value=fake) as bb, \
                 patch.object(export_mod.ConfirmDialog, "ask") as q, \
                 patch.object(QMessageBox, "information"):
                dlg._on_export()
            q.assert_not_called()
            bb.assert_called_once()
            self.assertFalse(bb.call_args.kwargs.get("replace_existing", False))

    def test_existing_bundle_notice_and_confirm_flow(self):
        """已有 bundle：警告列出旧文件；否→不导出；是→替换导出并如实报告清理"""
        with tempfile.TemporaryDirectory() as d:
            self._old_bundle(d)
            legacy_bat = os.path.join(d, "old.bat")
            self.assertTrue(os.path.isfile(legacy_bat))

            dlg = self._dlg([{"type": "run", "param": "game.exe"}])
            dlg.edit_dir.setText(d)
            self.assertEqual(dlg._refresh_state(), [])
            self.assertFalse(dlg.label_reuse_notice.isHidden())
            notice = dlg.label_reuse_notice.text()
            self.assertIn("已经有一套导出的监控文件", notice)
            self.assertIn("old.bat", notice)
            self.assertTrue(dlg.btn_export.isEnabled())

            fake = {"ok": True, "errors": [], "files": ["x.bat"],
                    "bat": "x.bat", "dir": d, "cleaned": []}
            # 用户点「否」→ 不导出
            with patch("core.runner_export.build_bundle",
                       return_value=fake) as bb, \
                 patch.object(export_mod.ConfirmDialog, "ask",
                              return_value=False), \
                 patch.object(QMessageBox, "information"):
                dlg._on_export()
            bb.assert_not_called()

            # 用户点「是」→ 带 replace_existing=True 导出，完成信息含清理清单
            with patch("core.runner_export.build_bundle",
                       return_value={**fake,
                                     "cleaned": [legacy_bat]}) as bb, \
                 patch.object(export_mod.ConfirmDialog, "ask",
                              return_value=True), \
                 patch("ui.dialogs.export_script_dialog.notify_info") as info:
                dlg._on_export()
            self.assertTrue(bb.call_args.kwargs.get("replace_existing"))
            msg = info.call_args[0][1]
            self.assertIn("已清理旧文件", msg)
            self.assertIn("old.bat", msg)

    def test_running_bundle_blocks_with_stop_guidance(self):
        """监控正在运行：导出被拦并指路 /stop，点导出也到不了 build_bundle"""
        with tempfile.TemporaryDirectory() as d:
            self._old_bundle(d)
            lock = os.path.join(d, "runner", runner_export.BUNDLE_LOCK_NAME)
            with open(lock, "w") as f:
                f.write("4242")
            dlg = self._dlg([{"type": "run", "param": "game.exe"}])
            dlg.edit_dir.setText(d)
            # _pid_alive 的 patch 要盖住 _refresh_state 与 _on_export 全程
            # （_on_export 开头会再跑一次 _refresh_state 双重校验）
            with patch.object(runner_export, "_pid_alive", return_value=True):
                errors = dlg._refresh_state()
                self.assertTrue(any("/stop" in e for e in errors))
                self.assertFalse(dlg.btn_export.isEnabled())
                with patch("core.runner_export.build_bundle") as bb, \
                     patch.object(export_mod.ConfirmDialog, "ask",
                                  return_value=True), \
                     patch.object(QMessageBox, "information"):
                    dlg._on_export()
                bb.assert_not_called()


if __name__ == "__main__":
    unittest.main()
