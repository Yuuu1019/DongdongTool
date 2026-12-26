"""剪贴板内容库测试（第 93 轮）。

不碰真实剪贴板：所有 Win32 写入都 mock 掉，只验证数据管理与分发逻辑。
图片 DIB 转换用真实 QImage 生成一张小图验证字节结构。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import clipboard_store as cs  # noqa: E402
from core.config import Config  # noqa: E402


class ClipBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}

    def _file(self, name="a.txt", content="hello"):
        p = Path(self.tmp.name) / name
        p.write_text(content, encoding="utf-8")
        return str(p)


class TestLibrary(ClipBase):
    def test_add_text_and_list(self):
        ok, msg, item = cs.add_text("话术", "你好\n世界")
        self.assertTrue(ok, msg)
        items = cs.list_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "你好\n世界")
        self.assertEqual(cs.get_item(item["id"])["name"], "话术")

    def test_add_empty_text_rejected(self):
        ok, _msg, _item = cs.add_text("空", "   ")
        self.assertFalse(ok)

    def test_remove_item(self):
        _ok, _msg, item = cs.add_text("x", "y")
        ok, _m = cs.remove_item(item["id"])
        self.assertTrue(ok)
        self.assertEqual(cs.list_items(), [])

    def test_add_image_copies_file(self):
        src = self._file("pic.png", "not-a-real-png")
        ok, msg, item = cs.add_image("图", src)
        self.assertTrue(ok, msg)
        self.assertTrue(os.path.exists(item["file"]))
        self.assertNotEqual(item["file"], src, "应复制进库，原图移动不影响")
        os.unlink(src)
        self.assertTrue(os.path.exists(cs.get_item(item["id"])["file"]))

    def test_add_missing_image_rejected(self):
        ok, _msg, _item = cs.add_image("x", str(Path(self.tmp.name) / "nope.png"))
        self.assertFalse(ok)

    def test_add_files_filters_missing(self):
        a = self._file("a.txt")
        ok, _msg, item = cs.add_files("两个", [a, str(Path(self.tmp.name) / "gone")])
        self.assertTrue(ok)
        self.assertEqual(item["paths"], [os.path.abspath(a)])

    def test_add_files_all_missing(self):
        ok, _msg, _item = cs.add_files("x", [str(Path(self.tmp.name) / "gone")])
        self.assertFalse(ok)


class TestApply(ClipBase):
    def test_apply_text(self):
        _ok, _msg, item = cs.add_text("问候", "hi")
        with patch.object(cs, "_set_text", return_value=(True, "")) as put:
            ok, msg = cs.apply_item(item["id"])
        self.assertTrue(ok, msg)
        put.assert_called_once_with("hi")
        self.assertIn("问候", msg)

    def test_apply_files(self):
        a = self._file("a.txt")
        _ok, _msg, item = cs.add_files("附件", [a])
        with patch.object(cs, "_set_files", return_value=(True, "")) as put:
            ok, msg = cs.apply_item(item["id"])
        self.assertTrue(ok, msg)
        self.assertEqual(put.call_args.args[0], [os.path.abspath(a)])
        self.assertIn("1 个文件", msg)

    def test_apply_image(self):
        src = self._file("pic.png", "x")
        _ok, _msg, item = cs.add_image("图", src)
        with patch.object(cs, "_set_image", return_value=(True, "")) as put:
            ok, msg = cs.apply_item(item["id"])
        self.assertTrue(ok, msg)
        put.assert_called_once()
        self.assertIn("图片", msg)

    def test_apply_missing_item(self):
        ok, msg = cs.apply_item("nope")
        self.assertFalse(ok)
        self.assertIn("不存在", msg)

    def test_apply_reports_clipboard_failure(self):
        _ok, _msg, item = cs.add_text("x", "y")
        with patch.object(cs, "_set_text", return_value=(False, "被占用")):
            ok, msg = cs.apply_item(item["id"])
        self.assertFalse(ok)
        self.assertIn("被占用", msg)


class TestPayloads(ClipBase):
    def test_set_files_builds_dropfiles(self):
        with patch.object(cs, "_put", return_value=(True, "")) as put:
            cs._set_files([r"C:\a.txt", r"C:\b.txt"])
        fmt, payload = put.call_args.args
        self.assertEqual(fmt, cs.CF_HDROP)
        self.assertEqual(payload[:4], (20).to_bytes(4, "little"))
        self.assertEqual(payload[16:20], (1).to_bytes(4, "little"), "fWide=1")
        text = payload[20:].decode("utf-16-le")
        self.assertIn(r"C:\a.txt", text)
        self.assertTrue(text.endswith("\0\0"))

    def test_dib_header(self):
        try:
            from PySide6.QtGui import QImage
        except Exception:                              # noqa: BLE001
            self.skipTest("PySide6 不可用")
        p = Path(self.tmp.name) / "dot.png"
        img = QImage(3, 2, QImage.Format_ARGB32)
        img.fill(0xFF112233)
        self.assertTrue(img.save(str(p)))
        ok, payload = cs._dib_from_image(str(p))
        self.assertTrue(ok, payload)
        import struct
        w, h, planes, bpp = struct.unpack("<iiHH", payload[4:16])
        # ★ 24bpp：32bpp 带 alpha 的 DIB 在微信/部分 Office 里会粘成透明空白
        self.assertEqual((w, h, planes, bpp), (3, 2, 1, 24))
        out_row = ((3 * 3 + 3) // 4) * 4          # 行 4 字节对齐 = 12
        self.assertEqual(len(payload), 40 + out_row * 2)
        # 颜色是 0x112233 → B=0x33,G=0x22,R=0x11，第一行必须非全零
        self.assertEqual(payload[40:43], bytes([0x33, 0x22, 0x11]))

    def test_dib_rejects_broken_file(self):
        p = Path(self.tmp.name) / "bad.png"
        p.write_bytes(b"not an image")
        idx_ok, payload = cs._dib_from_image(str(p))
        self.assertFalse(idx_ok)
        self.assertIn("无法读取", payload)


if __name__ == "__main__":
    unittest.main()


class TestDescribeAndPreview(unittest.TestCase):
    """列表不再把「· 文本：」这类类型词塞进标题（第 94 轮）。"""

    def test_text_describe_is_name_only(self):
        item = {"kind": cs.KIND_TEXT, "name": "话术", "text": "你好"}
        self.assertEqual(cs.describe(item), "话术")

    def test_text_preview_summarizes(self):
        item = {"kind": cs.KIND_TEXT, "name": "x", "text": "第一行\n第二行"}
        self.assertEqual(cs.preview(item), "第一行 第二行")

    def test_long_preview_truncated(self):
        item = {"kind": cs.KIND_TEXT, "name": "x", "text": "字" * 100}
        prev = cs.preview(item)
        self.assertEqual(len(prev), 61)
        self.assertTrue(prev.endswith("…"))

    def test_files_preview(self):
        item = {"kind": cs.KIND_FILES, "name": "包", "paths": [r"C:/a.txt", r"C:/b.txt"]}
        self.assertIn("2 个文件", cs.preview(item))

    def test_image_preview_uses_display_name(self):
        item = {"kind": cs.KIND_IMAGE, "name": "图", "file": r"C:/x/pic.png"}
        self.assertEqual(cs.preview(item), "图.png")
        item["orig_name"] = "原图 名字.png"
        self.assertEqual(cs.preview(item), "原图 名字.png")


class TestEdit(ClipBase):
    def test_update_text(self):
        _ok, _m, item = cs.add_text("旧", "旧内容")
        ok, msg = cs.update_text(item["id"], "新", "新内容")
        self.assertTrue(ok, msg)
        saved = cs.get_item(item["id"])
        self.assertEqual((saved["name"], saved["text"]), ("新", "新内容"))

    def test_update_text_rejects_empty(self):
        _ok, _m, item = cs.add_text("x", "y")
        ok, _msg = cs.update_text(item["id"], "x", "   ")
        self.assertFalse(ok)

    def test_rename_item(self):
        _ok, _m, item = cs.add_files("旧名", [self._file()])
        ok, msg = cs.rename_item(item["id"], "新名")
        self.assertTrue(ok, msg)
        self.assertEqual(cs.get_item(item["id"])["name"], "新名")

    def test_rename_rejects_blank(self):
        _ok, _m, item = cs.add_text("x", "y")
        ok, _msg = cs.rename_item(item["id"], "  ")
        self.assertFalse(ok)


class TestBitmapFromDib(unittest.TestCase):
    """CF_BITMAP 必须是标准 DDB，不能是 1bpp 或 DIB section（第 97 轮）。"""

    def test_creates_usable_bitmap(self):
        import ctypes
        try:
            k32, u32, g32 = cs._win32()
        except Exception:                          # noqa: BLE001
            self.skipTest("非 Windows")
        from PySide6.QtGui import QImage
        import tempfile
        p = Path(tempfile.mkdtemp()) / "x.png"
        img = QImage(8, 6, QImage.Format_ARGB32)
        img.fill(0xFF112233)
        self.assertTrue(img.save(str(p)))
        ok, dib = cs._dib_from_image(str(p))
        self.assertTrue(ok, dib)
        hb = cs._hbitmap_from_dib(u32, g32, dib)
        self.assertTrue(hb, "应能创建 DDB")

        class BITMAP(ctypes.Structure):
            _fields_ = [("bmType", ctypes.c_long), ("bmWidth", ctypes.c_long),
                        ("bmHeight", ctypes.c_long),
                        ("bmWidthBytes", ctypes.c_long),
                        ("bmPlanes", ctypes.c_ushort),
                        ("bmBitsPixel", ctypes.c_ushort),
                        ("bmBits", ctypes.c_void_p)]

        bm = BITMAP()
        g32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        g32.GetObjectW(hb, ctypes.sizeof(BITMAP), ctypes.byref(bm))
        self.assertEqual((bm.bmWidth, bm.bmHeight), (8, 6))
        self.assertGreaterEqual(bm.bmBitsPixel, 24, "不能掉成 1bpp")
        g32.DeleteObject(hb)


class TestOriginalImageName(unittest.TestCase):
    """粘贴出去的文件名必须是原文件名，不能是库里的 id.png（第 100 轮）。"""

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

    def test_add_image_remembers_original_name(self):
        src = Path(self.tmp.name) / "屏幕截图 2026-06-24 194309.png"
        src.write_bytes(b"x")
        ok, _msg, item = cs.add_image("随便起的名字", str(src))
        self.assertTrue(ok)
        self.assertEqual(item["orig_name"], "屏幕截图 2026-06-24 194309.png")

    def test_drop_file_keeps_original_name(self):
        src = Path(self.tmp.name) / "原图.png"
        src.write_bytes(b"png-bytes")
        _ok, _m, item = cs.add_image("x", str(src))
        drop = cs._drop_file_for(item)
        self.assertEqual(os.path.basename(drop), "原图.png")
        self.assertTrue(os.path.exists(drop))
        # 二次调用复用，不重复复制
        self.assertEqual(cs._drop_file_for(item), drop)

    def test_apply_image_passes_drop_path(self):
        src = Path(self.tmp.name) / "封面.png"
        src.write_bytes(b"png-bytes")
        _ok, _m, item = cs.add_image("x", str(src))
        with patch.object(cs, "_set_image", return_value=(True, "")) as put:
            cs.apply_item(item["id"])
        args = put.call_args.args
        self.assertEqual(os.path.basename(args[1]), "封面.png")

    def test_illegal_chars_sanitized(self):
        src = Path(self.tmp.name) / "a.png"
        src.write_bytes(b"x")
        _ok, _m, item = cs.add_image("x", str(src))
        item["orig_name"] = 'bad:name?.png'
        drop = cs._drop_file_for(item)
        self.assertEqual(os.path.basename(drop), "bad_name_.png")
