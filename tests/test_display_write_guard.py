"""显示器写入硬隔离回归测试 —— 第 51 轮事故复盘。

真实事故（2026-10-27）：
  第 51 轮跑了三次全量回归（工作区 17:25、导出树 17:37 / 17:38），
  **每次都把开发机主显示器从 2560x1440@165Hz 切成 1920x1080@180Hz**，
  最后一次自动恢复时「显示器已断开」失败，原分辨率丢失，需人工改回。

根因：自动恢复路径 core/snapshot._apply → core.sys_settings.set_resolution
不经过 executor 的 DONGYU_DRY_RUN 分支；测试里 patch("core.sys_settings
.set_resolution") 的作用域盖不住后台线程与其它调用方。只靠测试自觉防护
必然漏。

修复：在 core/sys_settings 最底层加进程级硬隔离——
  1. unittest 进程一律拒绝真实写分辨率 / 写 ICC；
  2. DONGYU_DRY_RUN 仍在；
  3. 生产进程（main.py 启动）行为完全不变。

本文件验证隔离真实生效，且不是"永久关死"（生产路径必须仍然可写）。
全程 mock Win32 写入接口，不触碰真实显示器。
"""

import ctypes
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import sys_settings  # noqa: E402


class TestProcessGuard(unittest.TestCase):
    """进程识别：unittest 必须被识别出来。"""

    def test_running_under_unittest_true_here(self):
        self.assertTrue(
            sys_settings.running_under_unittest(),
            "当前就是 unittest 进程，识别函数必须返回 True；"
            "否则硬隔离失效，测试会真实改显示器",
        )

    def test_running_under_unittest_false_for_main(self):
        # tests/__init__.py 会设 DONGYU_TEST_MODE=1 做进程级兜底，
        # 要模拟真实生产进程必须显式摘掉它（patch.dict 保证 cleanup 还回去）
        with patch.object(sys, "argv", ["main.py"]), \
             patch.dict(sys.modules["__main__"].__dict__,
                        {"__file__": "C:/proj/main.py"}), \
             patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DONGYU_TEST_MODE", None)
            self.assertFalse(sys_settings.running_under_unittest())

    def test_recognizes_pytest_run(self):
        with patch.object(sys, "argv", ["/usr/bin/pytest"]):
            self.assertTrue(sys_settings.running_under_unittest())

    def test_recognizes_direct_file_run(self):
        """python tests/test_xxx.py 直接跑单文件，也必须被认出来。"""
        with patch.object(sys, "argv", ["tests/test_snapshot.py"]), \
             patch.dict(sys.modules["__main__"].__dict__,
                        {"__file__": "C:/proj/tests/test_snapshot.py"}):
            self.assertTrue(sys_settings.running_under_unittest())

    def test_recognizes_env_flag(self):
        with patch.object(sys, "argv", ["main.py"]), \
             patch.dict(sys.modules["__main__"].__dict__,
                        {"__file__": "C:/proj/main.py"}), \
             patch.dict(os.environ, {"DONGYU_TEST_MODE": "1"}):
            self.assertTrue(sys_settings.running_under_unittest())

    def test_write_blocked_reason_in_tests(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DONGYU_DRY_RUN", None)
            self.assertEqual(sys_settings.write_blocked_reason(), "测试进程")

    def test_write_blocked_reason_dry_run(self):
        with patch.dict(os.environ, {"DONGYU_DRY_RUN": "1"}):
            self.assertEqual(sys_settings.write_blocked_reason(), "演练模式")


class TestResolutionWriteBlocked(unittest.TestCase):
    """测试进程里绝不允许调用 ChangeDisplaySettingsW。"""

    def test_set_resolution_does_not_touch_win32(self):
        boom = AssertionError("测试进程不得调用 ChangeDisplaySettingsW")
        with patch.object(
            ctypes.windll.user32, "ChangeDisplaySettingsW", side_effect=boom
        ) as m:
            ok, msg = sys_settings.set_resolution(1920, 1080, 180)
        self.assertFalse(m.called, "硬隔离失效：真实写入被调用了")
        self.assertTrue(ok, "隔离时应返回成功，避免调用方误判为失败")
        self.assertIn("跳过真实显示设置写入", msg)

    def test_set_resolution_blocks_even_without_hz(self):
        """hz=None 分支（会先做模式枚举）同样必须被最前面的闸拦住。"""
        boom = AssertionError("测试进程不得走到 _find_mode")
        with patch.object(sys_settings, "_find_mode", side_effect=boom) as m:
            ok, _msg = sys_settings.set_resolution(1920, 1080)
        self.assertFalse(m.called, "隔离必须在枚举模式之前生效")
        self.assertTrue(ok)

    def test_set_resolution_blocks_under_dry_run(self):
        with patch.dict(os.environ, {"DONGYU_DRY_RUN": "1"}), \
             patch.object(sys, "argv", ["main.py"]), \
             patch.object(ctypes.windll.user32, "ChangeDisplaySettingsW",
                          side_effect=AssertionError("演练模式不得写入")) as m:
            ok, msg = sys_settings.set_resolution(1920, 1080, 180)
        self.assertFalse(m.called)
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)


