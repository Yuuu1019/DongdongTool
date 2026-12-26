"""窗口摆放与拖动边界回归测试。

覆盖三件真实发生过的事故：
1. 启动窗口贴在屏幕顶端（旧代码写死 move(x, 0)），被顶部收纳格子盖住；
2. 标题栏被拖出屏幕上边后再也抓不到，只能关掉重开；
3. 最小化的程序被当成后台进程排到最后（用户以为软件没识别到它）。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import Config  # noqa: E402
from core.logger import Logger  # noqa: E402
import ui.main_window as mw_mod  # noqa: E402


class TestWindowPlacement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def _window(self):
        class _NoTray:
            @staticmethod
            def isSystemTrayAvailable():
                return False                   # 走「没有托盘」分支，不碰真实托盘
        with patch.object(mw_mod, "QSystemTrayIcon", _NoTray):
            w = mw_mod.MainWindow()
        self.addCleanup(w.deleteLater)
        return w

    def test_window_is_not_glued_to_screen_top(self):
        """★ 启动位置必须是竖直居中（或至少不贴顶），不能是原来的 y=0。"""
        w = self._window()
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        fits = w.height() <= geo.height()
        if fits:
            expected = geo.top() + (geo.height() - w.height()) // 2
            self.assertLessEqual(abs(w.y() - expected), 2,
                                 f"窗口没竖直居中：y={w.y()} 期望 {expected}")
            self.assertGreater(w.y(), geo.top(), "窗口贴在最顶上，会被收纳格子盖住")
        else:
            self.assertEqual(w.y(), geo.top(), "窗口比屏幕高时应当贴顶，保证标题栏可见")

    def test_drag_clamp_keeps_titlebar_reachable(self):
        """★ 往上拖过头时，窗口不能被移到屏幕外。"""
        w = self._window()
        geo = (w.screen() or QApplication.primaryScreen()).availableGeometry()
        clamp = w.title_bar._clamp_to_screen
        # 拖到远远的负坐标
        got = clamp(QPoint(geo.left() - 5000, geo.top() - 5000))
        self.assertGreaterEqual(got.y(), geo.top(), "标题栏被拖出屏幕上边")
        self.assertLessEqual(got.x(), geo.right(), "窗口被拖出屏幕右边")
        # 拖到右下角外面
        got2 = clamp(QPoint(geo.right() + 5000, geo.bottom() + 5000))
        self.assertLessEqual(got2.y(), geo.bottom(), "标题栏被拖出屏幕下边")
        self.assertGreaterEqual(got2.x(), geo.left() - w.width(), "整窗跑到屏幕左侧之外")


class TestResizableFrame(unittest.TestCase):
    """无边框窗口必须带 WS_THICKFRAME，否则系统不进入缩放循环。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def _window(self):
        class _NoTray:
            @staticmethod
            def isSystemTrayAvailable():
                return False
        with patch.object(mw_mod, "QSystemTrayIcon", _NoTray):
            win = mw_mod.MainWindow()
        self.addCleanup(win.deleteLater)
        return win

    def test_thickframe_is_set(self):
        import ctypes
        win = self._window()
        hwnd = int(win.winId())
        if not hwnd:
            self.skipTest("offscreen 下没有原生句柄")
        style = ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(hwnd), -16) & 0xFFFFFFFF
        if style == 0:
            self.skipTest("拿不到窗口样式")
        self.assertTrue(style & 0x00040000, "缺少 WS_THICKFRAME，四边缩放不会生效")

    def test_no_frame_gap(self):
        """加了 THICKFRAME 之后客户区仍要等于窗口矩形，否则四周留白。"""
        import ctypes
        win = self._window()
        hwnd = int(win.winId())
        if not hwnd:
            self.skipTest("offscreen 下没有原生句柄")
        wr = ctypes.wintypes.RECT()
        cr = ctypes.wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(wr))
        ctypes.windll.user32.GetClientRect(ctypes.c_void_p(hwnd), ctypes.byref(cr))
        if wr.right == 0:
            self.skipTest("窗口尚未建立")
        self.assertEqual((cr.right - cr.left, cr.bottom - cr.top),
                         (wr.right - wr.left, wr.bottom - wr.top),
                         "客户区比窗口小，说明 WM_NCCALCSIZE 没吃掉边框")


