"""动作编辑器：路径清理 / 拖放 / 进程名选择的回归测试（第 90 轮）。

背景：普通用户不知道「启动程序」要的是完整路径、「结束进程」要的只是进程名。
从资源管理器复制的路径默认带引号，直接粘贴会「文件不存在」。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QMimeData  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.dialogs import action_dialog as ad  # noqa: E402


class TestCleanPathText(unittest.TestCase):
    def test_ascii_quotes(self):
        self.assertEqual(ad.clean_path_text('"C:\\Games\\a b\\x.exe"'),
                         "C:\\Games\\a b\\x.exe")

    def test_fullwidth_quotes(self):
        self.assertEqual(ad.clean_path_text("“C:\\x.exe”"), "C:\\x.exe")

    def test_single_quotes(self):
        self.assertEqual(ad.clean_path_text("'C:\\x.exe'"), "C:\\x.exe")

    def test_file_uri(self):
        self.assertEqual(ad.clean_path_text("file:///C:/x.exe"), "C:/x.exe")

    def test_whitespace_only(self):
        self.assertEqual(ad.clean_path_text("  C:\\x.exe  "), "C:\\x.exe")
        self.assertEqual(ad.clean_path_text(""), "")
        self.assertEqual(ad.clean_path_text(None), "")


class TestDialogPathUX(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _dialog(self):
        d = ad.ActionDialog()
        self.addCleanup(d.deleteLater)
        return d

    def _type_index(self, d, kind):
        for i in range(d.combo_type.count()):
            if d.combo_type.itemData(i) == kind:
                return i
        raise AssertionError(kind)

    def test_run_param_strips_quotes(self):
        d = self._dialog()
        d.combo_type.setCurrentIndex(self._type_index(d, "run"))
        d.edit_file.setText('"C:\\Games\\x.exe"')
        self.assertEqual(d._collect_param("run"), "C:\\Games\\x.exe")

    def test_paste_strips_quotes_in_line_edit(self):
        d = self._dialog()
        mime = QMimeData()
        mime.setText('"C:\\Games\\x.exe"')
        d.edit_file.insertFromMimeData(mime)
        self.assertEqual(d.edit_file.text(), "C:\\Games\\x.exe")

    def test_kill_accepts_full_path_but_keeps_image_name(self):
        d = self._dialog()
        d.combo_type.setCurrentIndex(self._type_index(d, "kill"))
        d.edit_text.setText('"C:\\Tools\\foo.exe"')
        self.assertEqual(d._collect_param("kill"), "foo.exe")

    def test_kill_picker_visible_only_for_kill(self):
        d = self._dialog()
        d.combo_type.setCurrentIndex(self._type_index(d, "kill"))
        self.assertFalse(d.btn_pick_proc.isHidden())
        d.combo_type.setCurrentIndex(self._type_index(d, "run"))
        self.assertTrue(d.btn_pick_proc.isHidden())

    def test_run_help_visible_only_for_run(self):
        d = self._dialog()
        d.combo_type.setCurrentIndex(self._type_index(d, "run"))
        self.assertFalse(d.run_help.isHidden())
        self.assertIn("复制文件地址", d.run_help.text())
        d.combo_type.setCurrentIndex(self._type_index(d, "kill"))
        self.assertTrue(d.run_help.isHidden())

    def test_edit_mode_loads_quoted_path_clean(self):
        d = ad.ActionDialog({"type": "run", "param": '"C:\\A\\b.exe"'})
        self.addCleanup(d.deleteLater)
        self.assertEqual(d._collect_param("run"), "C:\\A\\b.exe")


if __name__ == "__main__":
    unittest.main()


class TestClipboardActionDialog(unittest.TestCase):
    """动作编辑器里的「剪贴板」页：列出内容库、选中项作为参数。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from core.config import Config
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        from core.config import Config
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def _type_index(self, d, kind):
        for i in range(d.combo_type.count()):
            if d.combo_type.itemData(i) == kind:
                return i
        raise AssertionError(kind)

    def test_items_listed_and_param_collected(self):
        from core import clipboard_store as cs
        _ok, _msg, item = cs.add_text("问候", "hi")
        d = ad.ActionDialog()
        self.addCleanup(d.deleteLater)
        d.combo_type.setCurrentIndex(self._type_index(d, "clipboard"))
        self.assertEqual(d.combo_clip.count(), 1)
        self.assertEqual(d._collect_param("clipboard"), item["id"])

    def test_empty_library_shows_placeholder_and_blocks_ok(self):
        d = ad.ActionDialog()
        self.addCleanup(d.deleteLater)
        d.combo_type.setCurrentIndex(self._type_index(d, "clipboard"))
        self.assertEqual(d._collect_param("clipboard"), "")
        ok, msg = ad.validate_action("clipboard", "")
        self.assertFalse(ok)
        self.assertIn("管理内容", msg)

    def test_edit_mode_selects_saved_item(self):
        from core import clipboard_store as cs
        _ok, _msg, item = cs.add_text("A", "1")
        d = ad.ActionDialog({"type": "clipboard", "param": item["id"]})
        self.addCleanup(d.deleteLater)
        self.assertEqual(d._collect_param("clipboard"), item["id"])


class TestClipboardManagerDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from core.config import Config
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        from core.config import Config
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def test_lists_items_and_placeholder(self):
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.list.count(), 1, "空库要有一条提示占位")
        self.assertIn("还没有内容", d.list.item(0).text())

    def test_shows_added_text(self):
        from core import clipboard_store as cs
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        cs.add_text("话术", "hello")
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.list.count(), 1)
        from PySide6.QtCore import Qt as _Qt
        self.assertIn("话术", d.list.item(0).data(_Qt.UserRole + 1))
        # 条目自身不能有文本，否则会和自定义 widget 叠字（用户截图的重影）
        self.assertEqual(d.list.item(0).text(), "")


class TestClipboardTextDialog(unittest.TestCase):
    """自制的多行文本对话框（不再用白底的原生输入框）。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_values_roundtrip(self):
        from ui.dialogs.clipboard_text_dialog import ClipboardTextDialog
        d = ClipboardTextDialog()
        self.addCleanup(d.deleteLater)
        d.name_edit.setText("话术")
        d.editor.setPlainText("你好")
        self.assertEqual(d.values(), ("话术", "你好"))

    def test_count_label_updates(self):
        from ui.dialogs.clipboard_text_dialog import ClipboardTextDialog
        d = ClipboardTextDialog()
        self.addCleanup(d.deleteLater)
        d.editor.setPlainText("abc")
        self.assertIn("3", d.count_label.text())

    def test_empty_content_blocked(self):
        from ui.dialogs.clipboard_text_dialog import ClipboardTextDialog
        d = ClipboardTextDialog()
        self.addCleanup(d.deleteLater)
        with patch("ui.notify.notify_warn") as warn:
            d._on_ok()
        warn.assert_called_once()
        self.assertFalse(d.result())


class TestClipboardEditing(unittest.TestCase):
    """双击条目编辑（第 95 轮）。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from core.config import Config
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        from core.config import Config
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def test_text_item_edit_updates_content_and_name(self):
        from core import clipboard_store as cs
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        _ok, _m, item = cs.add_text("旧名", "旧内容")
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        row = d.list.item(0)

        class FakeDlg:
            def __init__(self, *a, **kw):
                pass

            def exec(self):
                return 1

            def values(self):
                return "新名", "新内容"

        with patch("ui.dialogs.clipboard_text_dialog.ClipboardTextDialog", FakeDlg):
            d._on_edit_item(row)
        saved = cs.get_item(item["id"])
        self.assertEqual(saved["name"], "新名")
        self.assertEqual(saved["text"], "新内容")

    def test_image_item_rename(self):
        from core import clipboard_store as cs
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        p = Path(self.tmp.name) / "pic.png"
        p.write_bytes(b"x")
        _ok, _m, item = cs.add_image("旧图名", str(p))
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        with patch("ui.dialogs.clipboard_manager_dialog.InputDialog.get_text",
                   return_value=("新图名", True)):
            d._on_edit_item(d.list.item(0))
        self.assertEqual(cs.get_item(item["id"])["name"], "新图名")

    def test_action_list_shows_content(self):
        from core import clipboard_store as cs
        from core.profile import get_action_display_param
        _ok, _m, item = cs.add_text("名称", "这里是要粘贴的文本")
        self.assertIn("要粘贴的文本",
                      get_action_display_param({"type": "clipboard",
                                                "param": item["id"]}))
        self.assertIn("已删除",
                      get_action_display_param({"type": "clipboard",
                                                "param": "gone"}))


class TestClipboardTestButton(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from core.config import Config
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        from core.config import Config
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def test_writes_selected_item(self):
        from core import clipboard_store as cs
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        _ok, _m, item = cs.add_text("测试", "hello")
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        d.list.setCurrentRow(0)
        with patch.object(cs, "apply_item", return_value=(True, "已放入")) as ap, \
                patch("ui.dialogs.clipboard_manager_dialog.notify_info") as info:
            d._on_test()
        ap.assert_called_once_with(item["id"])
        info.assert_called_once()

    def test_no_selection_warns(self):
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        d = ClipboardManagerDialog()
        self.addCleanup(d.deleteLater)
        with patch("ui.dialogs.clipboard_manager_dialog.notify_warn") as warn:
            d._on_test()
        warn.assert_called_once()
