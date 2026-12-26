"""
系统设置层测试：分辨率解析、显示模式查找（mock Win32，不接触真实显示器）
"""

import ast
import ctypes
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import sys_settings  # noqa: E402
from core.sys_settings import (  # noqa: E402
    parse_resolution, get_current_resolution, _find_mode, set_resolution,
    preferred_hz, set_icc,
)


def _enter_production_like(testcase):
    """让被测代码认为当前是生产进程（main.py 启动），从而走真实写入分支。

    ★ 第 51 轮加了「测试进程硬隔离」（core.sys_settings.write_blocked_reason）：
      unittest 进程里 set_resolution / set_icc 一律被拦，不碰真实显示器。
      本文件里测「真实分支」的用例必须显式声明自己是生产进程形态。
      写入接口本身仍由各用例 mock，所以这里不会真的改显示器。
    """
    patcher = patch.object(sys, "argv", ["main.py"])
    patcher.start()
    testcase.addCleanup(patcher.stop)
    # 直接 python tests/test_x.py 跑单文件时，__main__.__file__ 会挂在 tests/ 下，
    # 硬隔离会把用例自己判成测试进程；这里一并伪装成生产入口。
    main_mod = sys.modules.get("__main__")
    if main_mod is not None:
        p2 = patch.dict(main_mod.__dict__, {"__file__": "main.py"})
        p2.start()
        testcase.addCleanup(p2.stop)

    # ★ 第 60 轮：tests/__init__.py 现在会在 import 时设 DONGYU_TEST_MODE=1
    #   做进程级兜底（防泄漏的 argv 补丁绕过闸）。要测「真实写入分支」就
    #   必须显式把这个标记摘掉，并且 patch.dict 会保证 cleanup 时原样还回去。
    env_patcher = patch.dict(os.environ, {}, clear=False)
    env_patcher.start()
    testcase.addCleanup(env_patcher.stop)
    os.environ.pop("DONGYU_TEST_MODE", None)


class TestParseResolution(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_resolution("1920x1080"), (1920, 1080))
        self.assertEqual(parse_resolution(" 2560X1440 "), (2560, 1440))

    def test_invalid(self):
        for bad in ["", "abc", "1920", "1920x", "x1080", "1920x1080x60",
                    "0x0", "-1x100", "1920.5x1080"]:
            self.assertIsNone(parse_resolution(bad), bad)


class TestDevMode(unittest.TestCase):
    def test_devmode_size_sane(self):
        size = ctypes.sizeof(sys_settings.DEVMODE)
        # 结构体大小应在合理范围（64 位 Windows 上约 220 字节）
        self.assertGreater(size, 100)
        self.assertLess(size, 1024)


class _FakeUser32:
    """模拟 EnumDisplaySettingsW：按索引返回预设模式"""
    MODES = [
        {"w": 2560, "h": 1440, "hz": 165, "bpp": 32},
        {"w": 1920, "h": 1080, "hz": 60, "bpp": 32},
        {"w": 1920, "h": 1080, "hz": 144, "bpp": 32},
        {"w": 1440, "h": 1080, "hz": 165, "bpp": 32},
    ]

    def __init__(self):
        self.calls = []

    def EnumDisplaySettingsW(self, name, idx, ptr):
        self.calls.append((name, idx))
        if idx == -1:   # 当前模式
            m = self.MODES[0]
        elif 0 <= idx < len(self.MODES):
            m = self.MODES[idx]
        else:
            return 0
        dm = ctypes.cast(ptr, ctypes.POINTER(sys_settings.DEVMODE)).contents
        dm.dmPelsWidth = m["w"]
        dm.dmPelsHeight = m["h"]
        dm.dmDisplayFrequency = m["hz"]
        dm.dmBitsPerPel = m["bpp"]
        return 1

    def ChangeDisplaySettingsW(self, ptr, flags):
        dm = ctypes.cast(ptr, ctypes.POINTER(sys_settings.DEVMODE)).contents
        self.calls.append(("change", dm.dmPelsWidth, dm.dmPelsHeight,
                           dm.dmDisplayFrequency, dm.dmFields))
        return 0   # DISP_CHANGE_SUCCESSFUL


