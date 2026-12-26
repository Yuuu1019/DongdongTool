"""解包残留清理的测试。

全是临时目录里造出来的假 `_MEI*`，不碰真实的 %TEMP%，也不删任何真东西。
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import temp_cleanup  # noqa: E402


class TestCleanupStale(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.old = time.time() - 24 * 3600

    def _make(self, name, ours=True, age=24 * 3600):
        d = self.base / name
        (d / "core").mkdir(parents=True)
        if ours:
            (d / "core" / "appinfo.py").write_text('APP_VERSION = "v2.0.0"')
        else:
            (d / "core" / "other.py").write_text("x")
        # 目录和文件的 mtime 都拨到 age 秒之前
        t = time.time() - age
        for p in sorted(d.rglob("*"), reverse=True):
            os.utime(p, (t, t))
        os.utime(d, (t, t))
        return d

    def test_removes_stale_ours(self):
        d = self._make("_MEI00000001")
        removed, freed = temp_cleanup.cleanup_stale(
            keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 1)
        self.assertGreater(freed, 0)
        self.assertFalse(d.exists())

    def test_keeps_current_instance(self):
        d = self._make("_MEI00000002")
        removed, _ = temp_cleanup.cleanup_stale(
            keep=str(d), base_dir=self.base, now=time.time())
        self.assertEqual(removed, 0)
        self.assertTrue(d.exists(), "当前进程正在用的目录绝不能删")

    def test_keeps_fresh_dirs(self):
        d = self._make("_MEI00000003")
        now = time.time()
        os.utime(d, (now, now))
        removed, _ = temp_cleanup.cleanup_stale(
            keep=None, base_dir=self.base, now=now)
        self.assertEqual(removed, 0, "太新的目录可能是另一个实例的")
        self.assertTrue(d.exists())

    def test_ignores_other_apps(self):
        d = self._make("_MEI00000004", ours=False)
        removed, _ = temp_cleanup.cleanup_stale(
            keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 0, "没有本程序标记的 _MEI 一律不碰")
        self.assertTrue(d.exists())

    def test_ignores_non_mei_dirs(self):
        d = self.base / "some_other_dir"
        d.mkdir()
        (d / "core").mkdir()
        (d / "core" / "appinfo.py").write_text("x")
        removed, _ = temp_cleanup.cleanup_stale(
            keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 0)
        self.assertTrue(d.exists())

    def test_missing_base_dir_does_not_raise(self):
        removed, freed = temp_cleanup.cleanup_stale(
            keep=None, base_dir=self.base / "nope", now=time.time())
        self.assertEqual((removed, freed), (0, 0))

    def test_delete_failure_is_skipped(self):
        d = self._make("_MEI00000005")
        with mock.patch.object(temp_cleanup.shutil, "rmtree",
                               side_effect=lambda *a, **k: None):
            removed, _ = temp_cleanup.cleanup_stale(
                keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 0, "没删掉就不能算清理成功")
        self.assertTrue(d.exists())

    def test_logs_summary_even_when_nothing_removed(self):
        """什么都没删也要留一行日志，否则用户以为清理没跑。"""
        self._make("_MEI00000006", age=60)       # 太新，不会被删
        with mock.patch.object(temp_cleanup, "Logger") as logger:
            removed, _ = temp_cleanup.cleanup_stale(
                keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 0)
        text = " ".join(str(c) for c in logger.info.call_args_list)
        self.assertIn("无需清理", text)
        self.assertIn("共 1 个", text)

    def test_logs_counts_when_removed(self):
        self._make("_MEI00000007")
        with mock.patch.object(temp_cleanup, "Logger") as logger:
            removed, _ = temp_cleanup.cleanup_stale(
                keep=None, base_dir=self.base, now=time.time())
        self.assertEqual(removed, 1)
        text = " ".join(str(c) for c in logger.info.call_args_list)
        self.assertIn("清理 1 个", text)

    def test_schedule_skipped_for_source_run(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(temp_cleanup.schedule_cleanup())


if __name__ == "__main__":
    unittest.main()
