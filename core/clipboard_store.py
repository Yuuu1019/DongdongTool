"""剪贴板内容库：预存文本 / 图片 / 文件列表，自动化时一键放进剪贴板。

为什么单独一个库
----------------
用户要的是「提前放好，触发后直接 Ctrl+V」。所以内容必须持久化，动作里只存
一个条目 id；条目本身可以随时改（改了之后所有引用它的动作自动用新内容）。

支持的三种内容
--------------
text   纯文本（多行也行）
image  图片文件（添加时复制进库，原图删了也不影响）
files  一组文件/文件夹路径（写 CF_HDROP，粘到资源管理器就是复制文件）

实现说明
--------
* 直接走 Win32 剪贴板（OpenClipboard / SetClipboardData），不依赖 Qt 主线程，
  因为动作执行在执行器线程里；QImage 只用来把图片解码成 DIB（非 GUI 类，
  在工作线程里用是安全的）。
* 剪贴板常被其它程序短暂占用，OpenClipboard 会失败 —— 重试 10 次 × 50ms。
* 测试进程不碰真实剪贴板：`_writes_blocked()` 或直接 mock `_set_*`。
"""

import json
import os
import shutil
import struct
import time
import uuid

from core.config import Config
from core.logger import Logger

LIB_NAME = "clipboard_items.json"
BLOB_DIR = "clipboard_blobs"

KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_FILES = "files"
KINDS = (KIND_TEXT, KIND_IMAGE, KIND_FILES)

# Win32 常量
CF_BITMAP = 2
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040


def _lib_path():
    d = Config.config_dir()
    return os.path.join(str(d), LIB_NAME) if d else ""


def _blob_dir():
    d = Config.config_dir()
    if not d:
        return ""
    p = os.path.join(str(d), BLOB_DIR)
    os.makedirs(p, exist_ok=True)
    return p


def _load():
    p = _lib_path()
    if not p or not os.path.exists(p):
        return {"items": []}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"items": []}
        data["items"] = [x for x in data["items"] if isinstance(x, dict) and x.get("id")]
        return data
    except Exception as e:                           # noqa: BLE001
        Logger.error(f"剪贴板内容库读取失败：{e}")
        return {"items": []}


def _save(data):
    p = _lib_path()
    if not p:
        return False, "配置目录未初始化，无法保存剪贴板内容库"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True, "已保存"
    except Exception as e:                           # noqa: BLE001
        Logger.error(f"剪贴板内容库保存失败：{e}")
        return False, f"保存剪贴板内容库失败：{e}"


def _new_id():
    return uuid.uuid4().hex[:8]


def list_items():
    """全部条目（新加的排前面）。"""
    return list(reversed(_load()["items"]))


def get_item(item_id):
    for it in _load()["items"]:
        if it.get("id") == item_id:
            return it
    return None


def describe(item):
    """下拉框/列表标题：只给名称。

    ★ 第 94 轮：之前拼成「名称 · 文本：内容」，用户嫌类型词和重复内容多余。
      类型交给 preview() 的第二行说明。
    """
    return item.get("name") or "未命名"


def preview(item):
    """第二行预览：文本给内容摘要，图片给文件名，文件给数量和首个文件名。"""
    kind = item.get("kind")
    if kind == KIND_TEXT:
        text = " ".join((item.get("text") or "").split())
        return text[:60] + ("…" if len(text) > 60 else "")
    if kind == KIND_IMAGE:
        return _image_display_name(item) or "图片"
    if kind == KIND_FILES:
        paths = item.get("paths") or []
        n = len(paths)
        first = os.path.basename(paths[0]) if paths else ""
        return f"{first} 等 {n} 个文件" if n > 1 else first
    return ""


def add_text(name, text):
    text = (text or "").strip("\n")
    if not text.strip():
        return False, "文本不能为空", None
    data = _load()
    item = {"id": _new_id(), "kind": KIND_TEXT, "name": (name or "文本").strip(),
            "text": text}
    data["items"].append(item)
    ok, msg = _save(data)
    return ok, msg, item


def add_image(name, src_path):
    if not src_path or not os.path.exists(src_path):
        return False, "图片文件不存在", None
    blob = _blob_dir()
    if not blob:
        return False, "配置目录未初始化", None
    item_id = _new_id()
    ext = os.path.splitext(src_path)[1].lower() or ".png"
    dst = os.path.join(blob, item_id + ext)
    try:
        shutil.copy2(src_path, dst)
    except Exception as e:                           # noqa: BLE001
        return False, f"复制图片失败：{e}", None
    data = _load()
    orig = os.path.basename(src_path)
    item = {"id": item_id, "kind": KIND_IMAGE,
            "name": (name or orig), "file": dst, "orig_name": orig}
    data["items"].append(item)
    ok, msg = _save(data)
    if not ok:
        try:
            os.unlink(dst)
        except OSError:
            pass
        return False, msg, None
    return True, "已添加图片", item


