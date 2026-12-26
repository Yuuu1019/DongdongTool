"""
进程检测器测试：防抖、进程名规范化、状态清理
（用 mock 模拟 psutil，不依赖真实进程）
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QCoreApplication  # noqa: E402

from core.detector import ProcessDetector  # noqa: E402



def _no_toolhelp():
    """默认把 Toolhelp 关掉，保证用例只受 psutil mock 影响。

    生产代码现在是 psutil ∪ Toolhelp 双源合并，若不屏蔽第二源，
    本机的 explorer.exe 之类会漏进来，用例结果取决于机器状态。
    """
    return {}


class _FakeProc:
    def __init__(self, name):
        self._name = name

    def name(self):
        return self._name


class _RaisingProc:
    """杀软 / 反作弊那种读不到名字的进程。"""

    def name(self):
        raise PermissionError("模拟 AccessDenied")


class TestIsRunningResilience(unittest.TestCase):
    def setUp(self):
        p = patch("core.proc_query._toolhelp_names", _no_toolhelp)
        p.start()
        self.addCleanup(p.stop)

    def test_one_unreadable_process_does_not_break_detection(self):
        """★ 旧实现用集合推导，一个进程抛异常 → 整个集合为空 → 全部判「没运行」。"""
        fake = [_RaisingProc(), _FakeProc("NarakaBladepoint.exe")]
        with patch("core.detector.psutil.process_iter", return_value=fake):
            self.assertTrue(ProcessDetector._is_running(["NarakaBladepoint.exe"]))

    def test_falls_back_to_toolhelp_when_psutil_is_dead(self):
        with patch("core.detector.psutil.process_iter", side_effect=OSError("psutil 挂了")), \
                patch("core.proc_query._toolhelp_names",
                      return_value={4242: "fallback.exe"}):
            self.assertTrue(ProcessDetector._is_running(["fallback.exe"]))
            self.assertFalse(ProcessDetector._is_running(["nope.exe"]))


class TestIsRunning(unittest.TestCase):
    def setUp(self):
        p = patch("core.proc_query._toolhelp_names", _no_toolhelp)
        p.start()
        self.addCleanup(p.stop)

    def test_exact_name_match(self):
        fake = [_FakeProc("notepad.exe"), _FakeProc("explorer.exe")]
        with patch("core.detector.psutil.process_iter", return_value=fake):
            self.assertTrue(ProcessDetector._is_running(["notepad.exe"]))
            self.assertTrue(ProcessDetector._is_running(["EXPLORER.exe"]))
            self.assertFalse(ProcessDetector._is_running(["mspaint.exe"]))

    def test_omit_exe_suffix_still_matches(self):
        # ★ 用户写 notepad 也能匹配 notepad.exe
        fake = [_FakeProc("notepad.exe")]
        with patch("core.detector.psutil.process_iter", return_value=fake):
            self.assertTrue(ProcessDetector._is_running(["notepad"]))
            self.assertFalse(ProcessDetector._is_running(["explorer"]))

    def test_merge_uses_toolhelp_even_when_psutil_has_names(self):
        """★ 关键回归：psutil 能读到一堆系统进程但漏掉目标时，
        必须靠 Toolhelp 把目标补上（管理员/反作弊进程常见）。"""
        fake = [_FakeProc("explorer.exe"), _FakeProc("svchost.exe")]
        with patch("core.detector.psutil.process_iter", return_value=fake), \
                patch("core.proc_query._toolhelp_names",
                      return_value={100: "faketrigger.exe"}):
            self.assertTrue(ProcessDetector._is_running(["faketrigger.exe"]))
            self.assertTrue(ProcessDetector._is_running(["faketrigger"]))

    def test_toolhelp_failure_does_not_break_psutil(self):
        fake = [_FakeProc("notepad.exe")]
        with patch("core.detector.psutil.process_iter", return_value=fake), \
                patch("core.proc_query._toolhelp_names",
                      side_effect=OSError("快照失败")):
            self.assertTrue(ProcessDetector._is_running(["notepad.exe"]))

    def test_empty_names_returns_false(self):
        self.assertFalse(ProcessDetector._is_running([]))
        self.assertFalse(ProcessDetector._is_running(["", "  "]))

    def test_psutil_error_returns_false(self):
        def boom(*a, **k):
            raise RuntimeError("模拟 psutil 失败")
        with patch("core.detector.psutil.process_iter", side_effect=boom):
            self.assertFalse(ProcessDetector._is_running(["a.exe"]))


class TestDebounce(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def _make_detector(self, interval=0.5):
        det = ProcessDetector(interval=interval)
        self.assertEqual(det._debounce_count, 4)   # 2 秒 / 0.5 秒
        return det

    def test_start_trigger_after_debounce(self):
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "测试",
                          "procs": ["game.exe"], "trigger_mode": "start"}]
        det._states["P1"] = "stopped"
        det._stable_count["P1"] = 0

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        seq = iter([True] * 4 + [True, True])
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(6):
                det._tick()

        self.assertEqual(events, [("P1", "已启动")])   # 只触发一次

    def test_flicker_does_not_trigger(self):
        """短暂出现又消失（抖动）不应触发"""
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "测试",
                          "procs": ["game.exe"], "trigger_mode": "start"}]
        det._states["P1"] = "stopped"
        det._stable_count["P1"] = 0

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        # 2 次出现 → 消失 → 再出现 2 次（每次都不到防抖阈值）
        seq = iter([True, True, False, True, True, False])
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(6):
                det._tick()

        self.assertEqual(events, [])

    def test_close_trigger_after_debounce(self):
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "测试",
                          "procs": ["game.exe"], "trigger_mode": "close"}]
        det._states["P1"] = "running"
        det._stable_count["P1"] = 0

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        seq = iter([False] * 4)
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(4):
                det._tick()

        self.assertEqual(events, [("P1", "已关闭")])

    def test_both_directions_emit(self):
        """回归：状态双向变化都要发信号（进入/退出动作各用一方）"""
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "测试",
                          "procs": ["game.exe"], "trigger_mode": "start"}]
        det._states["P1"] = "stopped"
        det._stable_count["P1"] = 0

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        # 启动（4 tick 防抖）→ 触发「已启动」
        seq = iter([True] * 4 + [True] * 3 + [False] * 4)
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(11):
                det._tick()

        self.assertEqual(events, [("P1", "已启动"), ("P1", "已关闭")])

    def test_manual_mode_never_triggers(self):
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "测试",
                          "procs": ["game.exe"], "trigger_mode": "manual"}]
        det._states["P1"] = "stopped"
        det._stable_count["P1"] = 0

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        seq = iter([True] * 10)
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(10):
                det._tick()

        self.assertEqual(events, [])

    def test_empty_procs_skipped(self):
        det = self._make_detector()
        det._profiles = [{"id": "P1", "name": "空进程档案",
                          "procs": [], "trigger_mode": "start"}]
        det._states["P1"] = "stopped"
        det._stable_count["P1"] = 0
        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))
        for _ in range(5):
            det._tick()
        self.assertEqual(events, [])


class TestUpdateProfiles(unittest.TestCase):
    def test_stale_states_pruned(self):
        det = ProcessDetector(interval=1)
        det._states = {"P1": "stopped", "已删除的档案": "running"}
        det._stable_count = {"P1": 1, "已删除的档案": 3}
        det.update_profiles([{"id": "P1", "name": "a", "procs": ["x.exe"],
                              "trigger_mode": "start"}])
        self.assertNotIn("已删除的档案", det._states)
        self.assertNotIn("已删除的档案", det._stable_count)
        self.assertEqual(det._states["P1"], "stopped")

    def test_already_running_at_start_does_not_trigger(self):
        """回归：监控启动时游戏已在运行，不应被误判为「刚启动」"""
        det = ProcessDetector(interval=0.5)

        # 游戏已经在运行：update_profiles 初始化状态为 running
        with patch.object(ProcessDetector, "_is_running", return_value=True):
            det.update_profiles([
                {"id": "P1", "name": "测试", "procs": ["game.exe"],
                 "trigger_mode": "start"},
            ])

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        # 持续运行 10 个 tick：永远不应该触发
        with patch.object(ProcessDetector, "_is_running", return_value=True):
            for _ in range(10):
                det._tick()

        self.assertEqual(events, [])
        self.assertEqual(det._states["P1"], "running")

    def test_launch_after_monitor_start_triggers_once(self):
        """回归：监控中游戏才启动，防抖后触发且只触发一次"""
        det = ProcessDetector(interval=0.5)
        with patch.object(ProcessDetector, "_is_running", return_value=False):
            det.update_profiles([
                {"id": "P1", "name": "测试", "procs": ["game.exe"],
                 "trigger_mode": "start"},
            ])

        events = []
        det.triggered.connect(lambda pid, reason: events.append((pid, reason)))

        # 前 2 个 tick 未运行，之后启动并持续运行
        seq = iter([False, False] + [True] * 8)
        with patch.object(ProcessDetector, "_is_running",
                          side_effect=lambda procs: next(seq)):
            for _ in range(10):
                det._tick()

        self.assertEqual(events, [("P1", "已启动")])


if __name__ == "__main__":
    unittest.main()