class TestPagesFitSmallWindow(unittest.TestCase):
    """125% 笔记本上窗口只有 760 宽：每页都不该出现横向滚动条。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def test_all_pages_fit_at_760(self):
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QScrollArea

        class _Screen:
            @staticmethod
            def availableGeometry():
                return QRect(0, 0, 1093, 614)

        class _NoTray:
            @staticmethod
            def isSystemTrayAvailable():
                return False

        with patch.object(QApplication, "primaryScreen",
                          staticmethod(lambda: _Screen())), \
                patch.object(mw_mod, "QSystemTrayIcon", _NoTray):
            win = mw_mod.MainWindow()
            win.setAttribute(Qt.WA_DontShowOnScreen, True)
            win.show()
            self._app.processEvents()
            win.resize(760, 506)
            self._app.processEvents()

            for name in win.pages:
                win.switch_page(name)
                self._app.processEvents()
                scroll = win.pages[name].findChild(QScrollArea)
                if scroll is None:
                    continue
                self.assertEqual(
                    scroll.horizontalScrollBar().maximum(), 0,
                    f"{name} 页在 760 宽窗口下横向溢出了，右侧控件会被裁掉")
            win.close()
            win.deleteLater()


class TestDialogResize(unittest.TestCase):
    """二级窗口（对话框）也要能拖动改大小，不能只在主窗口生效。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def test_edge_hit_zones(self):
        from PySide6.QtCore import QPoint
        from ui.dialog_frame import edges_at
        w, h = 600, 700
        self.assertEqual(edges_at(QPoint(2, 2), w, h), Qt.TopEdge | Qt.LeftEdge)
        self.assertEqual(edges_at(QPoint(w - 2, 2), w, h), Qt.TopEdge | Qt.RightEdge)
        self.assertEqual(edges_at(QPoint(2, h - 2), w, h), Qt.BottomEdge | Qt.LeftEdge)
        self.assertEqual(edges_at(QPoint(w - 2, h - 2), w, h),
                         Qt.BottomEdge | Qt.RightEdge)
        self.assertEqual(edges_at(QPoint(2, h // 2), w, h), Qt.LeftEdge)
        self.assertEqual(edges_at(QPoint(w // 2, h - 2), w, h), Qt.BottomEdge)
        self.assertEqual(edges_at(QPoint(w // 2, h // 2), w, h).value, 0)

    def test_dialog_has_eight_edge_handles(self):
        from ui.dialog_frame import FramelessDialog
        dlg = FramelessDialog()
        self.addCleanup(dlg.deleteLater)
        dlg.resize(600, 700)
        self.assertEqual(len(dlg._resize_edges), 8, "四边四角应有 8 个拖拽条")
        dlg._position_edges()
        corner = [e for e in dlg._resize_edges
                  if e._edges == (Qt.BottomEdge | Qt.RightEdge)][0]
        self.assertEqual(corner.geometry().right(), 600 - 1)
        self.assertEqual(corner.geometry().bottom(), 700 - 1)

    def test_dialog_minimum_size_allows_shrinking(self):
        from ui.dialog_frame import FramelessDialog
        dlg = FramelessDialog()
        self.addCleanup(dlg.deleteLater)
        self.assertLessEqual(dlg.minimumWidth(), 420)
        self.assertLessEqual(dlg.minimumHeight(), 320)


class TestNoStartupFlicker(unittest.TestCase):
    """启动抢前台不能重建原生窗口，否则主界面会闪一下。"""

    def test_flash_to_front_does_not_touch_window_flags(self):
        """用 AST 只看真实调用，注释里提到 setWindowFlag 不算。"""
        import ast
        src = Path(mw_mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        func = next(n for n in ast.walk(tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "_flash_to_front")
        calls = {n.attr for n in ast.walk(func) if isinstance(n, ast.Attribute)}
        self.assertNotIn("setWindowFlag", calls,
                         "又回到开关窗口标志的做法了，那会重建原生窗口并闪一下")
        self.assertIn("SetWindowPos", calls, "抢前台应当走 SetWindowPos 改 Z 序")


class TestEdgeResizeHitZones(unittest.TestCase):
    """四边四角都要能拖：命中区域划分必须覆盖全部 8 个方向。"""

    def _zone(self, x, y, maximized=False):
        return mw_mod.hit_test_zone(x, y, 100, 100, 500, 400, maximized)

    def test_corners(self):
        self.assertEqual(self._zone(101, 101), "topleft")
        self.assertEqual(self._zone(499, 101), "topright")
        self.assertEqual(self._zone(101, 399), "bottomleft")
        self.assertEqual(self._zone(499, 399), "bottomright")

    def test_edges(self):
        self.assertEqual(self._zone(102, 250), "left")
        self.assertEqual(self._zone(498, 250), "right")
        self.assertEqual(self._zone(300, 102), "top")
        self.assertEqual(self._zone(300, 398), "bottom")

    def test_center_is_client(self):
        self.assertEqual(self._zone(300, 250), "client")

    def test_maximized_never_resizes(self):
        self.assertEqual(self._zone(101, 101, maximized=True), "client")
        self.assertEqual(self._zone(499, 399, maximized=True), "client")


class TestFitToSmallLaptopScreen(unittest.TestCase):
    """125% 缩放的笔记本（可用区约 1093x614）不能把窗口铺到快满屏。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def _window_on(self, w, h):
        from PySide6.QtCore import QRect

        class _Screen:
            @staticmethod
            def availableGeometry():
                return QRect(0, 0, w, h)

        class _NoTray:
            @staticmethod
            def isSystemTrayAvailable():
                return False

        with patch.object(QApplication, "primaryScreen",
                          staticmethod(lambda: _Screen())), \
                patch.object(mw_mod, "QSystemTrayIcon", _NoTray):
            win = mw_mod.MainWindow()
        self.addCleanup(win.deleteLater)
        return win

    def test_does_not_fill_small_screen(self):
        win = self._window_on(1093, 614)          # 1366x768 @125% 的可用区
        self.assertLessEqual(win.width(), int(1093 * 0.85), "宽度仍然接近满屏")
        self.assertLessEqual(win.height(), int(614 * 0.85), "高度仍然接近满屏")

    def test_small_screen_window_still_centered(self):
        win = self._window_on(1093, 614)
        expected = (614 - win.height()) // 2
        self.assertLessEqual(abs(win.y() - expected), 2)

    def test_keeps_design_aspect_ratio(self):
        """★ 窗口内比例固定 3:2：宽高一起缩，不各自按屏幕比例算。"""
        for w, h in ((2560, 1440), (1920, 1080), (1366, 768), (1093, 614), (1024, 600)):
            win = self._window_on(w, h)
            ratio = win.width() / win.height()
            self.assertAlmostEqual(ratio, 1000 / 667, delta=0.03,
                                   msg=f"{w}x{h} 上比例变成了 {ratio:.2f}")

    def test_huge_screen_does_not_stretch_window(self):
        """4K/2K 上不该把窗口拉到满屏，最多按设计基准 1:1。"""
        win = self._window_on(2560, 1440)
        self.assertLessEqual(win.width(), 1000)
        self.assertLessEqual(win.height(), 667)

    def test_saved_size_is_clamped_to_screen(self):
        Config.set("window_size", [1000, 700])     # 上个 4K 屏幕留下的尺寸
        win = self._window_on(1093, 614)
        self.assertLessEqual(win.width(), 1093 - 40)
        self.assertLessEqual(win.height(), 614 - 40)

    def test_minimum_is_small_enough_to_shrink(self):
        win = self._window_on(1920, 1080)
        self.assertLessEqual(win.minimumWidth(), 800)
        self.assertLessEqual(win.minimumHeight(), 500)


class TestMinimizedRanking(unittest.TestCase):
    """最小化的窗口要保留名字和「已最小化」身份，只排在有窗口的后面。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def _dialog(self, running):
        import ui.dialogs.process_scan_dialog as mod
        with patch.object(mod, "scan_running_processes", return_value=running), \
                patch.object(mod, "scan_installed_programs", return_value=[]):
            dlg = mod.ProcessScanDialog()
            dlg._ensure_installed()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_minimized_sits_between_visible_and_background(self):
        dlg = self._dialog([
            {"name": "browser.exe", "exe": r"C:\b\browser.exe", "accessible": True,
             "title": "浏览器", "z": 9999, "foreground": False,
             "minimized": True, "recent": 2},
            {"name": "game.exe", "exe": r"C:\g\game.exe", "accessible": True,
             "title": "游戏", "z": 1, "foreground": True,
             "minimized": False, "recent": 0},
            {"name": "svc.exe", "exe": r"C:\s\svc.exe", "accessible": True,
             "title": "", "z": 9999, "foreground": False,
             "minimized": False, "recent": 999},
        ])
        names = [c["name"] for c in dlg._candidates]
        self.assertEqual(names, ["game.exe", "browser.exe", "svc.exe"],
                         "最小化的程序被排到了后台进程后面")

    def test_minimized_keeps_its_title(self):
        dlg = self._dialog([
            {"name": "browser.exe", "exe": r"C:\b\browser.exe", "accessible": True,
             "title": "Chrome", "z": 9999, "foreground": False,
             "minimized": True, "recent": 0},
        ])
        self.assertEqual(dlg._candidates[0]["display"], "Chrome")
        self.assertTrue(dlg._candidates[0]["minimized"])


if __name__ == "__main__":
    unittest.main()
