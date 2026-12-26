"""
自动化流程回归测试：
1. 进程关闭触发 → 执行退出动作（不是进入动作）
2. 执行器忙时触发排队不丢失，重复触发去重
3. 队列按顺序排空（曾因 QThread 生命周期竞态崩溃/挂起）
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402

from core.logger import Logger  # noqa: E402
from core.config import Config  # noqa: E402
from core.profile import ProfileManager  # noqa: E402


class _FakeMessageBox:
    """替代自绘 ConfirmDialog：不真弹窗，由 choice 决定用户选了哪一边。

    第 60 轮起「动作失败」提示从 QMessageBox 换成 ConfirmDialog，
    类的形状改成它真实的调用面（ask / exec / reject）。
    """
    choice = "skip"

    @classmethod
    def ask(cls, parent=None, title="", text="", ok_text="", cancel_text="",
            danger=False, informative="", kind=None, default_ok=False):
        return cls.choice == "skip"

    def __init__(self, parent=None, title="", text="", ok_text="",
                 cancel_text="", danger=False, informative="", kind=None,
                 default_ok=False):
        pass

    def exec(self):
        # QDialog.Accepted == 1 / Rejected == 0
        return 1 if _FakeMessageBox.choice == "skip" else 0

    def reject(self):
        pass


class _StubExecutor:
    """只提供页面用到的接口，避免测试里真的起线程/改系统"""

    def __init__(self, running=True):
        self._running = running
        self.decisions = []

    def isRunning(self):
        return self._running

    def submit_decision(self, decision):
        self.decisions.append(decision)


class TestAutomationFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def _wait_executors_idle(self, page, timeout_ms=5000):
        """等到执行器线程真正结束，再让 mock 撤掉。

        ★ 真实事故回归：执行器跑在 QThread 里，比 `with patch(...)` 活得久。
          以前测试在 app.exec() 返回后立刻退出 with 块，还活着的线程就拿着
          **真实的** core.sys_settings 去改开发者的显示器
          （2026-10-17 04:29 把显示器改成 1920x1080@60Hz）。
          这里必须在 mock 撤掉之前把所有线程等干净。
        """
        app = QApplication.instance()
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            app.processEvents()
            if not getattr(page, "_all_executors", None):
                return True
            time.sleep(0.02)
        return False

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmpdir.name) / "config.json"
        Config.init(path_override=self.cfg_path)
        Config.set("notify_each_action", False)
        Config.set("notify_on_complete", False)

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}

    def test_exit_actions_and_queue(self):
        from core.executor import ActionExecutor
        from ui.pages.automation_page import AutomationPage

        ProfileManager.create("测试档案")
        p = ProfileManager.get_current()
        p.actions = [{"type": "sleep", "param": "200"}]
        p.exit_actions = [{"type": "sleep", "param": "200"}]
        ProfileManager.update(p)

        page = AutomationPage()

        # 记录每个执行器实际执行的动作列表
        runs = []
        orig_init = ActionExecutor.__init__

        def spy_init(self, actions, silent=False, profile_name="",
                     exit_after_complete=False, parent=None,
                     profile_id=None, auto_restore=False):
            orig_init(self, actions, silent, profile_name,
                      exit_after_complete, parent,
                      profile_id=profile_id, auto_restore=auto_restore)
            runs.append(list(actions))

        failed = []

        def on_timeout():
            failed.append(f"流程超时：runs={len(runs)} pending={len(page._pending)}")
            QApplication.instance().exit(1)

        with patch.object(ActionExecutor, "__init__", spy_init):
            # 游戏关闭 → 执行退出动作
            page._on_detector_triggered(p.id, "已关闭")

            # 执行器忙时再触发：退出动作排队（重复的退出被去重）+ 进入动作排队
            def queue_more():
                page._on_detector_triggered(p.id, "已关闭")   # 去重
                page._on_detector_triggered(p.id, "已启动")   # 排队

            QTimer.singleShot(100, queue_more)
            QTimer.singleShot(3000, self._app.quit)
            QTimer.singleShot(6000, on_timeout)
            self._app.exec()

        self.assertEqual(failed, [], failed)
        self.assertEqual(len(page._pending), 0, "队列应排空")
        # 执行顺序：退出动作 → 排队的退出动作 → 排队的进入动作
        self.assertEqual(len(runs), 3, f"应执行 3 次，实际 {len(runs)}")
        self.assertEqual(runs[0], p.exit_actions)
        self.assertEqual(runs[1], p.exit_actions)
        self.assertEqual(runs[2], p.actions)

    # ★ 这两个测试用 mock 覆盖了 sys_settings 的写入接口、并在撤 mock 之前
    #   等执行器线程结束，所以这里关掉演练模式、跑真实的执行路径是安全的。
    #   （其余情况一律用 DONGYU_DRY_RUN=1 跑测试，见 tests/test_display_safety.py）
    @patch.dict(os.environ, {"DONGYU_DRY_RUN": ""})
    def test_enter_changes_exit_restores(self):
        """端到端：进入动作改分辨率记录快照 → 退出触发自动恢复原值"""
        from unittest.mock import patch
        from core.snapshot import SnapshotStore
        from ui.pages.automation_page import AutomationPage

        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

        ProfileManager.create("测试档案")
        p = ProfileManager.get_current()
        p.actions = [{"type": "resolution", "param": "1920x1080"}]
        p.exit_actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(p)

        page = AutomationPage()

        call_log = []

        def fake_get_current():
            return {"w": 2560, "h": 1440, "hz": 165, "bpp": 32}

        def fake_set_res(w, h, hz=None):
            call_log.append((w, h, hz))
            return True, "ok"

        failed = []

        def on_timeout():
            failed.append(f"流程超时：calls={call_log}")
            QApplication.instance().exit(1)

        def finish():
            # ★ hz 不再断言为 None：312a60a 之后执行器会显式沿用当前刷新率
            #   （hz=None 曾经会命中枚举到的第一个模式 = 60Hz，正是事故成因）
            ok = (len(call_log) >= 2
                  and call_log[0][0] == 1920 and call_log[0][1] == 1080
                  and call_log[1] == (2560, 1440, 165))
            if not ok:
                failed.append(f"调用序列不对：{call_log}")
            if SnapshotStore.has_pending():
                failed.append("快照未清空")
            self._app.quit()

        # ★ patch 必须覆盖 app.exec()（执行器在后台线程运行）
        with patch("core.sys_settings.get_current_resolution",
                   fake_get_current), \
             patch("core.sys_settings.set_resolution", fake_set_res):
            page._on_detector_triggered(p.id, "已启动")
            QTimer.singleShot(150, lambda: page._on_detector_triggered(
                p.id, "已关闭"))
            QTimer.singleShot(1500, finish)
            QTimer.singleShot(5000, on_timeout)
            self._app.exec()
            # ★ 必须在 mock 撤掉之前把后台线程等干净（见 _wait_executors_idle）
            if not self._wait_executors_idle(page):
                failed.append("执行器线程未在超时内结束（mock 撤掉后会打到真实显示器）")

        self.assertEqual(failed, [], failed)

    @patch.dict(os.environ, {"DONGYU_DRY_RUN": ""})
    def test_queued_exit_still_restores(self):
        """
        回归（真实事故）：退出在「进入动作还在执行」时触发会走排队分支，
        此时快照可能尚未记录；恢复必须在排队项真正执行时判断，
        不能因为触发时刻查不到快照就漏掉恢复。
        """
        from unittest.mock import patch
        from core.snapshot import SnapshotStore
        from ui.pages.automation_page import AutomationPage

        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

        ProfileManager.create("测试档案")
        p = ProfileManager.get_current()
        p.actions = [{"type": "resolution", "param": "1920x1080"}]
        p.exit_actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(p)

        page = AutomationPage()
        call_log = []

        def fake_get_current():
            return {"w": 2560, "h": 1440, "hz": 180, "bpp": 32}

        def fake_set_res(w, h, hz=None):
            call_log.append((w, h, hz))
            return True, "ok"

        failed = []

        def finish():
            if (len(call_log) != 2
                    or call_log[0] != (1920, 1080, None)
                    or call_log[1] != (2560, 1440, 180)):
                failed.append(f"调用序列不对：{call_log}")
            if SnapshotStore.has_pending():
                failed.append("快照未清空")
            self._app.quit()

        def on_timeout():
            failed.append(f"流程超时：calls={call_log}")
            QApplication.instance().exit(1)

        # ★ patch 必须覆盖 app.exec()（执行器在后台线程运行）
        with patch("core.sys_settings.get_current_resolution",
                   fake_get_current), \
             patch("core.sys_settings.set_resolution", fake_set_res):
            # 进入动作先触发（分辨率，全程约 400ms）
            page._on_detector_triggered(p.id, "已启动")

            # 50ms 后触发退出：执行器仍在忙 → 走排队分支
            QTimer.singleShot(50, lambda: page._on_detector_triggered(
                p.id, "已关闭"))
            QTimer.singleShot(2500, finish)
            QTimer.singleShot(6000, on_timeout)
            self._app.exec()
            # ★ 同上：mock 撤掉前必须等线程结束
            if not self._wait_executors_idle(page):
                failed.append("执行器线程未在超时内结束（mock 撤掉后会打到真实显示器）")

        self.assertEqual(failed, [], failed)


    def test_failure_dialog_maps_buttons_to_decision(self):
        from ui.pages.automation_page import AutomationPage

        ProfileManager.create("测试档案")
        page = AutomationPage()

        ex = _StubExecutor()
        with patch("ui.pages.automation_page.ConfirmDialog", _FakeMessageBox):
            _FakeMessageBox.choice = "skip"
            page._on_decision_required(ex, "改分辨率", "驱动报错")
            _FakeMessageBox.choice = "stop"
            page._on_decision_required(ex, "改分辨率", "驱动报错")

        self.assertEqual(ex.decisions, ["skip", "stop"])
        self.assertEqual(page._fail_boxes, [])   # 弹窗引用用完即清

        # 执行器已停止：不再弹窗，直接按「停止」回复，避免线程卡住
        stopped = _StubExecutor(running=False)
        with patch("ui.pages.automation_page.ConfirmDialog", _FakeMessageBox):
            page._on_decision_required(stopped, "改分辨率", "驱动报错")
        self.assertEqual(stopped.decisions, ["stop"])


if __name__ == "__main__":
    unittest.main()
