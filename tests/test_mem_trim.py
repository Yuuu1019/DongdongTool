# -*- coding: utf-8 -*-
"""core/mem_trim 契约测试：托盘态内存回收不能破坏外部行为。

覆盖：
- trim_now 在正常进程上必须返回 True（伪句柄 argtypes 声明错了会静默 False）
- working_set_mb / private_mb 返回合理正数，且未读错字段
- maybe_trim(active=True) 必须拒绝执行，且不改变读数语义
- maybe_trim(active=False) 执行后工作集必须下降
- 重复调用幂等，不抛异常
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import mem_trim      # noqa: E402


class TestMemTrim(unittest.TestCase):
    def test_trim_now_returns_true(self):
        self.assertIs(mem_trim.trim_now(), True)

    def test_working_set_is_positive(self):
        self.assertGreater(mem_trim.working_set_mb(), 0)

    def test_private_is_positive(self):
        self.assertGreater(mem_trim.private_mb(), 0)

    def test_private_not_less_than_half_of_working_set(self):
        """私有提交一般 >= 工作集同量级。用来抓 PMC 字段顺序写错位。"""
        ws = mem_trim.working_set_mb()
        pb = mem_trim.private_mb()
        self.assertGreater(ws, 0)
        self.assertGreaterEqual(pb, 0.5 * ws)

    def test_maybe_trim_skips_when_explicitly_active(self):
        """兼容参数：显式传 active=True 仍然跳过（不影响老调用方语义）。"""
        ok, before, after = mem_trim.maybe_trim(active=True)
        self.assertIs(ok, False)
        self.assertEqual(before, -1.0)
        self.assertEqual(after, -1.0)

    def test_maybe_trim_default_does_trim(self):
        """默认调用必须真的清 —— 打包版实测用户开着自动监控，
        若默认跳过这个优化就永远不生效。"""
        ok, before, after = mem_trim.maybe_trim()
        self.assertIs(ok, True)
        self.assertGreater(before, 0)

    def test_maybe_trim_reduces_working_set(self):
        ok, before, after = mem_trim.maybe_trim(active=False)
        self.assertIs(ok, True)
        self.assertGreater(before, 0)
        self.assertGreaterEqual(after, 0)
        self.assertLess(after, before, f"工作集没有下降：{before} -> {after}")

    def test_trim_idempotent(self):
        for _ in range(3):
            self.assertIs(mem_trim.trim_now(), True)
        self.assertGreater(mem_trim.working_set_mb(), 0)


if __name__ == "__main__":
    unittest.main()