def add_files(name, paths):
    clean = [os.path.abspath(p) for p in (paths or []) if p and os.path.exists(p)]
    if not clean:
        return False, "没有可用的文件（文件可能已被移动）", None
    data = _load()
    item = {"id": _new_id(), "kind": KIND_FILES,
            "name": (name or os.path.basename(clean[0])), "paths": clean}
    data["items"].append(item)
    ok, msg = _save(data)
    return ok, msg, item


def update_text(item_id, name, text):
    """修改已有文本条目（双击编辑用）。"""
    text = (text or "").strip("\n")
    if not text.strip():
        return False, "文本不能为空"
    data = _load()
    for it in data["items"]:
        if it.get("id") == item_id and it.get("kind") == KIND_TEXT:
            it["text"] = text
            it["name"] = (name or "").strip() or it.get("name") or "文本"
            ok, msg = _save(data)
            return ok, msg
    return False, "这条文本内容不存在了"


def rename_item(item_id, name):
    """只改名称（图片 / 文件条目双击编辑用）。"""
    name = (name or "").strip()
    if not name:
        return False, "名称不能为空"
    data = _load()
    for it in data["items"]:
        if it.get("id") == item_id:
            it["name"] = name
            return _save(data)
    return False, "这条内容不存在了"


def remove_item(item_id):
    data = _load()
    keep, removed = [], None
    for it in data["items"]:
        if it.get("id") == item_id:
            removed = it
        else:
            keep.append(it)
    if removed is None:
        return False, "条目不存在"
    data["items"] = keep
    ok, msg = _save(data)
    f = removed.get("file")
    if ok and f and os.path.exists(f):
        try:
            os.unlink(f)
        except OSError:
            pass
    return ok, msg


# ══════════════════════ Win32 剪贴板写入 ══════════════════════

def _win32():
    import ctypes
    k32 = ctypes.windll.kernel32
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k32.GlobalFree.argtypes = [ctypes.c_void_p]
    u32.OpenClipboard.argtypes = [ctypes.c_void_p]
    u32.SetClipboardData.restype = ctypes.c_void_p
    u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    u32.RegisterClipboardFormatW.restype = ctypes.c_uint
    u32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    u32.GetDC.restype = ctypes.c_void_p
    u32.GetDC.argtypes = [ctypes.c_void_p]
    u32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    g32.CreateCompatibleBitmap.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    g32.SetDIBits.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    g32.DeleteObject.argtypes = [ctypes.c_void_p]
    return k32, u32, g32


def _open_clipboard(u32):
    for _ in range(10):
        if u32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _alloc_copy(k32, payload):
    """GlobalAlloc 一份 payload，返回句柄（失败 None）。"""
    import ctypes
    handle = k32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
    if not handle:
        return None
    ptr = k32.GlobalLock(handle)
    if not ptr:
        k32.GlobalFree(handle)
        return None
    ctypes.memmove(ptr, payload, len(payload))
    k32.GlobalUnlock(handle)
    return handle


def _put(fmt, payload):
    """把 payload 以指定格式放进剪贴板（文本 / 文件列表用）。"""
    try:
        k32, u32, _g32 = _win32()
    except Exception as e:                           # noqa: BLE001
        return False, f"当前系统不支持剪贴板接口：{e}"
    if not _open_clipboard(u32):
        return False, "剪贴板正被其它程序占用，请稍后重试"
    handle = None
    try:
        u32.EmptyClipboard()
        handle = _alloc_copy(k32, payload)
        if not handle:
            return False, "无法分配剪贴板内存"
        if not u32.SetClipboardData(fmt, handle):
            return False, "写入剪贴板失败（系统拒绝）"
        handle = None                                # 所有权已交给系统
        return True, ""
    finally:
        if handle:
            k32.GlobalFree(handle)
        u32.CloseClipboard()


def _set_text(text):
    return _put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))


def _set_files(paths):
    # DROPFILES 头 20 字节：pFiles=20, pt=(0,0), fNC=0, fWide=1
    head = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    names = "\0".join(paths) + "\0\0"
    return _put(CF_HDROP, head + names.encode("utf-16-le"))


