"""
导出向导「记住上次导出目录」回归测试 —— 第 38 轮

覆盖：
1. _default_dir 优先用 Config 里上次成功导出的目录（目录仍存在）
2. 上次目录已被删除/卸载（U 盘拔出等）→ 回落桌面/家目录，不留失效路径
3. 配置里是空串 / None / 非字符串（损坏配置）→ 回落，不炸
4. 对话框打开时「导出位置」直接填上次目录（用户可见行为）
5. 「浏览…」起始目录：当前填写的是有效目录就用它；失效则回落默认
6. 浏览选中新目录后回填输入框；用户取消则原样不动
7. 导出成功后记住目录（Config.set + Config.save 各调用一次）
8. 导出失败（build_bundle 不 ok）不记住，不污染「上次导出目录」
9. 有错误被拦下（点导出直接返回）不记住，也到不了 build_bundle
10. 跨对话框实例：第二次打开直接定位上次导出目录（真实用户路径）
11. Config 键名常量稳定（改键名会让老用户的记忆静默失效）

全程 mock：Config 整体替换（假实现记录调用）、QFileDialog 不弹
真实对话框、build_bundle 不写真实文件、消息框不弹、Python 环境
探测不起真实子进程。不触碰真实导出目录与真实配置。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from ui.dialogs.export_script_dialog import (  # noqa: E402
    LAST_EXPORT_DIR_KEY, ExportScriptDialog,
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


class _FakeConfig:
    """假 Config：get 可按 key 定制，set/save 记录调用供断言。"""

    def __init__(self, values=None):
        self._values = dict(values or {})
        self.set_calls = []
        self.save_calls = 0

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self.set_calls.append((key, value))
        self._values[key] = value

    def save(self):
        self.save_calls += 1


def _fallback_dir():
    """与 _default_dir 一致的回落期望：桌面存在用桌面，否则家目录。"""
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    return desktop if os.path.isdir(desktop) else os.path.expanduser("~")


class TestLastExportDirMemory(unittest.TestCase):
    """第 38 轮：导出向导记住上次成功导出的目录。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def _dlg(self, cfg=None, **kw):
        """构造向导。patch 用 enterContext 注册，存活整个测试用例——
        导出路径里的 Config 记忆也必须落在假 Config 上。"""
        cfg = cfg if cfg is not None else _FakeConfig()
        self.enterContext(patch.object(
            ExportScriptDialog, "_detect_python", return_value=(None, None)))
        self.enterContext(patch("ui.dialogs.export_script_dialog.Config", cfg))
        dlg = ExportScriptDialog(
            _FakeProfile(actions=[{"type": "run", "param": "game.exe"}], **kw)
        )
        dlg._fake_cfg = cfg  # 供断言引用
        return dlg

    # ── 默认目录 ──
    def test_default_dir_uses_last_export_when_exists(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _FakeConfig({LAST_EXPORT_DIR_KEY: d})
            dlg = self._dlg(cfg)
            self.assertEqual(dlg._default_dir(), d)
            self.assertEqual(dlg.edit_dir.text(), d)

    def test_default_dir_falls_back_when_last_dir_gone(self):
        with tempfile.TemporaryDirectory() as d:
            gone = os.path.join(d, "已被删除的导出目录")
            cfg = _FakeConfig({LAST_EXPORT_DIR_KEY: gone})
            dlg = self._dlg(cfg)
            self.assertNotEqual(dlg._default_dir(), gone)
            self.assertEqual(dlg._default_dir(), _fallback_dir())
            self.assertEqual(dlg.edit_dir.text(), _fallback_dir())

    def test_default_dir_ignores_non_string_values(self):
        for junk in (None, 123, [], {"path": "x"}):
            cfg = _FakeConfig({LAST_EXPORT_DIR_KEY: junk})
            dlg = self._dlg(cfg)
            self.assertEqual(dlg._default_dir(), _fallback_dir(),
                             f"损坏配置值 {junk!r} 应回落")

    def test_default_dir_falls_back_when_unset(self):
        dlg = self._dlg(_FakeConfig())
        self.assertEqual(dlg._default_dir(), _fallback_dir())
        self.assertEqual(dlg.edit_dir.text(), _fallback_dir())

    # ── 浏览按钮 ──
    def test_browse_starts_at_current_valid_dir(self):
        with tempfile.TemporaryDirectory() as d1, \
                tempfile.TemporaryDirectory() as d2:
            dlg = self._dlg()
            dlg.edit_dir.setText(d1)
            with patch.object(QFileDialog, "getExistingDirectory",
                              return_value=d2) as fd:
                dlg._on_browse()
            fd.assert_called_once()
            self.assertEqual(fd.call_args[0][2], d1)
            self.assertEqual(dlg.edit_dir.text(), d2)

    def test_browse_falls_back_to_default_when_current_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            dlg = self._dlg()
            dlg.edit_dir.setText(os.path.join(d, "不存在的路径"))
            with patch.object(QFileDialog, "getExistingDirectory",
                              return_value="") as fd:
                dlg._on_browse()  # 用户取消
            fd.assert_called_once()
            self.assertEqual(fd.call_args[0][2], dlg._default_dir())
            self.assertEqual(dlg.edit_dir.text(), os.path.join(d, "不存在的路径"))

    # ── 导出成功后才记忆 ──
    def _export_ok(self, dlg, out_dir):
        fake = {"ok": True, "errors": [], "files": ["x.bat"],
                "bat": "x.bat", "dir": out_dir, "cleaned": []}
        with patch("core.runner_export.build_bundle", return_value=fake) as bb, \
             patch.object(QMessageBox, "information"):
            dlg._on_export()
        return bb

    def test_export_success_remembers_dir(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _FakeConfig()
            dlg = self._dlg(cfg)
            dlg.edit_dir.setText(d)
            self._export_ok(dlg, d)
            self.assertIn((LAST_EXPORT_DIR_KEY, d), cfg.set_calls)
            self.assertEqual(cfg.save_calls, 1)

    def test_export_failure_does_not_remember(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _FakeConfig()
            dlg = self._dlg(cfg)
            dlg.edit_dir.setText(d)
            with patch("core.runner_export.build_bundle",
                       return_value={"ok": False, "errors": ["炸了"],
                                     "files": []}), \
                 patch.object(QMessageBox, "warning"):
                dlg._on_export()
            self.assertEqual(cfg.set_calls, [])
            self.assertEqual(cfg.save_calls, 0)

    def test_blocked_export_does_not_remember(self):
        """触发时机「仅手动」→ 向导层就拦下，不导出也不记忆"""
        with tempfile.TemporaryDirectory() as d:
            cfg = _FakeConfig()
            dlg = self._dlg(cfg, trigger_mode="manual")
            dlg.edit_dir.setText(d)
            with patch("core.runner_export.build_bundle") as bb, \
                 patch.object(QMessageBox, "warning"):
                dlg._on_export()
            bb.assert_not_called()
            self.assertEqual(cfg.set_calls, [])
            self.assertEqual(cfg.save_calls, 0)

    def test_second_open_starts_at_last_export_dir(self):
        """真实用户路径：第一次导出到 A，第二次打开直接定位 A"""
        with tempfile.TemporaryDirectory() as d:
            cfg = _FakeConfig()
            dlg1 = self._dlg(cfg)
            dlg1.edit_dir.setText(d)
            self._export_ok(dlg1, d)
            dlg2 = self._dlg(cfg)
            self.assertEqual(dlg2.edit_dir.text(), d)
            self.assertEqual(dlg2._default_dir(), d)

    def test_config_key_constant_is_stable(self):
        """键名改动会让老用户的记忆静默失效——锁死"""
        self.assertEqual(LAST_EXPORT_DIR_KEY, "last_export_dir")


if __name__ == "__main__":
    unittest.main()
