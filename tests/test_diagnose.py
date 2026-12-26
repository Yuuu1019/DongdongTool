"""诊断包导出（core/diagnose.py）回归测试。

给用户定位「屏幕有噪点」这类说不清的问题用：包里的曲线分析是核心，
必须能准确指出「台阶 / 回绕 / 低灰阶抖动」这几种会表现为噪点或色带的特征。
"""

import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import diagnose  # noqa: E402


LINEAR = [int(i * 65535 / 255) for i in range(256)] * 3


class TestLutReport(unittest.TestCase):
    def test_linear_curve(self):
        r = diagnose.lut_report(LINEAR)
        self.assertTrue(r["ok"])
        self.assertEqual(r["max_deviation_pct"], 0.0)
        ch = r["channels"]["R"]
        self.assertTrue(ch["is_linear"])
        self.assertEqual(ch["min_step"], 257)
        self.assertEqual(ch["max_step"], 257)
        self.assertEqual(ch["zero_steps"], 0)
        self.assertEqual(ch["negative_steps"], 0)

    def test_non_monotonic_detected(self):
        bad = list(LINEAR)
        bad[100] = 60000          # 突然冲高再掉回来
        r = diagnose.lut_report(bad)
        self.assertGreater(r["channels"]["R"]["negative_steps"], 0,
                           "回绕必须被标出来")

    def test_flat_region_detected(self):
        """曲线出现平台 → 相邻灰阶挤在同一输出值，表现为色带。"""
        bad = []
        for i in range(256):
            v = 0 if i < 32 else int((i - 32) * 65535 / 223)
            bad.append(v)
        ramp = bad * 3
        r = diagnose.lut_report(ramp)
        self.assertGreater(r["channels"]["R"]["zero_steps"], 0)

    def test_big_step_detected(self):
        ramp = []
        for i in range(256):
            v = 0 if i < 128 else 65535
            ramp.append(v)
        r = diagnose.lut_report(ramp * 3)
        self.assertGreater(r["channels"]["R"]["max_step"], 50000)

    def test_bad_input(self):
        self.assertFalse(diagnose.lut_report([])["ok"])
        self.assertFalse(diagnose.lut_report([1, 2, 3])["ok"])
        self.assertFalse(diagnose.lut_report(None)["ok"])

    def test_deviation_percent(self):
        raised = [min(65535, int(v * 1.2)) for v in LINEAR]
        r = diagnose.lut_report(raised)
        self.assertGreater(r["max_deviation_pct"], 10)


class TestExport(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.dest = self.tmp / "diag.zip"

    def test_export_creates_expected_entries(self):
        with patch.object(diagnose, "icc_state",
                          return_value={"lut_now": LINEAR,
                                        "lut_report": diagnose.lut_report(LINEAR)}), \
                patch.object(diagnose, "referenced_profiles", return_value=[]), \
                patch.object(diagnose, "_recent_logs", return_value=[]), \
                patch.object(diagnose, "environment_text", return_value="env\n"):
            ok, path = diagnose.export(dest=str(self.dest),
                                       screenshot_png=b"\x89PNG_fake",
                                       gray_png=b"\x89PNG_gray")
        self.assertTrue(ok, path)
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
        for must in ("环境.txt", "icc_state.json", "current_lut.json",
                     "profiles.json", "screenshot.png", "gray_test.png",
                     "README.txt"):
            self.assertIn(must, names)

    def test_export_without_screenshot_still_works(self):
        with patch.object(diagnose, "icc_state", return_value={"lut_now": None}), \
                patch.object(diagnose, "referenced_profiles", return_value=[]), \
                patch.object(diagnose, "_recent_logs", return_value=[]):
            ok, path = diagnose.export(dest=str(self.dest))
        self.assertTrue(ok, path)
        with zipfile.ZipFile(path) as z:
            self.assertNotIn("screenshot.png", z.namelist())

    def test_export_bad_destination(self):
        with patch.object(diagnose, "icc_state", return_value={}), \
                patch.object(diagnose, "referenced_profiles", return_value=[]), \
                patch.object(diagnose, "_recent_logs", return_value=[]):
            ok, msg = diagnose.export(dest="Z:/nope/diag.zip")
        self.assertFalse(ok)
        self.assertIn("目录", msg)

    def test_long_log_is_truncated(self):
        log = self.tmp / "big.log"
        with open(log, "wb") as f:
            for i in range(5000):
                f.write(f"line {i:05d} ------------------------------\n".encode())
        with patch.object(diagnose, "icc_state", return_value={}), \
                patch.object(diagnose, "referenced_profiles", return_value=[]), \
                patch.object(diagnose, "_recent_logs", return_value=[str(log)]):
            ok, path = diagnose.export(dest=str(self.dest))
        self.assertTrue(ok)
        with zipfile.ZipFile(path) as z:
            data = z.read("logs/big.log")
        self.assertLess(len(data), 210 * 1024, "日志只带尾部 200KB")
        self.assertIn(b"line 04999", data, "尾部必须是最新的内容")


class TestProfileSummary(unittest.TestCase):
    def _icc(self, with_vcgt=True):
        header = bytearray(128)
        header[8:12] = struct.pack(">I", 0x04300000)
        header[12:16] = b"mntr"
        header[36:40] = b"acsp"
        blob = b""
        tags = []
        base = 128 + 4 + 12
        if with_vcgt:
            blob = (b"vcgt" + b"\x00" * 4 + struct.pack(">I", 0)
                    + b"\x00" * 6 + struct.pack(">768H", *LINEAR) + b"\x00" * 2)
            tags.append((b"vcgt", base, len(blob)))
        out = bytearray(header)
        out += struct.pack(">I", len(tags))
        for sig, off, size in tags:
            out += sig + struct.pack(">II", off, size)
        out += blob
        p = Path(tempfile.mkdtemp()) / "x.icc"
        p.write_bytes(bytes(out))
        return str(p)

    def test_summary_with_curve(self):
        s = diagnose.profile_summary(self._icc(True))
        self.assertTrue(s["has_vcgt"])
        self.assertEqual(s["device_class"], "mntr")
        self.assertIn("vcgt", s["tag_signatures"])
        self.assertTrue(s["curve"]["channels"]["R"]["is_linear"])

    def test_summary_without_curve(self):
        s = diagnose.profile_summary(self._icc(False))
        self.assertFalse(s["has_vcgt"])
        self.assertNotIn("curve", s)

    def test_missing_file(self):
        s = diagnose.profile_summary(str(Path(tempfile.mkdtemp()) / "nope.icc"))
        self.assertIn("error", s)


class TestGrayTestImage(unittest.TestCase):
    def test_generates_valid_png(self):
        data = diagnose.gray_test_png_bytes(320, 200)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 1000)


class TestEnvironment(unittest.TestCase):
    def test_contains_key_fields(self):
        text = diagnose.environment_text()
        for key in ("系统：", "显示器台数", "DPI", "数据目录"):
            self.assertIn(key, text)