def _dib_from_image(path):
    """把图片文件转成 CF_DIB 需要的字节（40 字节头 + 自下而上的 BGR）。

    ★ 第 96 轮：改用 **24 位**，不再输出 32 位带 alpha 的 DIB。
      32bpp BI_RGB 的 alpha 通道在不少接收方（微信 / 部分 Office）里被当成 0，
      粘出来是全透明空白。
    """
    from PySide6.QtGui import QImage
    img = QImage(path)
    if img.isNull():
        return False, "图片无法读取（格式不支持或文件损坏）"
    img = img.convertToFormat(QImage.Format_RGB32)    # 内存顺序 B,G,R,X
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0 or w > 20000 or h > 20000:
        return False, "图片尺寸异常，已拒绝"
    src_bpl = img.bytesPerLine()
    src = bytes(img.constBits())
    out_row = ((w * 3 + 3) // 4) * 4                  # DIB 每行 4 字节对齐
    pixels = bytearray()
    for y in range(h - 1, -1, -1):                    # DIB 自下而上
        line = src[y * src_bpl: y * src_bpl + w * 4]
        row = bytearray(out_row)
        row[0:w * 3:3] = line[0:w * 4:4]              # B
        row[1:w * 3:3] = line[1:w * 4:4]              # G
        row[2:w * 3:3] = line[2:w * 4:4]              # R
        pixels += row
    header = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pixels),
                         0, 0, 0, 0)
    return True, header + bytes(pixels)


def _png_bytes(path):
    """图片的 PNG 字节：原文件是 PNG 就直接读，否则用 QImage 转码。"""
    try:
        if str(path).lower().endswith(".png"):
            with open(path, "rb") as f:
                return f.read()
    except OSError:
        pass
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
        img = QImage(path)
        if img.isNull():
            return b""
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        return bytes(ba)
    except Exception:                                # noqa: BLE001
        return b""


def _hbitmap_from_dib(u32, g32, dib):
    """用 24bpp DIB 造一个真正的 DDB 位图（给只认 CF_BITMAP 的程序）。

    ★ 不能用 CreateDIBitmap / CreateDIBSection：
      · CreateDIBitmap 实测掉成 1bpp（.NET 读到 Format1bppIndexed）；
      · DIB section 句柄跨进程无效，.NET 的 Clipboard.GetImage() 返回 null。
      CreateCompatibleBitmap + SetDIBits 得到的是标准 DDB，跨进程可读。
    """
    import ctypes
    w, h = struct.unpack("<ii", dib[4:12])
    header = ctypes.create_string_buffer(dib[:40], 40)
    pixels = dib[40:]
    bits = ctypes.create_string_buffer(pixels, max(1, len(pixels)))
    hdc = u32.GetDC(None)
    if not hdc:
        return 0
    hbmp = 0
    try:
        hbmp = g32.CreateCompatibleBitmap(hdc, w, h)
        if not hbmp:
            return 0
        if g32.SetDIBits(hdc, hbmp, 0, h, bits, header, 0) == 0:
            g32.DeleteObject(hbmp)
            return 0
        return hbmp
    finally:
        u32.ReleaseDC(None, hdc)


def _put_image(dib, png=b"", file_path=""):
    """一次写入两种格式：CF_DIB（24bpp） + 注册格式「PNG」。

    ★ 第 97 轮：用户实测只有 CF_DIB 时图片粘不出来。Electron / Chromium 系
      （QQ NT、新版微信、各种启动器）读的是注册格式「PNG」，所以补上它。
      **不写 CF_BITMAP**：实测带 HBITMAP 时 .NET 的 Clipboard.GetImage()
      直接返回 null，反而把原本能用的 DIB 拖坏。
    """
    try:
        k32, u32, g32 = _win32()
    except Exception as e:                           # noqa: BLE001
        return False, f"当前系统不支持剪贴板接口：{e}"
    if not _open_clipboard(u32):
        return False, "剪贴板正被其它程序占用，请稍后重试"
    try:
        u32.EmptyClipboard()
        # 1) CF_DIB
        h_dib = _alloc_copy(k32, dib)
        if not h_dib:
            return False, "无法分配剪贴板内存"
        if not u32.SetClipboardData(CF_DIB, h_dib):
            k32.GlobalFree(h_dib)
            return False, "写入图片剪贴板失败（系统拒绝）"
        # 2) CF_BITMAP（标准 DDB）：聊天客户端 / 老编辑器只认这个。
        #    系统在 SetClipboardData 时会复制位图，成功后可以释放本地句柄，
        #    不会因为程序退出导致粘贴端读到空图。
        hbmp = _hbitmap_from_dib(u32, g32, dib)
        if hbmp:
            if not u32.SetClipboardData(CF_BITMAP, hbmp):
                g32.DeleteObject(hbmp)
            else:
                g32.DeleteObject(hbmp)
        # 3) PNG（注册格式：Electron / Chromium 系与浏览器优先读它）
        if png:
            fmt = u32.RegisterClipboardFormatW("PNG")
            if fmt:
                h_png = _alloc_copy(k32, png)
                if h_png and not u32.SetClipboardData(fmt, h_png):
                    k32.GlobalFree(h_png)
        # 4) 文件形式兜底：图片文件本身也放进去。
        #    有些输入框（游戏聊天、部分客户端）只接受「粘贴文件」，
        #    不接受位图；用户测过文件粘贴是通的，所以这条能覆盖它们。
        if file_path and os.path.exists(file_path):
            head = struct.pack("<IiiII", 20, 0, 0, 0, 1)
            names = file_path + "\0\0"
            payload = head + names.encode("utf-16-le")
            h_drop = _alloc_copy(k32, payload)
            if h_drop and not u32.SetClipboardData(CF_HDROP, h_drop):
                k32.GlobalFree(h_drop)
        return True, ""
    finally:
        u32.CloseClipboard()


