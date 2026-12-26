"""
NVIDIA 显卡名称识别测试（纯函数，不接触真实硬件）
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.nvidia import is_nvidia_name, get_gpu_info  # noqa: E402
from core import proc_text  # noqa: E402


class TestNvidiaName(unittest.TestCase):
    def test_nvidia_names(self):
        for name in [
            "NVIDIA GeForce RTX 4090",
            "GeForce GTX 1660",
            "RTX 3060 Laptop GPU",
            "GTX 1080 Ti",
        ]:
            self.assertTrue(is_nvidia_name(name), name)

    def test_non_nvidia_names(self):
        for name in [
            "AMD Radeon RX 7900 XTX",
            "Intel(R) Arc(TM) A770 Graphics",
            "Radeon Graphics",
        ]:
            self.assertFalse(is_nvidia_name(name), name)

    def test_empty_and_none(self):
        self.assertFalse(is_nvidia_name(""))
        self.assertFalse(is_nvidia_name(None))

    def test_case_insensitive(self):
        self.assertTrue(is_nvidia_name("nvidia geforce rtx 2080"))


class TestGetGpuInfo(unittest.TestCase):
    """★ T2 回归：get_gpu_info 必须走 core.proc_text.run_text（字节解码），
    不再用 subprocess(text=True)；中文/GBK 输出不丢成 None。"""

    @staticmethod
    def _fake(returncode=0, stdout=b"", stderr=b""):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def _patch_winreg(self):
        # 隔离 winreg 兜底，确保测试只验证 nvidia-smi 路径
        return patch("core.nvidia.winreg.OpenKey", side_effect=OSError("no key"))

    def test_routes_through_run_text(self):
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake(
                              0, b"NVIDIA GeForce RTX 4090, 551.86", b"")):
            name, driver = get_gpu_info()
        self.assertEqual(name, "NVIDIA GeForce RTX 4090")
        self.assertEqual(driver, "551.86")

    def test_gbk_output_decoded_not_none(self):
        # 模拟中文环境 nvidia-smi 的本地化输出（GBK 字节）
        gbk = "NVIDIA GeForce RTX 4090, 551.86".encode("gbk")
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake(0, gbk, b"")):
            name, driver = get_gpu_info()
        self.assertEqual(name, "NVIDIA GeForce RTX 4090")
        self.assertIsInstance(name, str)
        self.assertIsInstance(driver, str)

    def test_failure_returns_empty_strings(self):
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake(1, b"", b"err")), \
             self._patch_winreg():
            name, driver = get_gpu_info()
        self.assertEqual(name, "")
        self.assertEqual(driver, "")

    def test_exception_returns_empty_strings(self):
        with patch.object(proc_text.subprocess, "run",
                          side_effect=OSError("no nvidia-smi")), \
             self._patch_winreg():
            name, driver = get_gpu_info()
        self.assertEqual(name, "")
        self.assertEqual(driver, "")

    def test_does_not_pass_text_true(self):
        with patch.object(proc_text.subprocess, "run",
                          return_value=self._fake()) as run:
            get_gpu_info()
        _, kwargs = run.call_args
        self.assertNotIn("text", kwargs)
        self.assertNotIn("encoding", kwargs)


if __name__ == "__main__":
    unittest.main()