class TestIccWriteBlocked(unittest.TestCase):
    def test_set_icc_does_not_touch_win32(self):
        with patch.object(
            ctypes.windll.gdi32, "SetICMProfileW",
            side_effect=AssertionError("测试进程不得写 ICC"),
        ) as m:
            ok, msg = sys_settings.set_icc("whatever.icc")
        self.assertFalse(m.called, "硬隔离失效：ICC 真实写入被调用了")
        self.assertTrue(ok)
        self.assertIn("跳过真实色彩配置写入", msg)


class TestProductionPathStillWrites(unittest.TestCase):
    """对照：模拟生产进程（main.py）时，必须真的走到 Win32 写入接口。

    这条防的是「把隔离写成永久关死」——用户点应用却没反应。
    写入接口本身被 mock，不会真改显示器。
    """

    def test_set_resolution_reaches_win32_in_production(self):
        fake_mode = {"w": 1920, "h": 1080, "hz": 180, "bpp": 32}
        with patch.object(sys, "argv", ["main.py"]), \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(sys_settings, "_find_mode", return_value=fake_mode), \
             patch.object(ctypes.windll.user32, "ChangeDisplaySettingsW",
                          return_value=0) as m:
            os.environ.pop("DONGYU_DRY_RUN", None)
            os.environ.pop("DONGYU_TEST_MODE", None)
            ok, msg = sys_settings.set_resolution(1920, 1080, 180)
        self.assertTrue(m.called, "生产路径必须真正调用写入接口")
        self.assertTrue(ok)
        self.assertIn("1920x1080@180Hz", msg)

    def test_set_icc_reaches_win32_in_production(self):
        with patch.object(sys, "argv", ["main.py"]), \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(sys_settings, "_ICC_PROTOS_OK", True), \
             patch.object(sys_settings, "get_current_icc", return_value=""), \
             patch.object(ctypes.windll.user32, "GetDC", return_value=1), \
             patch.object(ctypes.windll.user32, "ReleaseDC", return_value=1), \
             patch.object(ctypes.windll.user32, "PostMessageW", return_value=1), \
             patch.object(ctypes.windll.gdi32, "SetICMProfileW",
                          return_value=True) as m:
            os.environ.pop("DONGYU_DRY_RUN", None)
            os.environ.pop("DONGYU_TEST_MODE", None)
            ok, _msg = sys_settings.set_icc("profile.icc")
        self.assertTrue(m.called)
        self.assertTrue(ok)


class TestSourceGuard(unittest.TestCase):
    """源码级守卫：隔离检查必须在两个写入函数的最前面。"""

    @classmethod
    def setUpClass(cls):
        cls.src = Path(
            Path(__file__).resolve().parent.parent / "core" / "sys_settings.py"
        ).read_text(encoding="utf-8")

    def _func_body(self, name):
        lines = self.src.splitlines()
        start = None
        for i, line in enumerate(lines):
            if line.startswith(f"def {name}("):
                start = i
                break
        self.assertIsNotNone(start, f"找不到 {name}")
        body = []
        for line in lines[start + 1:]:
            if line and not line[0].isspace():
                break
            body.append(line)
        return body

    def test_guard_runs_before_any_write(self):
        """隔离检查必须出现在任何真实写入/枚举之前。"""
        for fn, write_markers in (
            ("set_resolution", ("_find_mode", "ChangeDisplaySettingsW")),
            ("set_icc", ("SetICMProfileW", "GetDC")),
        ):
            body = self._func_body(fn)
            guard_at = [
                i for i, ln in enumerate(body) if "write_blocked_reason()" in ln
            ]
            self.assertTrue(guard_at, f"{fn} 必须调用 write_blocked_reason()")
            guard = guard_at[0]
            for marker in write_markers:
                hits = [i for i, ln in enumerate(body) if marker in ln
                        and "Logger" not in ln]
                if not hits:
                    continue
                self.assertLess(
                    guard, hits[0],
                    f"{fn}: 隔离检查必须在 {marker} 之前（当前 {guard} vs {hits[0]}）",
                )

    def test_guard_not_after_docstring_only(self):
        """守卫不能只是注释/文档字符串里的字样。"""
        for fn in ("set_resolution", "set_icc"):
            body = self._func_body(fn)
            self.assertTrue(
                any("blocked = write_blocked_reason()" in ln for ln in body),
                f"{fn} 必须真的把 write_blocked_reason() 的返回值接住并分支",
            )


if __name__ == "__main__":
    unittest.main()