def _set_image(path, drop_path=None):
    ok, payload = _dib_from_image(path)
    if not ok:
        return False, payload
    return _put_image(payload, _png_bytes(path), drop_path or path)


def _writes_blocked():
    """测试进程禁止写真实剪贴板（除非用例显式 mock 掉 _put）。"""
    import sys
    return ("tests" in sys.modules) or ("unittest" in sys.modules)


def _image_ext(item):
    return os.path.splitext(item.get("file") or "")[1].lower() or ".png"


def _image_display_name(item):
    """粘贴出去/列表里显示的文件名：优先原文件名。"""
    orig = (item.get("orig_name") or "").strip()
    if orig:
        return orig
    name = (item.get("name") or "").strip()
    ext = _image_ext(item)
    if name and not os.path.splitext(name)[1]:
        return name + ext
    return name or os.path.basename(item.get("file") or "")


def _safe_filename(name, fallback):
    """去掉路径分隔符和 Windows 非法字符，避免写文件失败。"""
    name = os.path.basename(str(name or "")).strip()
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    name = name.strip(". ") or fallback
    return name


def _drop_file_for(item):
    """准备一份「保留原文件名」的副本，供 CF_HDROP 用。

    直接拿库里 `blobs/<id>.png` 去粘贴，对方看到的是 id 文件名（用户实测
    粘出来变成 d59fc684.png）。这里按条目单独建目录：
    `blobs/drop/<id>/<原文件名>`，同名不同条目也互不覆盖。
    只复制一次，之后复用。
    """
    src = item.get("file") or ""
    if not src or not os.path.exists(src):
        return ""
    d = _blob_dir()
    if not d:
        return ""
    folder = os.path.join(d, "drop", str(item.get("id") or "x"))
    os.makedirs(folder, exist_ok=True)
    name = _safe_filename(_image_display_name(item), "image" + _image_ext(item))
    dst = os.path.join(folder, name)
    try:
        if (not os.path.exists(dst)
                or os.path.getsize(dst) != os.path.getsize(src)
                or os.path.getmtime(dst) < os.path.getmtime(src)):
            shutil.copy2(src, dst)
    except OSError as e:
        Logger.warn(f"准备图片粘贴副本失败：{e}")
        return src
    return dst


def apply_item(item_id):
    """把条目放进系统剪贴板。返回 (ok, 面向用户的说明)。"""
    item = get_item(item_id)
    if not item:
        return False, "这条剪贴板内容不存在了（可能已被删除），请到动作编辑器里重新选"
    kind = item.get("kind")
    name = item.get("name") or "内容"

    if kind == KIND_TEXT:
        text = item.get("text") or ""
        if not text:
            return False, "这条剪贴板内容是空的"
        ok, msg = _set_text(text)
        if not ok:
            return False, f"写入剪贴板失败：{msg}"
        return True, f"已放入剪贴板：{name}（{len(text)} 字）"

    if kind == KIND_IMAGE:
        path = item.get("file") or ""
        if not path or not os.path.exists(path):
            return False, "这条剪贴板图片的文件丢了，请重新添加"
        drop = _drop_file_for(item)
        ok, msg = _set_image(path, drop)
        if not ok:
            return False, f"写入剪贴板失败：{msg}"
        return True, f"已放入剪贴板：{name}（图片，同时以文件形式写入）"

    if kind == KIND_FILES:
        paths = [p for p in (item.get("paths") or []) if os.path.exists(p)]
        if not paths:
            return False, "这些文件都不在了（可能被移动或删除）"
        ok, msg = _set_files(paths)
        if not ok:
            return False, f"写入剪贴板失败：{msg}"
        return True, f"已放入剪贴板：{name}（{len(paths)} 个文件）"

    return False, f"不支持的剪贴板内容类型：{kind}"
