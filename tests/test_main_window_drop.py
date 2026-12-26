"""MainWindow 文件拖放（Qt OLE 拖放）链路真验。

现代资源管理器拖文件走 OLE/COM 拖放，拖入事件被投递为 QDropEvent。
本测试用真实的 QMimeData + QDropEvent 调用 MainWindow.dragEnterEvent /
dropEvent，验证：
1. dragEnter 只接受含 URL 的拖放（文件），文本等忽略；
2. drop 从 mimeData().urls() 取出本地路径，过滤 .icc/.icm；
3. 过滤后路由到 ICC 滤镜页 `_on_icc_files_dropped`；
4. 非 .icc/.icm 文件整体忽略（不切页、不应用）。

全程 offscreen + mock 托盘；不读写真实系统设置，不碰真实托盘。
直接构造 Qt 事件对象，无需真实窗口或真实 explorer 投递，即可验证事件
处理逻辑正确（这是此前 WM_DROPFILES 自测假绿之后真正能锁住的回归）。

注意：PySide6 6.11 的 QDragEnterEvent / QDropEvent 构造第一个位置参数
必须是 QPoint（不是 QPointF）；且 QMimeData 必须持有引用，不能 inline
作为构造参数（否则事件不接管所有权，mimeData() 会返回无效对象）。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QMimeData, QUrl, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent  # noqa: E402

from core.config import Config  # noqa: E402
from core.logger import Logger  # noqa: E402
from core.i18n import reset_for_test  # noqa: E402
import ui.main_window as mw_mod  # noqa: E402


class _FakeSignal:
    def connect(self, *_a, **_kw):
        pass


class _FakeTray:
    instances = []
    DoubleClick = 2
    Trigger = 3

    @staticmethod
    def isSystemTrayAvailable():
        return True

    def __init__(self, icon=None, parent=None):
        self._tip = ""
        self._menu = None
        self._visible = False
        self.activated = _FakeSignal()
        _FakeTray.instances.append(self)

    def setToolTip(self, text):
        self._tip = text

    def toolTip(self):
        return self._tip

    def setContextMenu(self, menu):
        self._menu = menu

    def contextMenu(self):
        return self._menu

    def show(self):
        self._visible = True

    def isVisible(self):
        return self._visible

    def hide(self):
        self._visible = False

    def deleteLater(self):
        pass


class TestMainWindowDrop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")
        reset_for_test()
        _FakeTray.instances.clear()

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    def _window(self):
        with patch.object(mw_mod, "QSystemTrayIcon", _FakeTray):
            return mw_mod.MainWindow()

    @staticmethod
    def _mime(*paths):
        # ★ QMimeData 必须返回并被调用方持有引用，不能 inline 进事件构造参数，
        #   否则 QDropEvent 不接管所有权，mimeData() 会返回无效 QObject。
        m = QMimeData()
        m.setUrls([QUrl.fromLocalFile(p) for p in paths])
        return m

    # ══════ dragEnter ══════
    def test_drag_enter_accepts_file_urls(self):
        win = self._window()
        mime = self._mime(r"C:\a\foo.icc")
        ev = QDragEnterEvent(
            QPoint(0, 0), Qt.CopyAction, mime, Qt.NoButton, Qt.NoModifier)
        win.dragEnterEvent(ev)
        self.assertTrue(ev.isAccepted(), "含文件 URL 的拖入应被接受")

    def test_drag_enter_ignores_plain_text(self):
        win = self._window()
        m = QMimeData()
        m.setText("hello")
        ev = QDragEnterEvent(
            QPoint(0, 0), Qt.CopyAction, m, Qt.NoButton, Qt.NoModifier)
        win.dragEnterEvent(ev)
        self.assertFalse(ev.isAccepted(), "纯文本拖入不应被接受")

    def test_window_has_accept_drops_enabled(self):
        win = self._window()
        self.assertTrue(win.acceptDrops(), "顶层窗口必须开启 acceptDrops")

    # ══════ drop ══════
    def test_drop_routes_icc_files_to_page(self):
        win = self._window()
        spy = MagicMock()
        with patch.object(win.pages["iccfilter"], "_on_icc_files_dropped", spy):
            mime = self._mime(r"C:\a\foo.icc", r"C:\b\bar.icm")
            ev = QDropEvent(
                QPoint(0, 0), Qt.CopyAction, mime, Qt.NoButton, Qt.NoModifier)
            win.dropEvent(ev)
            self.assertTrue(ev.isAccepted())
            spy.assert_called_once()
            got = spy.call_args[0][0]
            self.assertEqual(
                set(os.path.basename(p) for p in got),
                {"foo.icc", "bar.icm"})

    def test_drop_filters_out_non_icc(self):
        win = self._window()
        spy = MagicMock()
        with patch.object(win.pages["iccfilter"], "_on_icc_files_dropped", spy):
            mime = self._mime(r"C:\a\foo.icc", r"C:\b\note.txt")
            ev = QDropEvent(
                QPoint(0, 0), Qt.CopyAction, mime, Qt.NoButton, Qt.NoModifier)
            win.dropEvent(ev)
            self.assertTrue(ev.isAccepted())
            spy.assert_called_once()
            got = spy.call_args[0][0]
            # 只把 .icc 路由过去，.txt 被过滤；toLocalFile 在 Windows 返正斜杠
            self.assertEqual(got, ["C:/a/foo.icc"])

    def test_drop_ignores_when_no_icc_file(self):
        win = self._window()
        spy = MagicMock()
        with patch.object(win.pages["iccfilter"], "_on_icc_files_dropped", spy):
            mime = self._mime(r"C:\a\note.txt", r"C:\b\run.exe")
            ev = QDropEvent(
                QPoint(0, 0), Qt.CopyAction, mime, Qt.NoButton, Qt.NoModifier)
            win.dropEvent(ev)
            self.assertFalse(ev.isAccepted())
            spy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
