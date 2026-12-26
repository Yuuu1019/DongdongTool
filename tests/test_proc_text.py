"""
控制台输出解码的离线测试（core/proc_text.py）。

不执行任何真实命令：subprocess.run 全部替换为假实现。
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import proc_text  # noqa: E402


# 「电源方案 GUID: ...（平衡）」的 GBK 字节，模拟中文控制台输出
GBK_SAMPLE = "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)".encode("gbk")
UTF8_SAMPLE = "Power Scheme GUID: 381b4222 (Balanced)".encode("utf-8")


class TestDecodeConsole(unittest.TestCase):
    def test_empty_returns_empty_string_not_none(self):
        for value in (b"", None, ""):
            with self.subTest(value=value):
                self.assertEqual(proc_text.decode_console(value), "")

    def test_gbk_output_is_decoded_not_lost(self):
        """★ 回归：GBK 输出曾被 UTF-8 解码失败吞成 None，导致计划列表为空。"""
        text = proc_text.decode_console(GBK_SAMPLE)
        self.assertIn("电源方案 GUID", text)
        self.assertIn("平衡", text)

    def test_utf8_output_is_decoded(self):
        self.assertIn("Balanced", proc_text.decode_console(UTF8_SAMPLE))

    def test_bytes_are_never_returned(self):
        self.assertIsInstance(proc_text.decode_console(GBK_SAMPLE), str)

    def test_undecodable_bytes_replace_instead_of_raise(self):
        out = proc_text.decode_console(b"\xb5\xa5\xff\xfe\x00bad")
        self.assertIsInstance(out, str)


class TestRunText(unittest.TestCase):
    def _fake(self, returncode=0, stdout=b"", stderr=b""):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def test_returns_decoded_text(self):
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake(0, GBK_SAMPLE, b"")):
            code, out, err = proc_text.run_text(["powercfg", "/list"])
        self.assertEqual(code, 0)
        self.assertIn("平衡", out)
        self.assertEqual(err, "")

    def test_failure_code_is_preserved(self):
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake(5, b"", b"denied")):
            code, out, err = proc_text.run_text(["x"])
        self.assertEqual(code, 5)
        self.assertEqual(err, "denied")

    def test_exception_returns_minus_one_not_crash(self):
        with patch.object(proc_text.subprocess, "run", side_effect=OSError("no exe")):
            code, out, err = proc_text.run_text(["nope"])
        self.assertEqual(code, -1)
        self.assertEqual(out, "")
        self.assertIn("no exe", err)

    def test_does_not_pass_text_true(self):
        """必须按字节捕获：传 text=True 会在 UTF-8 模式下重新引入这个 bug。"""
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake()) as run:
            proc_text.run_text(["x"], timeout=3)
        _, kwargs = run.call_args
        self.assertNotIn("text", kwargs)
        self.assertNotIn("encoding", kwargs)
        self.assertEqual(kwargs.get("timeout"), 3)


if __name__ == "__main__":
    unittest.main()
