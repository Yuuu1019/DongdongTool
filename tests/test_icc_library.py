"""
ICC 文件库服务层测试（T27）

- 文件库增删 / 应用 / 取消 / 持久化 / 白名单扩展名 / 无权限返回 ok=False
- 全程 mock sys_settings，不真实改系统色彩管理，不写 HKLM
- 拖拽添加入口（icc_filter_page.filter_icc_paths 纯函数）锁定扩展名过滤语义
- IccFilterPage offscreen 可实例化，证明接线无悬空引用
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import sys_settings
from core.config import Config
from core import icc_library


class IccLibraryBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        # 隔离底层色彩应用，绝不真实改系统
        self.set_icc = self._mock(
            sys_settings, "set_icc", MagicMock(return_value=(True, "ICC 已应用")))
        self.get_icc = self._mock(
            sys_settings, "get_current_icc",
            MagicMock(return_value="C:/color/old.icc"))

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def _mock(self, target, name, mock):
        p = patch.object(target, name, mock)
        self.addCleanup(p.stop)
        return p.start()

    def _make_icc(self, name="a.icc"):
        p = Path(self.tmpdir.name) / name
        p.write_text("fake icc", encoding="utf-8")
        return str(p)


class TestListAddRemove(IccLibraryBase):
    def test_list_empty_initially(self):
        self.assertEqual(icc_library.list_icc(), [])

    def test_add_valid_file(self):
        path = self._make_icc("good.icc")
        ok, msg, files = icc_library.add_icc(path)
        self.assertTrue(ok, msg)
        self.assertIn(path, files)
        self.assertIn(path, icc_library.list_icc())

    def test_add_nonexistent_file(self):
        ok, msg, files = icc_library.add_icc("C:/nope.icc")
        self.assertFalse(ok)
        self.assertIn("不存在", msg)
        self.assertEqual(files, [])

    def test_add_wrong_extension(self):
        p = Path(self.tmpdir.name) / "x.txt"
        p.write_text("x", encoding="utf-8")
        ok, msg, files = icc_library.add_icc(str(p))
        self.assertFalse(ok)
        self.assertIn("不支持", msg)
        self.assertEqual(files, [])

    def test_add_duplicate_is_idempotent(self):
        path = self._make_icc()
        ok1, _, _ = icc_library.add_icc(path)
        ok2, msg2, files = icc_library.add_icc(path)
        self.assertTrue(ok1)
        self.assertTrue(ok2, msg2)
        self.assertEqual(files.count(path), 1)

    def test_remove_existing(self):
        path = self._make_icc()
        icc_library.add_icc(path)
        ok, msg, files = icc_library.remove_icc(path)
        self.assertTrue(ok, msg)
        self.assertNotIn(path, files)

    def test_remove_missing(self):
        ok, msg, _ = icc_library.remove_icc("C:/nope.icc")
        self.assertFalse(ok)
        self.assertIn("未找到", msg)

    def test_persistence_across_reload(self):
        path = self._make_icc()
        icc_library.add_icc(path)
        # 用相同配置目录重新初始化，模拟重启后读取
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        self.assertIn(path, icc_library.list_icc())


class TestApplyCancel(IccLibraryBase):
    def test_apply_records_previous_and_calls_set_icc(self):
        path = self._make_icc()
        ok, msg = icc_library.apply_icc(path)
        self.assertTrue(ok, msg)
        self.set_icc.assert_called_once_with(path)
        data = icc_library._load()
        self.assertEqual(data["previous_icc"], "C:/color/old.icc")
        self.assertEqual(data["last_applied"], os.path.abspath(path))

    def test_apply_nonexistent(self):
        ok, msg = icc_library.apply_icc("C:/nope.icc")
        self.assertFalse(ok)
        self.assertIn("不存在", msg)
        self.set_icc.assert_not_called()

    def test_apply_wrong_extension(self):
        p = Path(self.tmpdir.name) / "x.txt"
        p.write_text("x", encoding="utf-8")
        ok, msg = icc_library.apply_icc(str(p))
        self.assertFalse(ok)
        self.assertIn("不支持", msg)

    def test_apply_failure_reported(self):
        self.set_icc.return_value = (False, "加载失败")
        path = self._make_icc()
        ok, msg = icc_library.apply_icc(path)
        self.assertFalse(ok)
        self.assertIn("加载失败", msg)

    def test_cancel_undoes_last_apply(self):
        """第 73 轮：取消 = 退回应用之前，不是「把旧文件再应用一遍」。

        老实现 set_icc(previous_icc) 在 previous 就是当前文件时等于什么都没做，
        用户点了取消屏幕纹丝不动，只能去点「还原」。
        """
        from core import icc_apply
        with patch.object(icc_apply, "undo_last_apply",
                          return_value=(True, "已撤销，退回：old.icc")) as undo:
            ok, msg = icc_library.cancel_icc()
        self.assertTrue(ok, msg)
        undo.assert_called_once()

    def test_cancel_falls_back_to_baseline(self):
        from core import icc_apply
        with patch.object(icc_apply, "undo_last_apply",
                          return_value=(False, "没有可撤销的记录")), \
                patch.object(icc_apply, "restore_icc",
                             return_value=(True, "已还原成：old.icc")):
            ok, msg = icc_library.cancel_icc()
        self.assertTrue(ok, msg)
        self.assertIn("已还原", msg)

    def test_cancel_without_any_record(self):
        from core import icc_apply
        with patch.object(icc_apply, "undo_last_apply",
                          return_value=(False, "没有可撤销的记录")), \
                patch.object(icc_apply, "restore_icc",
                             return_value=(False, "没有基线")):
            ok, msg = icc_library.cancel_icc()
        self.assertFalse(ok)
        self.assertIn("手动", msg)

    def test_cancel_clears_saved_state(self):
        from core import icc_apply
        path = self._make_icc()
        icc_library.apply_icc(path)
        with patch.object(icc_apply, "undo_last_apply",
                          return_value=(True, "已撤销")):
            icc_library.cancel_icc()
        self.assertIsNone(icc_library._load().get("last_applied"))

    def test_get_active_icc_delegates(self):
        self.assertEqual(icc_library.get_active_icc(), "C:/color/old.icc")
        self.get_icc.assert_called()


class TestOpenDir(IccLibraryBase):
    def test_open_dir_no_target(self):
        ok, msg = icc_library.open_icc_dir("C:/nope/nope.icc")
        self.assertFalse(ok)
        self.assertIn("没有可打开", msg)

    def test_open_dir_with_existing_file(self):
        path = self._make_icc()
        with patch.object(icc_library, "_reveal_in_explorer",
                          return_value=None) as rev:
            ok, msg = icc_library.open_icc_dir(path)
        self.assertTrue(ok, msg)
        self.assertEqual(msg, os.path.dirname(os.path.abspath(path)))
        rev.assert_called_once()


class TestDragDropHelpers(unittest.TestCase):
    """原生 WM_DROPFILES 拖放入口（icc_filter_page.filter_icc_paths 纯函数）。

    本轮起拖拽由 MainWindow 拦截原生 WM_DROPFILES 接管，过滤出的 .icc/.icm
    路径列表交给本页处理器；这里锁定过滤语义。
    """

    def test_filter_icc_paths_filters_extensions(self):
        from ui.pages.icc_filter_page import filter_icc_paths
        got = filter_icc_paths([
            "C:/a.icc", "C:/b.ICM",
            "C:/c.txt", "", "C:/d.icc.bak",
        ])
        self.assertEqual(got, ["C:/a.icc", "C:/b.ICM"])

    def test_filter_icc_paths_none_safe(self):
        from ui.pages.icc_filter_page import filter_icc_paths
        self.assertEqual(filter_icc_paths(None), [])
        self.assertEqual(filter_icc_paths([]), [])

    def test_filter_icc_paths_case_insensitive_and_dot_aware(self):
        from ui.pages.icc_filter_page import filter_icc_paths
        self.assertEqual(
            filter_icc_paths(["A.ICC", "B.icm", "x.icc.txt", "y.txt.icc"]),
            ["A.ICC", "B.icm", "y.txt.icc"])


class TestIccFilterPageOffscreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_page_instantiates_offscreen(self):
        from ui.pages.icc_filter_page import IccFilterPage, filter_icc_paths
        page = IccFilterPage()
        self.assertIsNotNone(page)
        self.assertTrue(hasattr(page, "list_lib"))
        # 拖放走主窗口原生 WM_DROPFILES（core.native_drop），页面本身
        # 绝不能注册 OLE drop target（setAcceptDrops(True) 会抢走 WM_DROPFILES
        # 之前的拖放，导致原生机制失效），故此处必须为 False。
        self.assertFalse(page.acceptDrops())
        # 原生拖放最终回调的处理器必须存在且可被调用
        self.assertTrue(callable(page._on_icc_files_dropped))
        # 过滤逻辑把关：只有 .icc/.icm 进入文件库
        self.assertEqual(
            filter_icc_paths(["C:/a.icc", "C:/b.txt", "C:/c.icm"]),
            ["C:/a.icc", "C:/c.icm"])
        page.deleteLater()


class TestPathSelfHeal(IccLibraryBase):
    """ICC 原文件被移走/删除后的自愈：用系统色彩目录里的同名副本。

    用户反馈「用着用着就不能用了」的一种典型成因：桌面上的 ICC 被清理掉，
    文件库条目消失、点应用直接报「文件不存在」，但系统里其实还留着副本。
    """

    def _color_copy(self, name="gone.icc"):
        color = Path(self.tmpdir.name) / "color"
        color.mkdir(exist_ok=True)
        p = color / name
        p.write_bytes(b"fake icc")
        return str(color), str(p)

    def test_apply_missing_file_uses_copy_and_heals_library(self):
        from core import icc_apply
        color_dir, copy = self._color_copy()
        with patch.object(icc_apply, "COLOR_DIR", color_dir):
            ok, msg = icc_library.apply_icc(r"C:/Users/x/Desktop/gone.icc")
        self.assertTrue(ok, msg)
        self.set_icc.assert_called_once_with(copy)
        self.assertIn(copy, icc_library.list_icc(),
                      "应用成功后库里的失效路径要改成副本，避免下次再失败")

    def test_list_keeps_entry_when_source_moved(self):
        from core import icc_apply
        color_dir, copy = self._color_copy()
        lib = Path(Config.config_dir()) / icc_library.LIBRARY_FILENAME
        lib.write_text(
            '{"files": ["C:////Users////x////Desktop////gone.icc"],'
            ' "last_applied": null, "previous_icc": null}',
            encoding="utf-8",
        )
        with patch.object(icc_apply, "COLOR_DIR", color_dir):
            files = icc_library.list_icc()
        self.assertEqual(files, [copy], "有副本时条目不能凭空消失")

    def test_apply_reports_when_no_copy(self):
        from core import icc_apply
        empty = Path(self.tmpdir.name) / "empty"
        empty.mkdir()
        with patch.object(icc_apply, "COLOR_DIR", str(empty)):
            ok, msg = icc_library.apply_icc(r"C:/Users/x/Desktop/nope.icc")
        self.assertFalse(ok)
        self.assertIn("不存在", msg)
        self.set_icc.assert_not_called()
