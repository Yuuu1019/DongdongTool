"""
ICC 动作「选择文件」编辑器回归测试 —— 任务 28

覆盖：
1. 选 ICC 类型时显示文件选择控件（文件库下拉 + 浏览按钮）
2. 下拉列出文件库文件 + 占位项 + 「浏览其它文件…」入口
3. 选库内文件 → 收集到该绝对路径
4. 浏览选定合法 .icc/.icm → 加入文件库、选中、edit_icc 为该绝对路径
5. 浏览选定错误扩展名 → 友好提示、不加入、下拉复位
6. 保存校验：空 / 错误扩展名 / 不存在 → 拦截；合法存在 .icc/.icm → 通过
7. 编辑模式：旧 on/off 清空待重选；新路径参数回填

所有真实系统写入路径均未触及（icc_library / QFileDialog 全程 mock）。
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
from ui.dialogs.action_dialog import ActionDialog, validate_action  # noqa: E402


class _RecWarning:
    """记录 QMessageBox.warning 调用，不真正弹窗。"""
    calls = []

    @classmethod
    def warning(cls, *args, **kwargs):
        cls.calls.append(args)
        return None


class TestActionDialogIcc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def _dlg(self):
        dlg = ActionDialog(None)
        idx = dlg.combo_type.findData("icc")
        dlg.combo_type.setCurrentIndex(idx)
        dlg._on_type_changed(idx)
        return dlg

    def test_icc_shows_file_widget(self):
        dlg = self._dlg()
        # 当前显示的控件就是 ICC 文件选择控件
        self.assertEqual(
            dlg.stack.currentWidget(), dlg.stack.widget(dlg._icc_index)
        )
        # 下拉含占位 + 浏览入口
        texts = [dlg.combo_icc.itemText(i) for i in range(dlg.combo_icc.count())]
        self.assertIn("（请选择 ICC 文件）", texts)
        self.assertIn("＋ 浏览其它文件…", texts)

    def test_populate_lists_library(self):
        dlg = self._dlg()
        with patch("ui.dialogs.action_dialog.icc_library.list_icc",
                   return_value=[r"C:\lib\good.icc", r"C:\lib\also.icm"]):
            dlg._populate_icc_combo()
        data = [dlg.combo_icc.itemData(i) for i in range(dlg.combo_icc.count())]
        self.assertIn(r"C:\lib\good.icc", data)
        self.assertIn(r"C:\lib\also.icm", data)
        # 首尾分别是占位与浏览入口
        self.assertEqual(dlg.combo_icc.itemData(0), "")
        self.assertEqual(
            dlg.combo_icc.itemData(dlg.combo_icc.count() - 1), "__browse__"
        )

    def test_select_library_file_collects_path(self):
        dlg = self._dlg()
        with patch("ui.dialogs.action_dialog.icc_library.list_icc",
                   return_value=[r"C:\lib\good.icc"]):
            dlg._populate_icc_combo()
        di = dlg.combo_icc.findData(r"C:\lib\good.icc")
        dlg.combo_icc.setCurrentIndex(di)
        self.assertEqual(dlg._collect_param("icc"), r"C:\lib\good.icc")

    def test_browse_valid_file_adds_and_selects(self):
        _RecWarning.calls.clear()
        dlg = self._dlg()
        tmp = tempfile.NamedTemporaryFile(suffix=".icc", delete=False)
        tmp.close()
        try:
            with patch("ui.dialogs.action_dialog.QFileDialog.getOpenFileName",
                       return_value=(tmp.name, "")), \
                 patch("ui.dialogs.action_dialog.icc_library.add_icc",
                       return_value=(True, "已添加", [os.path.abspath(tmp.name)])):
                dlg._on_browse_icc()
            self.assertEqual(dlg.edit_icc.text(), os.path.abspath(tmp.name))
            # 下拉中能找到这个文件
            self.assertGreaterEqual(
                dlg.combo_icc.findData(os.path.abspath(tmp.name)), 0
            )
        finally:
            os.unlink(tmp.name)

    def test_browse_wrong_extension_warns_and_no_add(self):
        _RecWarning.calls.clear()
        dlg = self._dlg()
        tmp = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
        tmp.close()
        try:
            with patch("ui.dialogs.action_dialog.QFileDialog.getOpenFileName",
                       return_value=(tmp.name, "")), \
                 patch("ui.dialogs.action_dialog.icc_library.add_icc") as add_mock, \
                 patch(
                     "ui.dialogs.action_dialog.notify_warn",
                     lambda title, message, duration=None:
                     _RecWarning.calls.append((None, title, message)),
                 ):
                dlg._on_browse_icc()
            add_mock.assert_not_called()
            self.assertTrue(len(_RecWarning.calls) >= 1)
            self.assertIn("格式", _RecWarning.calls[0][2])
            # 下拉复位到占位项
            self.assertEqual(dlg.combo_icc.currentData(), "")
        finally:
            os.unlink(tmp.name)

    def test_ok_blocks_empty(self):
        _RecWarning.calls.clear()
        dlg = self._dlg()
        with patch(
            "ui.dialogs.action_dialog.notify_warn",
            lambda title, message, duration=None:
            _RecWarning.calls.append((None, title, message)),
        ):
            dlg._on_ok()
        self.assertFalse(hasattr(dlg, "result_action"))
        self.assertTrue(len(_RecWarning.calls) >= 1)
        self.assertIn("ICC", _RecWarning.calls[0][2])

    def test_ok_blocks_wrong_extension(self):
        _RecWarning.calls.clear()
        dlg = self._dlg()
        dlg.edit_icc.setText(r"C:\x.txt")
        with patch(
            "ui.dialogs.action_dialog.notify_warn",
            lambda title, message, duration=None:
            _RecWarning.calls.append((None, title, message)),
        ):
            dlg._on_ok()
        self.assertFalse(hasattr(dlg, "result_action"))

    def test_ok_accepts_valid_file(self):
        dlg = self._dlg()
        tmp = tempfile.NamedTemporaryFile(suffix=".icm", delete=False)
        tmp.close()
        try:
            dlg.edit_icc.setText(os.path.abspath(tmp.name))
            dlg._on_ok()
            self.assertTrue(hasattr(dlg, "result_action"))
            self.assertEqual(dlg.result_action["type"], "icc")
            self.assertEqual(
                dlg.result_action["param"], os.path.abspath(tmp.name)
            )
        finally:
            os.unlink(tmp.name)

    def test_load_legacy_on_clears(self):
        dlg = ActionDialog({"type": "icc", "param": "on"})
        # 旧 on/off → 编辑态清空，待用户重选
        self.assertEqual(dlg.edit_icc.text(), "")
        self.assertEqual(dlg.combo_icc.currentData(), "")

    def test_load_path_param_fills(self):
        dlg = ActionDialog({"type": "icc", "param": r"C:\saved\preset.icc"})
        self.assertEqual(dlg.edit_icc.text(), r"C:\saved\preset.icc")
        # 下拉里能找到该路径（可能临时插入）
        self.assertGreaterEqual(
            dlg.combo_icc.findData(r"C:\saved\preset.icc"), 0
        )

    # ── 第 31 轮：恢复 ICC 滤镜选项 ──
    def test_combo_has_restore_option(self):
        dlg = self._dlg()
        data = [dlg.combo_icc.itemData(i) for i in range(dlg.combo_icc.count())]
        self.assertIn("restore", data)

    def test_select_restore_collects_restore(self):
        dlg = self._dlg()
        ri = dlg.combo_icc.findData("restore")
        self.assertGreaterEqual(ri, 0)
        dlg.combo_icc.setCurrentIndex(ri)
        self.assertEqual(dlg._collect_param("icc"), "restore")
        # 路径框显示说明文字而不是路径
        self.assertIn("恢复原来的 ICC", dlg.edit_icc.text())

    def test_ok_accepts_restore(self):
        dlg = self._dlg()
        ri = dlg.combo_icc.findData("restore")
        dlg.combo_icc.setCurrentIndex(ri)
        dlg._on_ok()
        self.assertTrue(hasattr(dlg, "result_action"))
        self.assertEqual(dlg.result_action["type"], "icc")
        self.assertEqual(dlg.result_action["param"], "restore")

    def test_load_restore_param_fills(self):
        dlg = ActionDialog({"type": "icc", "param": "restore"})
        self.assertEqual(dlg.combo_icc.currentData(), "restore")
        self.assertEqual(dlg._collect_param("icc"), "restore")
        self.assertIn("恢复原来的 ICC", dlg.edit_icc.text())


class TestValidateActionIcc(unittest.TestCase):
    def test_restore_accepted(self):
        # 第 31 轮：「恢复 ICC 滤镜」是合法参数（无文件）
        ok, msg = validate_action("icc", "restore")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_empty_rejected(self):
        ok, msg = validate_action("icc", "")
        self.assertFalse(ok)
        self.assertIn("ICC", msg)

    def test_wrong_extension_rejected(self):
        ok, msg = validate_action("icc", "C:/x.txt")
        self.assertFalse(ok)
        self.assertIn("格式", msg)

    def test_nonexistent_rejected(self):
        ok, msg = validate_action("icc", "C:/nope.icc")
        self.assertFalse(ok)
        self.assertIn("找不到", msg)

    def test_valid_file_accepted(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".icm", delete=False)
        tmp.close()
        try:
            ok, msg = validate_action("icc", os.path.abspath(tmp.name))
            self.assertTrue(ok)
            self.assertEqual(msg, "")
        finally:
            os.unlink(tmp.name)


if __name__ == "__main__":
    unittest.main()
