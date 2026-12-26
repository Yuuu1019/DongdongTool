"""图标资源与 Windows 应用身份（AppUserModelID）相关测试。

验证：
- 正式图标 res/dongdong.ico 存在且能被 QIcon 加载（非空）。
- 图标缺失时回退到内置雨云占位图标（仍非空，绝不空图标）。
- formal_icon_path 基于文件绝对路径解析，不依赖当前工作目录。
- set_app_user_model_id 在 Windows 上以稳定 ID 调用、在非 Windows 跳过、
  且在 API 失败时不影响程序启动（不向上抛异常）。
- ui.main_window 能正常导入（确认已删除的兜底函数无残留引用）。

全程 mock，不修改任何真实系统状态。
"""

import os
import sys
import unittest
from unittest.mock import patch, MagicMock

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import app_icon  # noqa: E402


class AppIconTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QApplication.instance():
            cls._app = QApplication(sys.argv)
        else:
            cls._app = QApplication.instance()


class TestLoadAppIcon(AppIconTestBase):
    def test_procedural_brand_icon_non_null(self):
        icon = app_icon._procedural_brand_icon()
        self.assertFalse(icon.isNull())
        self.assertGreaterEqual(len(icon.availableSizes()), 1)

    def test_load_app_icon_non_null_with_real_file(self):
        # 项目已提供正式图标 res/dongdong.ico
        icon = app_icon.load_app_icon()
        self.assertFalse(icon.isNull())

    def test_load_app_icon_fallback_when_missing(self):
        with patch.object(
            app_icon, "formal_icon_path",
            return_value="/nonexistent/path/dongdong.ico",
        ):
            icon = app_icon.load_app_icon()
            self.assertFalse(icon.isNull())

    def test_formal_icon_path_location(self):
        path = app_icon.formal_icon_path()
        self.assertTrue(path.endswith(os.path.join("res", "dongdong.ico")))
        self.assertTrue(os.path.isabs(path))


class TestAppUserModelId(unittest.TestCase):
    def test_called_on_windows_with_stable_id(self):
        with patch.object(sys, "platform", "win32"):
            fake_shell32 = MagicMock()
            fake_windll = MagicMock()
            fake_windll.shell32 = fake_shell32
            with patch("ctypes.windll", fake_windll):
                app_icon.set_app_user_model_id()
            self.assertTrue(
                fake_shell32.SetCurrentProcessExplicitAppUserModelID.called
            )
            args = fake_shell32.SetCurrentProcessExplicitAppUserModelID.call_args
            self.assertEqual(args[0][0], app_icon.APP_USER_MODEL_ID)

    def test_skipped_off_windows(self):
        with patch.object(sys, "platform", "linux"):
            with patch("ctypes.windll", MagicMock()) as m:
                app_icon.set_app_user_model_id()
                self.assertFalse(
                    m.shell32.SetCurrentProcessExplicitAppUserModelID.called
                )

    def test_no_exception_when_api_fails(self):
        with patch.object(sys, "platform", "win32"):
            fake_shell32 = MagicMock()
            fake_shell32.SetCurrentProcessExplicitAppUserModelID.side_effect = (
                Exception("boom")
            )
            fake_windll = MagicMock()
            fake_windll.shell32 = fake_shell32
            with patch("ctypes.windll", fake_windll):
                try:
                    app_icon.set_app_user_model_id()
                except Exception:
                    self.fail("set_app_user_model_id 不应向上抛异常")


class TestImports(unittest.TestCase):
    def test_ui_main_window_imports(self):
        import ui.main_window  # noqa: F401
        self.assertTrue(hasattr(ui.main_window, "MainWindow"))


if __name__ == "__main__":
    unittest.main()


class TestTrayIcon(unittest.TestCase):
    """托盘用深底白 D，窗口/exe 用浅底黑 D（第 104 轮）。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_tray_icon_non_null_and_dark(self):
        from core.brand import build_tray_icon
        icon = build_tray_icon()
        self.assertFalse(icon.isNull())
        pix = icon.pixmap(32, 32)
        img = pix.toImage()
        # 取圆角内左上角附近的一点：深底应明显偏暗
        c = img.pixelColor(8, 8)
        self.assertLess((c.red() + c.green() + c.blue()) / 3, 80)

    def test_app_icon_is_light(self):
        from core.brand import build_icon
        img = build_icon().pixmap(32, 32).toImage()
        c = img.pixelColor(8, 8)
        self.assertGreater((c.red() + c.green() + c.blue()) / 3, 180)


class TestIcoHasBmpFrames(unittest.TestCase):
    """ico 必须含 BMP/DIB 帧：纯 PNG 帧时开始菜单/任务管理器会回退成白纸图标。全程只读。"""

    @classmethod
    def setUpClass(cls):
        import struct
        cls.path = app_icon.formal_icon_path()
        with open(cls.path, "rb") as fh:
            cls.data = fh.read()
        reserved, itype, count = struct.unpack_from("<HHH", cls.data, 0)
        cls.frames = []
        for i in range(count):
            w, h, _cc, _resv, _planes, bitcount, size, off = struct.unpack_from(
                "<BBBBHHII", cls.data, 6 + 16 * i
            )
            dim = 256 if (w == 0 and h == 0) else w
            cls.frames.append((dim, bitcount, size, off))

    def test_has_bmp_dib_frame(self):
        import struct
        dibs = []
        for _dim, bitcount, _size, off in self.frames:
            if self.data[off:off + 8].startswith(b"\x89PNG\r\n\x1a\n"):
                continue
            bi_size = struct.unpack_from("<I", self.data, off)[0]
            compression = struct.unpack_from("<I", self.data, off + 16)[0]
            if bi_size == 40 and compression == 0 and bitcount == 32:
                dibs.append((off, compression, bitcount))
        self.assertTrue(dibs, "res/dongdong.ico 至少要有一帧 BMP/DIB（compression=0 且 bitCount=32）")

    def test_required_sizes_present(self):
        dims = {dim for dim, _bc, _sz, _off in self.frames}
        for dim in (16, 32, 48):
            self.assertIn(dim, dims, "res/dongdong.ico 缺少 %d 尺寸帧" % dim)
