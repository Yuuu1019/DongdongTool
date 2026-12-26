"""D3a：core 监控 API（start/stop/status/事件）。

原则：
- 不复制监控逻辑 —— 用真 `core.detector.ProcessDetector` 的接口形状，
  测试里只替换线程实现，动作执行用假 ActionExecutor；
- API 不碰 UI，只通过 `_emit` 进队列，测试直接记录 `_emit` 的调用序列。
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import api                        # noqa: E402
from core.config import Config              # noqa: E402


class FakeDetector:
    """形状与 ProcessDetector 一致（start/stop/wait/isRunning/triggered）。"""

    instances = []

    class _Sig:
        def __init__(self):
            self.cb = None

        def connect(self, fn):
            self.cb = fn

    def __init__(self, interval=3.0, parent=None):
        self.interval = interval
        self.triggered = FakeDetector._Sig()
        self.profiles = []
        self.started = False
        self.alive = False
        self.stop_called = False
        FakeDetector.instances.append(self)

    def update_profiles(self, data):
        self.profiles = data

    def start(self):
        self.started = True
        self.alive = True

    def stop(self):
        self.stop_called = True
        self.alive = False

    def wait(self, ms=None):
        return not self.alive

    def isRunning(self):
        return self.alive


class FakeExecutor:
    instances = []

    class _Sig:
        def __init__(self):
            self.cb = None

        def connect(self, fn):
            self.cb = fn

    def __init__(self, actions, **kwargs):
        self.actions = actions
        self.progress = FakeExecutor._Sig()
        self.finished_one = FakeExecutor._Sig()
        self.action_start = FakeExecutor._Sig()      # 结构化开始
        self.action_finished = FakeExecutor._Sig()   # 结构化结束
        self.finished_all = FakeExecutor._Sig()
        self.request_exit = FakeExecutor._Sig()
        self.started = False
        self.alive = False
        FakeExecutor.instances.append(self)

    def start(self):
        self.started = True
        self.alive = True

    def isRunning(self):
        return self.alive


class MonitorApiTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dd_mon_"))
        self.path = self.dir / "config.json"
        self.path.write_text(json.dumps({
            "profiles": [{"id": "P1", "name": "测试档案", "game_process": "game.exe",
                          "trigger_mode": "start",
                          "actions": [{"type": "sleep", "param": "1"}],
                          "exit_actions": []}],
            "current_profile_id": "P1", "next_profile_id": 2,
        }, ensure_ascii=False), encoding="utf-8")
        Config.init(str(self.path))
        # 直接清状态：上一个用例可能把 wait() 换成了「永远退不掉」，
        # 不能靠 stop_monitor() 收尾
        api._MONITOR.update({"detector": None, "executor": None,
                             "profile_id": None, "profile_name": "",
                             "last_error": ""})
        FakeDetector.instances.clear()
        FakeExecutor.instances.clear()
        self.events = []
        p = mock.patch.object(api, "_emit", side_effect=lambda *a: self.events.append(a))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: api._MONITOR.update(
            {"detector": None, "executor": None, "profile_id": None,
             "profile_name": "", "last_error": ""}))

    def _patch(self):
        return mock.patch.multiple(
            "core.detector", ProcessDetector=FakeDetector), \
            mock.patch("core.executor.ActionExecutor", FakeExecutor)

    # ── 无档案 ──
    def test_start_without_profile_raises(self):
        Config.set("profiles", [])
        Config.set("current_profile_id", None)
        with self.assertRaises(ValueError) as ctx:
            api.start_monitor()
        self.assertIn("没有可监控的档案", str(ctx.exception))
        self.assertIsNone(api._MONITOR["detector"])

    # ── 幂等 ──
    def test_start_is_idempotent(self):
        with self._patch()[0], mock.patch("core.executor.ActionExecutor", FakeExecutor):
            first = api.start_monitor()
            second = api.start_monitor()
        self.assertFalse(first["already"])
        self.assertTrue(second["already"])
        self.assertEqual(len(FakeDetector.instances), 1, "不许起第二个 detector")
        self.assertEqual(api.get_monitor_status()["profile_name"], "测试档案")

    def test_stop_is_idempotent(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            first = api.stop_monitor()
            second = api.stop_monitor()
        self.assertFalse(first["already"])
        self.assertIn("waited_ms", first)
        self.assertTrue(second["already"])
        self.assertEqual(second["waited_ms"], 0)

    # ── 状态 ──
    def test_status_shape(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            st = api.get_monitor_status()
        self.assertEqual(set(st), {"running", "profile_id", "profile_name", "last_error"})
        self.assertTrue(st["running"])
        self.assertEqual(st["profile_id"], "P1")

    # ── stop 超时 ──
    def test_stop_timeout_raises(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            det = api._MONITOR["detector"]
            det.wait = lambda ms=None: False          # 永远退不掉
            det.isRunning = lambda: True
            with self.assertRaises(RuntimeError) as ctx:
                api.stop_monitor()
        self.assertIn("没有退出", str(ctx.exception))
        self.assertIsNotNone(api._MONITOR["detector"], "失败时不能假装已停")

    # ── 事件顺序 ──
    def test_trigger_emits_started_then_done(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            det = api._MONITOR["detector"]
            self.events.clear()

            det.triggered.cb("P1", "已启动")           # 模拟 detector 触发
            ex = FakeExecutor.instances[-1]
            ex.action_start.cb(0, "sleep", "等待 1 秒")
            ex.action_finished.cb(0, "sleep", True, "完成", 1000)

            kinds = [e[0] for e in self.events]
            self.assertEqual(kinds[:2], ["action_started", "action_done"])
            start = self.events[0][1]
            self.assertEqual(start["profile"], "测试档案")
            self.assertEqual(start["phase"], "enter")
            self.assertEqual(start["index"], 0)
            self.assertEqual(start["type"], "sleep")
            done = self.events[1][1]
            self.assertTrue(done["ok"])
            self.assertEqual(done["duration_ms"], 1000)
            self.assertEqual(len(ex.actions), 1, "应把档案动作交给执行器")

    def test_failed_action_emits_error(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            det = api._MONITOR["detector"]
            self.events.clear()
            det.triggered.cb("P1", "已启动")
            ex = FakeExecutor.instances[-1]
            ex.action_finished.cb(0, "sleep", False, "超时", 900)
        kinds = [e[0] for e in self.events]
        self.assertIn("action_error", kinds)
        err = [e[1] for e in self.events if e[0] == "action_error"][0]
        self.assertEqual(err["phase"], "enter")
        self.assertEqual(err["message"], "超时")
        self.assertIn("超时", api.get_monitor_status()["last_error"])

    def test_request_exit_reemitted(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            api.start_monitor()
            det = api._MONITOR["detector"]
            self.events.clear()
            det.triggered.cb("P1", "已启动")
            FakeExecutor.instances[-1].request_exit.cb()
        kinds = [e[0] for e in self.events]
        self.assertEqual(kinds, ["request_exit"])

    def test_monitor_status_emits_on_start_and_stop(self):
        with mock.patch("core.detector.ProcessDetector", FakeDetector), \
                mock.patch("core.executor.ActionExecutor", FakeExecutor):
            self.events.clear()
            api.start_monitor()
            api.stop_monitor()
        kinds = [e[0] for e in self.events]
        self.assertEqual(kinds, ["monitor_status", "monitor_status"])
        self.assertTrue(self.events[0][1]["running"])
        self.assertFalse(self.events[1][1]["running"])
        self.assertEqual(self.events[0][1]["profile_name"], "测试档案")


if __name__ == "__main__":
    unittest.main()
