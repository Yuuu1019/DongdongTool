"""workers._fire 的容错回归：一个订阅者抛异常，不能影响后面的订阅者。

背景：3A.1 实测踩过 —— `_on_executor_request_exit` 里任何异常被静默吞掉，
`QApplication.quit()` 永远不执行，表现为「日志说退出、进程还在」。
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import logger as logger_mod          # noqa: E402
from core import workers                       # noqa: E402


class TestFireIsolation(unittest.TestCase):
    def setUp(self):
        workers.uninstall_dispatcher()
        self.addCleanup(workers.uninstall_dispatcher)

    def test_second_subscriber_still_runs_after_first_raises(self):
        em = workers.Emitter("demo")
        got = []

        def boom(*_a):
            raise RuntimeError("订阅者炸了")

        em.connect(boom)
        em.connect(lambda *a: got.append(a))

        with mock.patch.object(logger_mod.Logger, "warn") as warn:
            em.emit(1, "x")

        self.assertEqual(got, [(1, "x")], "第一个订阅者抛异常后，第二个仍必须收到")
        self.assertEqual(warn.call_count, 1, "必须留一条 warn，不能静默")

    def test_same_in_queued_mode(self):
        """装了派发器（lite 实际路径）时规则一样：排空时也不能被异常打断。"""
        workers.install_dispatcher()
        em = workers.Emitter("demo")
        got = []
        em.connect(lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
        em.connect(lambda *a: got.append(a))
        em.emit("queued")

        with mock.patch.object(logger_mod.Logger, "warn") as warn:
            events = workers.drain_events(with_stats=True)

        self.assertEqual(got, [("queued",)], "排队模式下第二个订阅者也要收到")
        self.assertEqual(len(events["events"]), 1)
        self.assertEqual(events["events"][0]["type"], "demo")
        self.assertEqual(warn.call_count, 1)

    def test_multiple_bad_subscribers_do_not_block_the_rest(self):
        em = workers.Emitter("demo")
        got = []
        for _ in range(3):
            em.connect(lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
        em.connect(lambda *a: got.append(a))

        with mock.patch.object(logger_mod.Logger, "warn"):
            em.emit("ok")

        self.assertEqual(got, [("ok",)])


if __name__ == "__main__":
    unittest.main()