class TestResolutionWithMock(unittest.TestCase):
    def setUp(self):
        _enter_production_like(self)
        self.fake = _FakeUser32()
        patcher = patch.object(sys_settings.ctypes.windll, "user32", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_get_current_resolution(self):
        cur = get_current_resolution()
        self.assertEqual(cur, {"w": 2560, "h": 1440, "hz": 165, "bpp": 32})

    def test_find_mode_exact(self):
        mode = _find_mode(1920, 1080, 144)
        self.assertEqual(mode["hz"], 144)
        self.assertEqual(mode["w"], 1920)

    def test_find_mode_hz_fallback(self):
        # 指定了不存在的刷新率 → 回退到同分辨率的第一个模式
        mode = _find_mode(1920, 1080, 999)
        self.assertIsNotNone(mode)
        self.assertEqual((mode["w"], mode["h"]), (1920, 1080))

    def test_find_mode_not_supported(self):
        self.assertIsNone(_find_mode(9999, 9999))

    def test_set_resolution_success(self):
        ok, msg = set_resolution(1920, 1080, 144)
        self.assertTrue(ok)
        self.assertIn("1920x1080", msg)
        change = [c for c in self.fake.calls if c[0] == "change"]
        self.assertEqual(len(change), 1)
        self.assertEqual((change[0][1], change[0][2], change[0][3]),
                         (1920, 1080, 144))
        # dmFields 必须包含 DM_PELSWIDTH|DM_PELSHEIGHT|DM_DISPLAYFREQUENCY|DM_BITSPERPEL
        self.assertEqual(change[0][4],
                         0x80000 | 0x100000 | 0x400000 | 0x40000)

    def test_set_resolution_unsupported(self):
        ok, msg = set_resolution(9999, 9999)
        self.assertFalse(ok)
        self.assertIn("不支持", msg)

    def test_read_failure_returns_none_not_default(self):
        """读取失败必须返回 None，不允许用默认值冒充真实状态"""
        class DeadUser32:
            def EnumDisplaySettingsW(self, *a):
                return 0

        with patch.object(sys_settings.ctypes.windll, "user32", DeadUser32()):
            self.assertIsNone(get_current_resolution())
            self.assertIsNone(_find_mode(1920, 1080))


class TestPreferredHz(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeUser32()
        patcher = patch.object(sys_settings.ctypes.windll, "user32", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_prefers_current_hz_when_supported(self):
        # 目标分辨率支持当前刷新率时，沿用当前值
        self.assertEqual(preferred_hz(2560, 1440, 165), 165)

    def test_falls_back_to_max_when_current_unsupported(self):
        # 当前刷新率在该分辨率下不支持 → 取最高（144），而非最低（60）
        self.assertEqual(preferred_hz(1920, 1080, 165), 144)

    def test_returns_explicit_when_available(self):
        self.assertEqual(preferred_hz(1920, 1080, 60), 60)

    def test_unsupported_resolution_returns_none(self):
        self.assertIsNone(preferred_hz(9999, 9999, 60))


class TestSetResolutionPreservesRefresh(unittest.TestCase):
    """★ 回归：hz=None 绝不能把高刷显示器降级到 60Hz（正是用户报告的故障）。

    旧实现：set_resolution(w, h) 不传 hz，_find_mode 命中枚举到的第一个模式
    （本 mock 中 1920x1080 的第一个是 60Hz），于是被静默降到 60Hz。
    """

    def setUp(self):
        _enter_production_like(self)
        self.fake = _FakeUser32()
        patcher = patch.object(sys_settings.ctypes.windll, "user32", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_hz_none_picks_max_not_lowest(self):
        # 当前 2560x1440@165；目标是 1920x1080（不支持 165）→ 应取该分辨率最高 144Hz
        ok, msg = set_resolution(1920, 1080)
        self.assertTrue(ok)
        change = [c for c in self.fake.calls if c[0] == "change"]
        self.assertEqual(len(change), 1)
        self.assertEqual(change[0][3], 144,
                         "hz=None 不应把刷新率降到 60Hz（此处应取 144Hz 最高）")
        self.assertIn("1920x1080@144Hz", msg)

    def test_hz_none_keeps_current_when_supported(self):
        ok, msg = set_resolution(2560, 1440)
        self.assertTrue(ok)
        change = [c for c in self.fake.calls if c[0] == "change"]
        self.assertEqual(change[0][3], 165, "应沿用当前 165Hz")

    def test_unsupported_still_reports_failure(self):
        ok, msg = set_resolution(9999, 9999)
        self.assertFalse(ok)
        self.assertIn("不支持", msg)


class _FakeUser32FailChange(_FakeUser32):
    """ChangeDisplaySettingsW 返回非 0（失败），用于验证报错去术语化。"""
    def ChangeDisplaySettingsW(self, ptr, flags):
        dm = ctypes.cast(ptr, ctypes.POINTER(sys_settings.DEVMODE)).contents
        self.calls.append(("change", dm.dmPelsWidth, dm.dmPelsHeight,
                           dm.dmDisplayFrequency, dm.dmFields))
        return 1   # DISP_CHANGE_FAILED


class _FakeGdi32:
    def __init__(self, set_ok=True):
        self.set_ok = set_ok
    def SetICMProfileW(self, hdc, buf):
        return 1 if self.set_ok else 0
    def GetICMProfileW(self, hdc, size_ptr, buf):
        return 0


class _FakeUser32ForICC:
    def __init__(self):
        self.calls = []
    def GetDC(self, hwnd):
        self.calls.append(("GetDC", hwnd))
        return 1
    def ReleaseDC(self, hwnd, hdc):
        self.calls.append(("ReleaseDC", hwnd, hdc))
        return 1
    def PostMessageW(self, *a):
        self.calls.append(("PostMessageW",) + a)
        return 1


class TestFriendlyErrorMessagesSys(unittest.TestCase):
    """★ P4 回归：sys_settings 层面向用户的报错不得含术语（错误码/DC/原始异常），
    且原始细节必须写入日志。"""

    JARGON = ["错误码", " DC", "returncode", "Exception", "Traceback"]

    def setUp(self):
        _enter_production_like(self)

    def _assert_friendly(self, msg):
        self.assertTrue(len(msg) >= 6, f"消息过短：{msg!r}")
        for term in self.JARGON:
            self.assertNotIn(term, msg, f"用户消息泄露术语：{term}（消息={msg!r}）")
        self.assertTrue(any(k in msg for k in ("请", "重试", "检查", "确认", "换")),
                        f"消息缺少可执行建议：{msg!r}")

    def test_set_resolution_failure_friendly_and_logged(self):
        fake = _FakeUser32FailChange()
        with patch.object(sys_settings.ctypes.windll, "user32", fake), \
             patch("core.sys_settings.Logger.error") as log_mock:
            ok, msg = set_resolution(1920, 1080, 144)
        self.assertFalse(ok)
        self._assert_friendly(msg)
        # 原始错误码（1）必须写入日志
        self.assertTrue(log_mock.called)
        logged = " ".join(str(c.args[0]) for c in log_mock.call_args_list if c.args)
        self.assertIn("1", logged)

    def test_set_icc_failure_friendly_and_logged(self):
        user32 = _FakeUser32ForICC()
        gdi32 = _FakeGdi32(set_ok=False)
        with patch.object(sys_settings.ctypes.windll, "user32", user32), \
             patch.object(sys_settings.ctypes.windll, "gdi32", gdi32), \
             patch("core.sys_settings.Logger.error") as log_mock:
            ok, msg = set_icc("C:\\x.icc")
        self.assertFalse(ok)
        self._assert_friendly(msg)
        self.assertNotIn("DC", msg)
        self.assertTrue(log_mock.called)
        logged = " ".join(str(c.args[0]) for c in log_mock.call_args_list if c.args)
        self.assertIn("SetICMProfileW", logged)


class _FakeGdi32ForIccGet:
    """GetICMProfileW 成功返回并写入缓冲区。"""
    def __init__(self, profile=r"C:\Windows\System32\spool\drivers\color\fake.icc"):
        self.profile = profile
        self.calls = []
    def GetICMProfileW(self, hdc, size_ptr, buf):
        self.calls.append(hdc)
        text = self.profile.decode() if isinstance(self.profile, bytes) else self.profile
        buf.value = text
        return 1
    def SetICMProfileW(self, hdc, buf):
        return 1


class TestIccPrototypes(unittest.TestCase):
    """★ 第 35 轮：sys_settings 的 ICC 层与 core/actions.py::_icc_api_ready 对齐。

    1) 64 位原型声明必须存在（GetDC/ReleaseDC/PostMessageW/GetICMProfileW/
       SetICMProfileW），避免句柄截断；
    2) 原型不就绪时 set_icc 必须如实拒绝（返回不支持），不得裸调 Win32；
    3) _init_prototypes 失败必须返回 False 而不是静默吞掉。
    """

    def setUp(self):
        _enter_production_like(self)

    def test_prototypes_declared_for_64bit(self):
        """AST 源码锁：ICC 相关 Win32 函数必须按指针宽度声明。"""
        src = (Path(__file__).resolve().parent.parent
               / "core" / "sys_settings.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        # 形如 user32.GetDC.restype = ctypes.c_void_p
        #   → target = Attribute(attr='restype', value=Attribute(attr='GetDC', ...))
        decls = {}   # (func, attr) -> 等号右边表达式
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if not isinstance(target, ast.Attribute):
                    continue
                inner = target.value
                if not isinstance(inner, ast.Attribute):
                    continue
                decls[(inner.attr, target.attr)] = node.value
        # GetDC：restype 必须是 c_void_p（64 位句柄）
        self.assertIn(("GetDC", "restype"), decls, "GetDC.restype 未声明")
        self.assertEqual(decls[("GetDC", "restype")].attr, "c_void_p")
        self.assertIn(("GetDC", "argtypes"), decls, "GetDC.argtypes 未声明")
        # ReleaseDC(hwnd, hdc)：两个参数都必须是 c_void_p
        self.assertIn(("ReleaseDC", "argtypes"), decls, "ReleaseDC.argtypes 未声明")
        rel = decls[("ReleaseDC", "argtypes")]
        self.assertEqual(len(rel.elts), 2)
        for elt in rel.elts:
            self.assertEqual(elt.attr, "c_void_p")
        # PostMessageW 必须声明（含 wParam/lParam 的指针宽度）
        self.assertIn(("PostMessageW", "argtypes"), decls, "PostMessageW.argtypes 未声明")
        # GetICMProfileW/SetICMProfileW 必须按 c_void_p/c_wchar_p 声明
        # （GetICMProfileW 的 size 参数是 POINTER(c_ulong)，属 Call 形态）
        for fn in ("GetICMProfileW", "SetICMProfileW"):
            self.assertIn((fn, "argtypes"), decls, f"{fn}.argtypes 未声明")
            for elt in decls[(fn, "argtypes")].elts:
                if isinstance(elt, ast.Call):
                    self.assertEqual(elt.func.attr, "POINTER")
                    continue
                self.assertIn(
                    getattr(elt, "attr", None),
                    ("c_void_p", "c_wchar_p"),
                    f"{fn} 参数必须按指针/宽字符声明，防止 64 位截断",
                )

    def test_init_prototypes_returns_false_on_failure(self):
        """原型声明失败（接口缺失）必须返回 False，不得静默吞掉。"""
        class DeadWinDLL:
            def __getattr__(self, name):
                raise AttributeError(f"no {name}")
        class DeadWindll:
            user32 = DeadWinDLL()
            gdi32 = DeadWinDLL()
        with patch.object(sys_settings.ctypes, "windll", DeadWindll()):
            self.assertFalse(sys_settings._init_prototypes())

    def test_icc_api_ready_returns_bool(self):
        self.assertIsInstance(sys_settings.icc_api_ready(), bool)

    def test_set_icc_success_with_mock(self):
        """原型就绪 + mock Win32：set_icc 成功且调用序列完整。"""
        user32 = _FakeUser32ForICC()
        gdi32 = _FakeGdi32(set_ok=True)
        with patch.object(sys_settings.ctypes.windll, "user32", user32), \
             patch.object(sys_settings.ctypes.windll, "gdi32", gdi32), \
             patch.object(sys_settings, "_ICC_PROTOS_OK", True):
            ok, msg = set_icc("C:\\fake.icc")
        self.assertTrue(ok, msg)
        self.assertIn("ICC", msg)
        names = [c[0] for c in user32.calls]
        # 前三步固定：应用 → 释放 → 广播。
        # 之后的 GetDC/ReleaseDC 是「读回校验」：SetICMProfileW 会假成功，
        # 必须读一次系统当前配置才知道有没有真生效（第 62 轮）。
        self.assertEqual(names[:3], ["GetDC", "ReleaseDC", "PostMessageW"],
                         "set_icc 必须按 GetDC→SetICMProfileW→ReleaseDC→广播 的顺序调用")
        self.assertEqual(set(names[3:]), {"GetDC", "ReleaseDC"},
                         "广播之后只允许再读一次当前配置做校验")

    def test_get_current_icc_success_with_mock(self):
        user32 = _FakeUser32ForICC()
        gdi32 = _FakeGdi32ForIccGet()
        with patch.object(sys_settings.ctypes.windll, "user32", user32), \
             patch.object(sys_settings.ctypes.windll, "gdi32", gdi32), \
             patch.object(sys_settings, "_ICC_PROTOS_OK", True):
            path = sys_settings.get_current_icc()
        self.assertEqual(path, "C:\\Windows\\System32\\spool\\drivers\\color\\fake.icc")

    def test_set_icc_refused_when_prototypes_not_ready(self):
        """原型不就绪：如实返回不支持，且绝不调用 Win32（防句柄截断）。"""
        user32 = _FakeUser32ForICC()
        with patch.object(sys_settings.ctypes.windll, "user32", user32), \
             patch.object(sys_settings, "_ICC_PROTOS_OK", False), \
             patch("core.sys_settings.Logger.error") as log_mock:
            ok, msg = set_icc("C:\\fake.icc")
        self.assertFalse(ok)
        self.assertIn("不支持", msg)
        self.assertTrue(log_mock.called)
        self.assertEqual(user32.calls, [], "不就绪时不得调用任何 Win32 接口")

    def test_get_current_icc_empty_when_prototypes_not_ready(self):
        user32 = _FakeUser32ForICC()
        with patch.object(sys_settings.ctypes.windll, "user32", user32), \
             patch.object(sys_settings, "_ICC_PROTOS_OK", False):
            self.assertEqual(sys_settings.get_current_icc(), "")
        self.assertEqual(user32.calls, [])


class _FakeCompleted:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _fake_modes(*hz_list):
    """构造 list_modes 的返回值：同一分辨率在不同刷新率下的模式。"""
    return [{"w": 1920, "h": 1080, "hz": hz, "bpp": 32} for hz in hz_list]


class TestResolutionHz(unittest.TestCase):
    """改分辨率支持刷新率：解析与档位生成（mock list_modes，不接触真实显示器）。"""

    def test_parse_resolution_full_plain(self):
        self.assertEqual(
            sys_settings.parse_resolution_full("1920x1080"), (1920, 1080, None)
        )

    def test_parse_resolution_full_with_hz(self):
        self.assertEqual(
            sys_settings.parse_resolution_full("1920x1080@144"), (1920, 1080, 144)
        )

    def test_parse_resolution_full_fullwidth_x(self):
        self.assertEqual(
            sys_settings.parse_resolution_full("2560×1440@165"), (2560, 1440, 165)
        )

    def test_parse_resolution_full_invalid(self):
        for bad in ["", "abc", "1920", "1920x", "x1080",
                    "1920x1080x60", "1920x1080@0", "0x0@60"]:
            self.assertIsNone(sys_settings.parse_resolution_full(bad), bad)

    def test_refresh_presets_includes_max_and_caps_5(self):
        # 支持 60/120/144/165/180/240 → 常用全中，最大 240 必在，截断到 5 个
        with patch.object(sys_settings, "list_modes",
                          return_value=_fake_modes(60, 120, 144, 165, 180, 240)):
            presets = sys_settings.refresh_rate_presets(1920, 1080)
        self.assertIn(240, presets)
        self.assertEqual(max(presets), 240)
        self.assertLessEqual(len(presets), 5)
        self.assertEqual(presets, sorted(presets))

    def test_refresh_presets_max_not_in_common(self):
        # 最大刷新率 175 不在常用列表里，也应被强制纳入并作为最大档
        with patch.object(sys_settings, "list_modes",
                          return_value=_fake_modes(60, 75, 120, 144, 175)):
            presets = sys_settings.refresh_rate_presets(1920, 1080)
        self.assertEqual(max(presets), 175)
        self.assertIn(175, presets)
        self.assertEqual(presets, sorted(presets))

    def test_refresh_presets_lt_5_keeps_all_supported(self):
        # 显示器只支持 3 个刷新率 → 不强行凑 5 个
        with patch.object(sys_settings, "list_modes",
                          return_value=_fake_modes(60, 120, 144)):
            presets = sys_settings.refresh_rate_presets(1920, 1080)
        self.assertEqual(presets, [60, 120, 144])

    def test_refresh_presets_empty_when_unsupported(self):
        with patch.object(sys_settings, "list_modes", return_value=[]):
            presets = sys_settings.refresh_rate_presets(9999, 9999)
        self.assertEqual(presets, [])


if __name__ == "__main__":
    unittest.main()
