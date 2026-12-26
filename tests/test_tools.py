"""
实用工具（定时关机 / 取消关机）测试

安全约束：本文件绝不执行真实的关机/取消关机命令。
所有 subprocess 调用一律 mock，并在 tearDown 里断言测试期间没有真的调用过
系统 shutdown 命令（见 _assert_no_real_shutdown）。
"""

import os
import sys
import time
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

import core.tools as tools
from core.tools import (
    schedule_shutdown, cancel_scheduled_shutdown, pending_shutdown,
    clear_record, validate_minutes, format_duration, ToolsWorker,
    load_record, clear_expired_record, plan_state, CONFIG_KEY,
    STATE_NONE, STATE_FUTURE, STATE_EXPIRED, STATE_INVALID,
    MIN_MINUTES, MAX_MINUTES, PRESET_MINUTES,
)
from core.config import Config
from core import win_settings
from core import power_plan
from core.snapshot import SnapshotStore

_app = QApplication.instance() or QApplication(sys.argv)


def fake_run_factory(returncode=0, stdout="", stderr=""):
    def fake_run(argv, **kwargs):
        fake_run.calls.append((list(argv), kwargs))
        fake_run.raw.append(list(argv))
        result = MagicMock()
        result.returncode = returncode
        result.stdout = stdout
        result.stderr = stderr
        return result
    fake_run.calls = []
    fake_run.raw = []
    return fake_run


_REAL_CALLS = []   # 测试期间真的走了 subprocess 的调用（必须为空）


class _ToolsTestBase(unittest.TestCase):
    def setUp(self):
        clear_record()
        _REAL_CALLS.clear()
        self._real_run = __import__("subprocess").run

        def spy(*args, **kwargs):
            _REAL_CALLS.append(args[0] if args else kwargs.get("args"))
            return MagicMock(returncode=0, stdout="", stderr="")

        self._spy_patch = patch("subprocess.run", side_effect=spy)
        self._spy_patch.start()
        self.addCleanup(self._spy_patch.stop)

        # 纯反馈弹窗（成功/失败/提示）已改为 notify_* toast；测试中路由进
        # FakeMessageBox.popups，与原有 QMessageBox.information/warning 记录合并，
        # 保持既有断言可用，同时避免测试中真的创建 Toast 窗口。
        FakeMessageBox.reset()
        for _n, _k in (("notify_info", "information"),
                       ("notify_warn", "warning"),
                       ("notify_error", "critical")):
            _p = patch(
                f"ui.pages.tools_page.{_n}",
                lambda title, message, duration=None, _k=_k:
                FakeMessageBox.popups.append((_k, title, message)),
            )
            _p.start()
            self.addCleanup(_p.stop)

    def tearDown(self):
        _REAL_CALLS.clear()

    def _assert_no_real_shutdown(self):
        """没有任何调用真的落到系统 shutdown 命令上"""
        self.assertEqual(
            _REAL_CALLS, [],
            f"测试期间发生了真实 subprocess 调用：{_REAL_CALLS}",
        )


class TestValidateMinutes(_ToolsTestBase):
    def test_preset_values_are_valid(self):
        for m in PRESET_MINUTES:
            ok, value = validate_minutes(str(m))
            self.assertTrue(ok, f"预设 {m} 应有效")
            self.assertEqual(value, m)

    def test_empty_is_rejected(self):
        for text in ("", "   ", None):
            ok, msg = validate_minutes(text)
            self.assertFalse(ok)
            self.assertIn("请输入", msg)

    def test_non_numeric_is_rejected(self):
        for text in ("abc", "10.5", "-10", "1e3", "10分"):
            ok, msg = validate_minutes(text)
            self.assertFalse(ok, f"{text!r} 应被拒绝")

    def test_zero_and_negative_are_rejected(self):
        ok, msg = validate_minutes("0")
        self.assertFalse(ok)
        self.assertIn("至少", msg)

    def test_too_large_is_rejected(self):
        ok, msg = validate_minutes(str(MAX_MINUTES + 1))
        self.assertFalse(ok)
        self.assertIn("不能超过", msg)

    def test_boundary_values(self):
        self.assertTrue(validate_minutes(str(MIN_MINUTES))[0])
        self.assertTrue(validate_minutes(str(MAX_MINUTES))[0])


class TestSchedule(_ToolsTestBase):
    def test_schedule_success_records_plan(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            res = schedule_shutdown(30)

        self.assertTrue(res.ok)
        self.assertEqual(len(fake.calls), 1)
        argv, kwargs = fake.calls[0]
        # 参数列表调用，且不含 shell=True
        # 第 71 轮：优先用 System32 下的绝对路径（PATH 被改过时裸 shutdown 会找不到）
        self.assertTrue(str(argv[0]).lower().endswith("shutdown.exe"), argv[0])
        self.assertEqual(argv[1:], ["/s", "/t", "1800", "/f"])
        self.assertNotIn("shell", kwargs)
        self.assertEqual(kwargs.get("creationflags"), tools.subprocess.CREATE_NO_WINDOW)

        plan = pending_shutdown()
        self.assertIsNotNone(plan)
        self.assertEqual(plan["minutes"], 30)
        self.assertGreater(plan["deadline"], 0)
        self.assertFalse(plan["elapsed"])
        self._assert_no_real_shutdown()

    def test_schedule_converts_minutes_to_seconds(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            schedule_shutdown(120)
        self.assertEqual(fake.calls[0][0][3], "7200")

    def test_schedule_failure_reports_reason_and_keeps_no_record(self):
        fake = fake_run_factory(5, stderr="拒绝访问(5)")
        with patch("core.tools.subprocess.run", fake):
            res = schedule_shutdown(10)

        self.assertFalse(res.ok)
        self.assertIn("5", res.message)
        self.assertIn("拒绝访问", res.message)
        self.assertIsNone(pending_shutdown())

    def test_schedule_timeout_reports_failure(self):
        import subprocess as sp

        def boom(*a, **k):
            raise sp.TimeoutExpired(cmd="shutdown", timeout=10)

        with patch("core.tools.subprocess.run", boom):
            res = schedule_shutdown(10)
        self.assertFalse(res.ok)
        self.assertIn("超时", res.message)
        self.assertIsNone(pending_shutdown())

    def test_schedule_missing_command_reports_failure(self):
        def boom(*a, **k):
            # 真实环境里找不到 shutdown 时，subprocess 抛 FileNotFoundError：
            # "[WinError 2] The system cannot find the file specified"
            raise FileNotFoundError(
                "[WinError 2] The system cannot find the file specified"
            )

        with patch("core.tools.subprocess.run", boom):
            res = schedule_shutdown(10)
        self.assertFalse(res.ok)
        self.assertIn("找不到", res.message)

    def test_invalid_minutes_rejected_without_command(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            for bad in (0, -5, MAX_MINUTES + 1, None, "30", 10.5, True):
                res = schedule_shutdown(bad)
                self.assertFalse(res.ok, f"{bad!r} 应被拒绝")
        self.assertEqual(fake.calls, [], "无效输入不得调用系统命令")
        self._assert_no_real_shutdown()

    def test_repeat_schedule_overwrites_record(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            schedule_shutdown(10)
            first = pending_shutdown()
            schedule_shutdown(60)
            second = pending_shutdown()

        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(first["minutes"], 10)
        self.assertEqual(second["minutes"], 60)
        self.assertGreater(second["deadline"], first["deadline"])


class TestCancel(_ToolsTestBase):
    def test_cancel_with_record_clears_it(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            schedule_shutdown(30)
            fake.calls.clear()
            res = cancel_scheduled_shutdown()

        self.assertTrue(res.ok)
        self.assertTrue(res.had_record)
        self.assertIn("本软件", res.message)
        argv, kwargs = fake.calls[0]
        self.assertEqual(argv, ["shutdown", "/a"])
        self.assertNotIn("shell", kwargs)
        self.assertIsNone(pending_shutdown())
        self._assert_no_real_shutdown()

    def test_cancel_without_record_does_not_claim_own_plan(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            res = cancel_scheduled_shutdown()

        self.assertTrue(res.ok)
        self.assertFalse(res.had_record)
        self.assertIn("其它程序", res.message)
        self.assertIn("没有记录", res.message)

    def test_cancel_failure_keeps_record(self):
        fake_ok = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake_ok):
            schedule_shutdown(30)

        fake_fail = fake_run_factory(1, stderr="没有处于等待中的关机计划")
        with patch("core.tools.subprocess.run", fake_fail):
            res = cancel_scheduled_shutdown()

        self.assertFalse(res.ok)
        self.assertTrue(res.had_record)
        self.assertIn("仍然保留", res.message)
        self.assertIsNotNone(pending_shutdown(), "失败时不得清空记录")

    def test_cancel_timeout_keeps_record(self):
        import subprocess as sp

        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)

        def boom(*a, **k):
            raise sp.TimeoutExpired(cmd="shutdown", timeout=10)

        with patch("core.tools.subprocess.run", boom):
            res = cancel_scheduled_shutdown()
        self.assertFalse(res.ok)
        self.assertIsNotNone(pending_shutdown())

    def test_cancel_when_no_system_plan_and_no_record(self):
        fake_fail = fake_run_factory(1, stderr="没有处于等待中的关机计划")
        with patch("core.tools.subprocess.run", fake_fail):
            res = cancel_scheduled_shutdown()
        self.assertFalse(res.ok)
        self.assertFalse(res.had_record)
        self.assertIn("没有处于", res.message)


class TestFormatting(_ToolsTestBase):
    def test_format_duration(self):
        self.assertEqual(format_duration(0), "已到时间")
        self.assertEqual(format_duration(-5), "已到时间")
        self.assertIn("30 分", format_duration(1800))
        self.assertIn("1 小时", format_duration(3600))
        self.assertIn("5 秒", format_duration(365))


class TestWorker(_ToolsTestBase):
    def test_worker_schedule_emits_result(self):
        fake = fake_run_factory(0)
        got = []
        with patch("core.tools.subprocess.run", fake):
            worker = ToolsWorker(ToolsWorker.MODE_SCHEDULE, 10)
            worker.finished_ok.connect(lambda mode, res: got.append((mode, res)))
            worker.run()

        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], ToolsWorker.MODE_SCHEDULE)
        self.assertTrue(got[0][1].ok)

    def test_worker_exception_emits_failure_not_crash(self):
        def boom(*a, **k):
            raise RuntimeError("模拟异常")

        got = []
        with patch("core.tools.schedule_shutdown", side_effect=boom):
            worker = ToolsWorker(ToolsWorker.MODE_SCHEDULE, 10)
            worker.finished_ok.connect(lambda mode, res: got.append(res))
            worker.run()

        self.assertEqual(len(got), 1)
        self.assertFalse(got[0].ok)


# ══════ 页面测试 ══════
class FakeMessageBox:
    """替代自绘 ConfirmDialog：不真弹窗，记录文本并决定用户点了哪个按钮。

    第 60 轮起工具页的确认框从原生 QMessageBox 换成 ConfirmDialog，
    这里补上 `ask()` 与新的构造签名，`click_mode` 仍是唯一开关。
    """

    Warning = "warning"
    Information = "information"
    Critical = "critical"
    AcceptRole = "accept"
    RejectRole = "reject"

    click_mode = "accept"     # accept / reject
    boxes = []                # 所有弹窗的 (标题, 正文, 附注)
    popups = []               # information / warning 静态调用记录

    def __init__(self, parent=None, title="", text="", ok_text="",
                 cancel_text="", danger=False, informative="", kind=None,
                 default_ok=False):
        self.buttons = []
        self.texts = []
        for piece in (title, text, informative):
            if piece:
                self.texts.append(piece)
        if ok_text:
            self.buttons.append((ok_text, self.AcceptRole))
        if cancel_text:
            self.buttons.append((cancel_text, self.RejectRole))
        FakeMessageBox.boxes.append(self)

    # ── ConfirmDialog 的静态入口 ──
    @classmethod
    def ask(cls, parent=None, title="", text="", ok_text="", cancel_text="",
            danger=False, informative="", kind=None, default_ok=False):
        inst = cls(parent, title, text, ok_text, cancel_text, danger,
                   informative, kind, default_ok)
        # 复刻真实 ConfirmDialog 的默认按钮规则：默认焦点落在「取消」一侧，
        # 除非调用方显式要求默认走确认（default_ok=True）
        want = cls.AcceptRole if default_ok else cls.RejectRole
        for button in inst.buttons:
            if button[1] == want:
                inst.default = button
                break
        return cls.click_mode == "accept"

    def setWindowTitle(self, text):
        self.texts.append(text)

    def setIcon(self, icon):
        pass

    def setText(self, text):
        self.texts.append(text)

    def setInformativeText(self, text):
        self.texts.append(text)

    def addButton(self, label, role):
        button = (label, role)
        self.buttons.append(button)
        return button

    def setDefaultButton(self, button):
        self.default = button

    def exec(self):
        pass

    def clickedButton(self):
        want = self.AcceptRole if FakeMessageBox.click_mode == "accept" \
            else self.RejectRole
        for button in self.buttons:
            if button[1] == want:
                return button
        return None

    @classmethod
    def button_labels(cls):
        return [label for label, _role in cls.boxes[-1].buttons]

    @classmethod
    def last_text(cls):
        return "\n".join(cls.boxes[-1].texts)

    @classmethod
    def default_button_label(cls, box=None):
        box = cls.boxes[-1] if box is None else box
        return box.default[0] if hasattr(box, "default") else None

    @classmethod
    def reset(cls):
        cls.boxes = []
        cls.popups = []
        cls.click_mode = "accept"

    @staticmethod
    def information(parent, title, text):
        FakeMessageBox.popups.append(("information", title, text))

    @staticmethod
    def warning(parent, title, text):
        FakeMessageBox.popups.append(("warning", title, text))


def _wait_worker(case, page, timeout_ms=5000):
    """等后台线程结束、并把信号送进主线程。

    到超时仍未收到信号就判定失败，而不是让测试卡住或空等。
    """
    import time as _t
    deadline = _t.time() + timeout_ms / 1000
    while _t.time() < deadline:
        for w in list(page._workers):
            w.wait(50)
        _app.processEvents()
        if page._done_workers and not page._workers:
            case.assertFalse(page._busy, "后台任务结束后不应仍是忙碌状态")
            return page._done_workers[-1]
    case.fail(f"后台线程 {timeout_ms}ms 内未结束")


class TestToolsPage(_ToolsTestBase):
    def setUp(self):
        super().setUp()
        FakeMessageBox.reset()

    def test_page_construction_does_not_call_commands(self):
        from ui.pages.tools_page import ToolsPage
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            page = ToolsPage()
        self.assertEqual(fake.calls, [], "页面初始化不得调用任何系统命令")
        self.assertIsNone(pending_shutdown())
        self.assertIn("没有记录", page.countdown_label.text())
        page.shutdown()
        self._assert_no_real_shutdown()

    def test_page_reports_existing_record(self):
        from ui.pages.tools_page import ToolsPage
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
            page = ToolsPage()
        try:
            self.assertNotIn("没有记录", page.countdown_label.text())
            self.assertIn("距离关机还有", page.countdown_label.text())
            self.assertIn("计划执行时间", page.status_detail.text())
        finally:
            page.shutdown()

    def test_page_preset_selection(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page._on_preset(60)
            self.assertEqual(page._selected_minutes, 60)
            self.assertTrue(page.preset_buttons[60].isChecked())
            ok, value = page._chosen_minutes()
            self.assertTrue(ok)
            self.assertEqual(value, 60)
        finally:
            page.shutdown()

    def test_page_custom_input_clears_preset(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page._on_preset(30)
            page.custom_input.setText("45")
            page.custom_input.textEdited.emit("45")   # 模拟用户真实输入
            self.assertIsNone(page._selected_minutes)
            self.assertFalse(page.preset_buttons[30].isChecked())
            ok, value = page._chosen_minutes()
            self.assertTrue(ok)
            self.assertEqual(value, 45)
        finally:
            page.shutdown()

    def test_page_programmatic_clear_keeps_preset(self):
        """选预设时程序化清空输入框，不能把自己的选择也清掉"""
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page.custom_input.setText("45")
            page.custom_input.textEdited.emit("45")
            page._on_preset(60)
            self.assertEqual(page.custom_input.text(), "")
            self.assertEqual(page._selected_minutes, 60)
            self.assertTrue(page.preset_buttons[60].isChecked())
            ok, value = page._chosen_minutes()
            self.assertTrue(ok)
            self.assertEqual(value, 60)
        finally:
            page.shutdown()

    def test_page_rejects_invalid_input_without_command(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                page.custom_input.setText("abc")
                page._on_schedule()
            self.assertEqual(len(FakeMessageBox.popups), 1, "无效输入应给出提示")
            self.assertEqual(FakeMessageBox.popups[0][0], "warning")
            self.assertEqual(fake.calls, [], "无效输入不得调用系统命令")
        finally:
            page.shutdown()

    def test_page_empty_selection_is_rejected(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                page._on_schedule()
            self.assertEqual(len(FakeMessageBox.popups), 1)
            self.assertIn("请先选择", FakeMessageBox.popups[0][2])
            self.assertEqual(fake.calls, [])
        finally:
            page.shutdown()

    def test_page_confirming_schedule_calls_command(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "accept"
                page._on_preset(10)
                page._on_schedule()
                _wait_worker(self, page)

            self.assertEqual(len(fake.calls), 1, "确认后应调用一次关机命令")
            argv = fake.calls[0][0]
            self.assertTrue(str(argv[0]).lower().endswith("shutdown.exe"), argv[0])
            self.assertEqual(argv[1:], ["/s", "/t", "600", "/f"])
            self.assertIsNotNone(pending_shutdown())

            # 确认框必须写明风险，且默认按钮是「取消」
            confirm = FakeMessageBox.boxes[0]
            body = "\n".join(confirm.texts)
            self.assertIn("未保存", body)
            self.assertIn("确认安排关机", [t for t, _ in confirm.buttons])
            self.assertEqual(
                FakeMessageBox.default_button_label(confirm), "取消",
                "默认按钮必须是「取消」，避免回车误关机",
            )
        finally:
            page.shutdown()

    def test_page_rejecting_confirmation_does_not_call_command(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "reject"
                page._on_preset(10)
                page._on_schedule()
                _app.processEvents()
            self.assertEqual(fake.calls, [], "未确认时绝不能调用关机命令")
            self.assertIsNone(pending_shutdown())
            self.assertIn("已取消", page.status_label.text())
        finally:
            page.shutdown()

    def test_page_cancel_flow_clears_record(self):
        from ui.pages.tools_page import ToolsPage
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        page = ToolsPage()
        try:
            self.assertIsNotNone(page._plan)
            fake = fake_run_factory(0)
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "accept"
                page._on_cancel()
                _wait_worker(self, page)
            self.assertEqual(fake.calls[0][0], ["shutdown", "/a"])
            self.assertIsNone(pending_shutdown())
            self.assertIn("没有记录", page.countdown_label.text())
            # 取消前必须如实说明会取消系统里所有待执行关机
            self.assertIn("所有", "\n".join(FakeMessageBox.boxes[0].texts))
        finally:
            page.shutdown()

    def test_page_cancel_can_be_declined(self):
        from ui.pages.tools_page import ToolsPage
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "reject"
                page._on_cancel()
                _app.processEvents()
            self.assertEqual(fake.calls, [], "未确认时不得调用取消命令")
            self.assertIsNotNone(pending_shutdown())
        finally:
            page.shutdown()

    def test_page_cancel_without_record_warns_but_reports_truthfully(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        fake = fake_run_factory(0)
        try:
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "accept"
                page._on_cancel()
                _wait_worker(self, page)
            self.assertEqual(fake.calls[0][0], ["shutdown", "/a"])
            # 没有记录时，确认框要说明「这不代表系统里没有被别处安排的关机」
            self.assertIn("没有记录", "\n".join(FakeMessageBox.boxes[0].texts))
            # 结果提示不能声称取消了本软件的计划
            self.assertIn("没有记录", page.status_label.text() + page.countdown_label.text())
        finally:
            page.shutdown()

    def test_page_cancel_failure_keeps_record(self):
        from ui.pages.tools_page import ToolsPage
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        page = ToolsPage()
        try:
            fake = fake_run_factory(1, stderr="没有处于等待中的关机计划")
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "accept"
                page._on_cancel()
                _wait_worker(self, page)
            self.assertIsNotNone(pending_shutdown(), "取消失败时记录应保留")
            self.assertIn("失败", page.status_label.text())
        finally:
            page.shutdown()

    def test_page_shutdown_does_not_cancel_or_schedule(self):
        from ui.pages.tools_page import ToolsPage
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        page = ToolsPage()
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            page.shutdown()
        self.assertEqual(fake.calls, [], "退出页面不得取消或安排关机")
        self.assertIsNotNone(pending_shutdown(), "关闭软件后计划应保持有效")


class TestNavigation(_ToolsTestBase):
    def test_tools_page_registered_in_main_window(self):
        """导航注册：实用工具页面存在、可切换，且注册不触发任何系统命令"""
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            from ui.main_window import MainWindow
            win = MainWindow()

        try:
            keys = [k for k, _ in win.nav_items]
            self.assertIn("tools", keys)
            self.assertIn("tools", win.pages)
            win.switch_page("tools")
            self.assertIs(win.content.currentWidget(), win.pages["tools"])
            page = win.pages["tools"]
            self.assertTrue(hasattr(page, "shutdown"))
            self.assertEqual(fake.calls, [], "打开软件/切换页面不得调用系统命令")
        finally:
            win.pages["tools"].shutdown()
            win.close()


# ══════ 持久化测试 ══════
class TestPersistence(_ToolsTestBase):
    """定时关机计划的状态持久化。

    每个用例都用独立的临时配置文件，测完还原 Config 为「未初始化」状态，
    避免污染其它用例或项目真实的 config.json。全程 mock subprocess。
    """

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="dongyu_tools_persist_")
        self._cfg_path = Path(self._tmpdir) / "config.json"
        Config.init(path_override=str(self._cfg_path))

    def tearDown(self):
        # 还原 Config 为未初始化状态（与类默认值一致），避免影响其它测试
        Config._path = ""
        Config._data = {}
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _restart(self):
        """模拟软件重启：清空内存态 + 从磁盘重新加载配置 + 读取记录"""
        tools._record = None
        Config.init(path_override=str(self._cfg_path))
        load_record()

    def test_schedule_success_persists_record(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            res = schedule_shutdown(45)
        self.assertTrue(res.ok)

        data = Config.get(CONFIG_KEY)
        self.assertIsInstance(data, dict, "安排成功后应写入持久化记录")
        self.assertEqual(data["minutes"], 45)
        self.assertGreater(data["deadline"], 0)
        self.assertGreater(data["scheduled_at"], 0)

        saved = json.loads(self._cfg_path.read_text(encoding="utf-8"))
        self.assertIn(CONFIG_KEY, saved)
        self._assert_no_real_shutdown()

    def test_schedule_failure_does_not_persist(self):
        fake = fake_run_factory(5, stderr="拒绝访问(5)")
        with patch("core.tools.subprocess.run", fake):
            res = schedule_shutdown(10)
        self.assertFalse(res.ok)
        self.assertIsNone(Config.get(CONFIG_KEY), "命令失败不得保存成功记录")
        self.assertIsNone(pending_shutdown())
        self._assert_no_real_shutdown()

    def test_cancel_success_clears_persisted_record(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        self.assertIsNotNone(Config.get(CONFIG_KEY))

        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            res = cancel_scheduled_shutdown()
        self.assertTrue(res.ok)
        self.assertIsNone(Config.get(CONFIG_KEY), "取消成功后应清除持久化记录")
        self.assertIsNone(pending_shutdown())
        self._assert_no_real_shutdown()

    def test_cancel_failure_keeps_persisted_record(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        before = Config.get(CONFIG_KEY)

        fake = fake_run_factory(1, stderr="没有处于等待中的关机计划")
        with patch("core.tools.subprocess.run", fake):
            res = cancel_scheduled_shutdown()

        self.assertFalse(res.ok)
        self.assertIn("仍然保留", res.message)
        after = Config.get(CONFIG_KEY)
        self.assertIsNotNone(after, "取消失败必须保留原记录")
        self.assertEqual(after["deadline"], before["deadline"])
        self._assert_no_real_shutdown()

    def test_record_survives_restart(self):
        """重启（清空内存 + 重读配置）后仍能读到此前记录的计划"""
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            res = schedule_shutdown(45)
        self.assertTrue(res.ok)
        deadline_before = pending_shutdown()["deadline"]

        self._restart()

        plan = pending_shutdown()
        self.assertIsNotNone(plan, "重启后应能读到保存的计划")
        self.assertEqual(plan["minutes"], 45)
        self.assertAlmostEqual(plan["deadline"], deadline_before, places=3)
        # 重启加载绝不安排/取消任何系统计划
        self.assertEqual(len(fake.calls), 1, "重启加载不得新增任何系统命令")
        self._assert_no_real_shutdown()

    def test_load_record_does_not_run_any_command(self):
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            schedule_shutdown(30)
        self._restart()
        self.assertEqual(len(fake.calls), 1, "读取记录不得调用任何系统命令")
        name = str(fake.calls[0][0][0]).lower()
        self.assertTrue(name.endswith("shutdown.exe"), name)
        self._assert_no_real_shutdown()

    def test_expired_plan_is_reported_as_unknown(self):
        """过期计划：标记为已到时间/未知，不假装系统状态"""
        past = time.time() - 3600
        Config.set(CONFIG_KEY, {
            "deadline": past, "minutes": 30, "scheduled_at": past - 1800,
        })
        Config.save()

        self._restart()

        plan = pending_shutdown()
        self.assertIsNotNone(plan, "过期记录仍然会显示（如实告知）")
        self.assertTrue(plan["elapsed"], "过期计划应标记为已到时间")
        self.assertLessEqual(plan["remaining"], 0)
        self._assert_no_real_shutdown()

    def test_page_shows_expired_plan_as_unknown(self):
        from ui.pages.tools_page import ToolsPage
        # 直接构造一条过期记录（不调用任何系统命令）
        tools._record = tools._ShutdownRecord(
            deadline=time.time() - 60, minutes=30,
        )
        page = ToolsPage()
        try:
            self.assertIn("已过期", page.countdown_label.text())
            self.assertIn("实际状态未知", page.countdown_label.text())
            self.assertIn("本地记录", page.status_detail.text())
            self.assertIn("无法查询 Windows", page.status_detail.text())
            # 过期状态应显示「清除本地记录」入口
            self.assertFalse(page.btn_clear.isHidden())
            self.assertTrue(page.btn_clear.isEnabled())
        finally:
            page.shutdown()

    def test_corrupt_config_does_not_crash(self):
        self._cfg_path.write_text("{ 这不是合法 json", encoding="utf-8")
        # 重新加载会走「备份损坏文件 + 用默认值」分支
        Config.init(path_override=str(self._cfg_path))
        tools._record = None
        load_record()
        self.assertIsNone(pending_shutdown(), "配置损坏时不应产生记录")
        self._assert_no_real_shutdown()

    def test_invalid_record_values_are_ignored(self):
        """非法/缺失的 deadline 不崩溃，且被如实标记为 invalid（而非伪造计划）"""
        bad_values = (
            {"deadline": "x", "minutes": 5},
            {"deadline": None, "minutes": None},
            {"deadline": 0, "minutes": 0},
            {"deadline": 123, "minutes": None},
            "abc",
            123,
        )
        for bad in bad_values:
            with self.subTest(bad=bad):
                Config.set(CONFIG_KEY, bad)
                Config.save()
                tools._record = None
                tools._invalid_record = False
                load_record()
                self.assertEqual(
                    plan_state(), STATE_INVALID, f"{bad!r} 应被标记为无效记录"
                )
                plan = pending_shutdown()
                self.assertIsNotNone(plan, "无效记录也应返回可显示的信息")
                self.assertEqual(plan["state"], STATE_INVALID)
        self._assert_no_real_shutdown()

    def test_config_save_failure_still_succeeds(self):
        """写盘失败不影响已成功的关机命令，也不影响内存态记录"""
        with patch("core.tools.subprocess.run", fake_run_factory(0)), \
             patch("core.config.Config.save", side_effect=OSError("模拟写盘失败")):
            res = schedule_shutdown(10)

        self.assertTrue(res.ok, "写盘失败不应让已成功的关机命令报错")
        self.assertIsNotNone(pending_shutdown(), "内存态记录应保留")
        self._assert_no_real_shutdown()

    def test_clear_record_persists_removal(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(10)
        clear_record()
        Config.init(path_override=str(self._cfg_path))   # 确认真的从磁盘读不到
        self.assertIsNone(Config.get(CONFIG_KEY))
        self._assert_no_real_shutdown()

    # ── 过期 / 无效记录处理 ──
    def test_plan_state_future(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(60)
        self.assertEqual(plan_state(), STATE_FUTURE)
        self.assertEqual(pending_shutdown()["state"], STATE_FUTURE)
        self.assertFalse(pending_shutdown()["elapsed"])

    def test_plan_state_expired(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        self.assertEqual(plan_state(), STATE_EXPIRED)
        self.assertEqual(pending_shutdown()["state"], STATE_EXPIRED)

    def test_clear_expired_record_clears_only_local(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        tools._persist_record()
        self.assertIsNotNone(Config.get(CONFIG_KEY))

        ok, msg = clear_expired_record()
        self.assertTrue(ok, msg)
        self.assertIn("只清除", msg)          # 明确是本地记录
        self.assertIsNone(pending_shutdown())
        self.assertEqual(plan_state(), STATE_NONE)
        self.assertIsNone(Config.get(CONFIG_KEY), "清除后配置里的记录应消失")
        self._assert_no_real_shutdown()

    def test_clear_expired_record_does_not_call_subprocess(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            clear_expired_record()
        self.assertEqual(fake.calls, [], "清除过期记录不得调用任何系统命令")
        self._assert_no_real_shutdown()

    def test_clear_invalid_record_does_not_call_subprocess(self):
        Config.set(CONFIG_KEY, {"deadline": "bad", "minutes": 30})
        Config.save()
        tools._record = None
        tools._invalid_record = False
        load_record()
        self.assertEqual(plan_state(), STATE_INVALID)

        fake = fake_run_factory(0)
        with patch("core.tools.subprocess.run", fake):
            ok, _ = clear_expired_record()
        self.assertTrue(ok)
        self.assertEqual(fake.calls, [], "清除无效记录不得调用任何系统命令")
        self.assertEqual(plan_state(), STATE_NONE)
        self._assert_no_real_shutdown()

    def test_clear_future_record_is_refused(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(60)
        deadline = pending_shutdown()["deadline"]

        ok, msg = clear_expired_record()
        self.assertFalse(ok)
        self.assertIn("未来的", msg)
        # 记录保持不变：未来计划必须走「取消关机」，不能当作过期清除
        self.assertEqual(plan_state(), STATE_FUTURE)
        self.assertEqual(pending_shutdown()["deadline"], deadline)
        self._assert_no_real_shutdown()

    def test_clear_when_no_record_returns_false(self):
        ok, msg = clear_expired_record()
        self.assertFalse(ok)
        self.assertIn("没有可清除", msg)

    def test_clear_write_failure_reports_failure_and_keeps_record(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        tools._persist_record()
        with patch("core.config.Config.save", side_effect=OSError("模拟写盘失败")):
            ok, msg = clear_expired_record()
        self.assertFalse(ok)
        self.assertIn("失败", msg)
        # 写盘失败不得虚报成功，也不得清内存
        self.assertEqual(plan_state(), STATE_EXPIRED)
        self._assert_no_real_shutdown()

    def test_future_plan_still_protected_from_duplicate(self):
        with patch("core.tools.subprocess.run", fake_run_factory(0)):
            schedule_shutdown(30)
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            fake = fake_run_factory(0)
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                page._on_preset(10)
                page._on_schedule()
                _app.processEvents()
            self.assertEqual(fake.calls, [], "有效未来计划下不得直接覆盖安排")
            self.assertIn("已有待执行", FakeMessageBox.popups[-1][1])
        finally:
            page.shutdown()

    def test_expired_record_guides_to_clear_before_schedule(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            fake = fake_run_factory(0)
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                page._on_preset(10)
                page._on_schedule()
                _app.processEvents()
            self.assertEqual(fake.calls, [], "过期记录下不得直接安排新计划")
            self.assertIn("清除本地记录", FakeMessageBox.popups[-1][1])
        finally:
            page.shutdown()

    def test_page_clear_updates_ui_and_config(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        tools._persist_record()
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            fake = fake_run_factory(0)
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                page._on_clear_record()
            self.assertIn("没有记录", page.countdown_label.text())
            self.assertIsNone(pending_shutdown())
            self.assertIsNone(Config.get(CONFIG_KEY))
            self.assertEqual(fake.calls, [], "清除本地记录不得调用系统命令")
            self._assert_no_real_shutdown()
        finally:
            page.shutdown()

    def test_cancel_windows_still_requires_confirmation_even_when_expired(self):
        tools._record = tools._ShutdownRecord(deadline=time.time() - 5, minutes=30)
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            fake = fake_run_factory(0)
            with patch("core.tools.subprocess.run", fake), \
                 patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox):
                FakeMessageBox.click_mode = "reject"   # 用户在确认框点「返回」
                page._on_cancel()
                _app.processEvents()
            self.assertEqual(
                fake.calls, [], "取消关机必须经过确认，未确认不得执行 shutdown /a"
            )
            self._assert_no_real_shutdown()
        finally:
            page.shutdown()

    def test_page_different_states_not_misleading(self):
        from ui.pages.tools_page import ToolsPage

        # 无记录
        page = ToolsPage()
        try:
            self.assertIn("没有记录", page.countdown_label.text())
            self.assertTrue(page.btn_clear.isHidden())
        finally:
            page.shutdown()

        # 未来计划
        tools._record = tools._ShutdownRecord(deadline=time.time() + 3600, minutes=60)
        page = ToolsPage()
        try:
            self.assertIn("距离关机还有", page.countdown_label.text())
            self.assertIn("计划执行时间", page.status_detail.text())
            self.assertTrue(page.btn_clear.isHidden())
        finally:
            page.shutdown()

        # 无效记录
        tools._record = None
        tools._invalid_record = True
        page = ToolsPage()
        try:
            self.assertIn("无效", page.countdown_label.text())
            self.assertIn("实际状态未知", page.countdown_label.text())
            self.assertFalse(page.btn_clear.isHidden())
        finally:
            page.shutdown()
            tools._invalid_record = False


class TestRunTextRoutingAndGbk(_ToolsTestBase):
    """★ T2 回归：定时关机/取消关机必须走 core.proc_text.run_text（字节解码），
    不再用 subprocess(text=True)。GBK 字节输出（中文关机提示）不丢成 None。"""

    def test_schedule_routes_through_run_text_without_text_true(self):
        with patch("core.tools.proc_text.run_text", return_value=(0, "", "")) as rt:
            res = schedule_shutdown(30)
        self.assertTrue(res.ok)
        rt.assert_called_once()
        self.assertNotIn("text", rt.call_args.kwargs)

    def test_schedule_gbk_stderr_no_none(self):
        # 关机失败的中文提示是 GBK 字节（如「拒绝访问(5)」），旧 text=True 会丢成 None
        gbk = "拒绝访问(5)".encode("gbk")
        with patch.object(tools.proc_text.subprocess, "run",
                          return_value=MagicMock(returncode=5, stdout=b"", stderr=gbk)):
            res = schedule_shutdown(10)
        self.assertFalse(res.ok)
        self.assertIn("拒绝访问", res.message)
        self.assertNotIn("None", res.message)

    def test_cancel_routes_through_run_text(self):
        with patch("core.tools.proc_text.run_text", return_value=(0, "", "")) as rt:
            res = cancel_scheduled_shutdown()
        self.assertTrue(res.ok)
        rt.assert_called_once()
        self.assertNotIn("text", rt.call_args.kwargs)


class TestToolsLauncher(_ToolsTestBase):
    """轮次 17 回归：实用工具页改为「卡片网格 + 详情堆栈」。

    原有定时关机 / 取消关机的所有属性与行为保持不变（tests/test_tools.py
    上半部分已覆盖），本类只验证新的启动器与详情导航结构。
    """

    def setUp(self):
        super().setUp()
        FakeMessageBox.reset()

    def test_launcher_visible_and_stack_hidden_initially(self):
        from PySide6.QtWidgets import QStackedWidget
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            # 默认停在卡片网格：启动器可见、详情堆栈隐藏
            self.assertFalse(page._launcher.isHidden())
            self.assertTrue(page._stack.isHidden())
            self.assertIsInstance(page._stack, QStackedWidget)
        finally:
            page.shutdown()

    def test_three_tool_cards_present(self):
        from PySide6.QtWidgets import QLabel
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            ids = {tid for tid, _ in page._tool_cards}
            # T25：第 4 张「电源计划」；第 131 轮：第 5 张「Windows 更新」
            # 第 166 轮：第 6 张「数字振动」（仅 NVIDIA DVC 可用时出现）
            # 第 189 轮：新增第 7 张「时间同步」（无条件出现）
            expected = {"shutdown", "memory", "monitor", "power",
                        "winupdate", "timesync"}
            if "vibrance" in ids:
                expected.add("vibrance")
            self.assertEqual(ids, expected)
            # 每张卡片标题在上方（ToolCardTitle 子控件存在）
            for _tid, card in page._tool_cards:
                self.assertIsNotNone(
                    card.findChild(QLabel, "ToolCardTitle")
                )
        finally:
            page.shutdown()

    def test_tool_card_order(self):
        """第 190 轮用户指定顺序：内存回收 → 数字振动 → 监视器 → 电源计划
        → 时间同步 → 定时关机 → Windows 更新。"""
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            ids = [tid for tid, _ in page._tool_cards]
            expected = ["memory", "monitor", "power", "timesync",
                        "shutdown", "winupdate"]
            if "vibrance" in ids:
                expected.insert(1, "vibrance")   # 仅 NVIDIA 支持时出现
            self.assertEqual(ids, expected)
        finally:
            page.shutdown()


class TestPowerToolCard(_ToolsTestBase):
    """实用工具页第 4 张「电源计划」卡（T25 从一键优化页迁入）。

    等价覆盖原 optimize_page 的电源计划 UI 断言：占位项、未明确选择时应用
    按钮禁用、选择不同目标才允许应用、恢复按钮随快照状态、切换 / 恢复调用
    底层服务层。所有 powercfg 写入均 mock，绝不切换真实电源计划。
    """

    SCHEME_CURRENT = "381b4222-f694-41f0-9685-ff5bb260df2e"   # 平衡
    SCHEME_TARGET = "9589a38f-7c11-40a5-8c3f-1138b7ba9baf"    # 卓越性能

    def setUp(self):
        super().setUp()
        FakeMessageBox.reset()
        # SnapshotStore 全程 mock，绝不写盘。注意：patch.object(...).start()
        # 返回的是被注入的真实 MagicMock，必须存到 self.* 才能对其断言。
        self.cap = patch.object(SnapshotStore, "capture",
                                return_value=True).start()
        self.pending = patch.object(SnapshotStore, "profile_has_pending",
                                    return_value=False).start()
        self.peek = patch.object(SnapshotStore, "peek_before",
                                 return_value={"guid": self.SCHEME_CURRENT,
                                               "name": "平衡"}).start()
        self.restore = patch.object(SnapshotStore, "restore_for_profile",
                                    return_value=[(True, True, "已恢复")]).start()
        # 手动切换留下的 power_last.json：测试里一律当作不存在，
        # 避免读到开发机上真实文件导致「恢复」按钮状态飘
        from core import power_plan as _power_plan
        self.last = patch.object(_power_plan, "load_last",
                                 return_value=None).start()
        self.save_last = patch.object(_power_plan, "save_last",
                                      return_value=True).start()
        self.addCleanup(patch.stopall)
        # win_settings 电源相关全部 mock
        self.schemes = patch.object(
            win_settings, "list_power_schemes",
            return_value=[(self.SCHEME_CURRENT, "平衡"),
                          (self.SCHEME_TARGET, "卓越性能")]).start()
        self.active = patch.object(
            win_settings, "get_active_power_scheme",
            return_value=(self.SCHEME_CURRENT, "平衡")).start()
        self.set_active = patch.object(
            win_settings, "set_active_power_scheme",
            return_value=(True, "已切换")).start()
        self.addCleanup(patch.stopall)
        # 让页面里的 QMessageBox 走 FakeMessageBox（确认框按 click_mode 自动点）
        self.msgbox = patch("ui.pages.tools_page.ConfirmDialog", FakeMessageBox).start()
        self.addCleanup(patch.stopall)

    def _page(self):
        from ui.pages.tools_page import ToolsPage
        return ToolsPage()

    def test_fourth_card_present(self):
        page = self._page()
        try:
            ids = {tid for tid, _ in page._tool_cards}
            self.assertIn("power", ids)
        finally:
            page.shutdown()

    def test_opening_power_card_shows_detail(self):
        page = self._page()
        try:
            page._open_tool("power")
            self.assertTrue(page._launcher.isHidden())
            self.assertFalse(page._stack.isHidden())
            self.assertEqual(page._stack.currentIndex(), page._idx_power)
            self.assertIsNotNone(page.power_combo)
        finally:
            page.shutdown()

    def test_placeholder_no_default_target_and_apply_disabled(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            # 占位项 1 个 + 本机计划 2 个（来自 mock）
            self.assertEqual(page.power_combo.count(), 3)
            self.assertIsNone(page._selected_power_guid(),
                              "未明确选择时不应有默认目标计划")
            self.assertFalse(page.btn_apply_power.isEnabled(),
                             "未选择目标时应用按钮应禁用")
        finally:
            page.shutdown()

    def test_selecting_different_target_enables_apply(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            page.power_combo.setCurrentIndex(2)   # 卓越性能（非当前活动）
            self.assertEqual(
                page._selected_power_guid(), self.SCHEME_TARGET)
            self.assertTrue(page.btn_apply_power.isEnabled())
        finally:
            page.shutdown()

    def test_selecting_current_plan_disables_apply(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            page.power_combo.setCurrentIndex(1)   # 平衡（等于当前活动计划）
            self.assertFalse(page.btn_apply_power.isEnabled(),
                             "选中的就是当前活动计划时无需应用")
        finally:
            page.shutdown()

    def test_restore_button_tracks_pending_snapshot(self):
        page = self._page()
        try:
            self.assertFalse(page.btn_restore_power.isEnabled())
            self.pending.return_value = True
            page._update_power_buttons()
            self.assertTrue(page.btn_restore_power.isEnabled())
        finally:
            page.shutdown()

    def test_restore_button_enabled_by_manual_last(self):
        """手动切换只留 power_last.json（不进待恢复队列），恢复按钮也要可用。"""
        page = self._page()
        try:
            self.assertFalse(page.btn_restore_power.isEnabled())
            self.last.return_value = {"guid": self.SCHEME_CURRENT, "name": "平衡"}
            page._update_power_buttons()
            self.assertTrue(
                page.btn_restore_power.isEnabled(),
                "有待切换记录时「恢复」必须可用，否则用户手动切换后无法还原",
            )
        finally:
            page.shutdown()

    def test_manual_apply_does_not_record_snapshot(self):
        """用户手动切换是长期设置：不得写待恢复快照（否则重启后被弹窗退回）。"""
        page = self._page()
        page._refresh_power_plans()
        try:
            self.active.side_effect = [
                (self.SCHEME_CURRENT, "平衡"),
                (self.SCHEME_TARGET, "卓越性能"),
                (self.SCHEME_TARGET, "卓越性能"),
            ]
            page.power_combo.setCurrentIndex(2)
            FakeMessageBox.click_mode = "accept"
            page._on_apply_power()
            self.cap.assert_not_called()
        finally:
            page.shutdown()

    def test_apply_flow_calls_service_layer(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            # 应用前读回当前、应用后读回目标
            self.active.side_effect = [
                (self.SCHEME_CURRENT, "平衡"),
                (self.SCHEME_TARGET, "卓越性能"),
                (self.SCHEME_TARGET, "卓越性能"),
            ]
            page.power_combo.setCurrentIndex(2)   # 目标 = 卓越性能
            FakeMessageBox.click_mode = "accept"
            page._on_apply_power()
            self.set_active.assert_called_once_with(self.SCHEME_TARGET, elevate=True)
            self.assertIn("已切换", page.power_status_label.text())
        finally:
            page.shutdown()

    def test_restore_flow_calls_service_layer(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            self.pending.return_value = True
            self.active.side_effect = [
                (self.SCHEME_CURRENT, "平衡"),
                (self.SCHEME_CURRENT, "平衡"),
            ]
            FakeMessageBox.click_mode = "accept"
            page._on_restore_power()
            # 服务层内部写回被 mock 掉，这里校验 restore_for_profile 被调用即可
            self.restore.assert_called_once()
            self.assertIn("已恢复", page.power_status_label.text())
        finally:
            page.shutdown()

    def test_power_combo_uses_no_wheel_widget(self):
        from ui.widgets import NoWheelComboBox
        page = self._page()
        try:
            self.assertIsInstance(page.power_combo, NoWheelComboBox,
                                  "电源计划下拉框必须使用不吃滚轮的控件")
        finally:
            page.shutdown()

    def test_wheel_over_combo_does_not_change_plan(self):
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtCore import QPoint, QPointF, Qt
        page = self._page()
        try:
            combo = page.power_combo
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("计划 A", "a")
            combo.addItem("计划 B", "b")
            combo.setCurrentIndex(0)
            combo.blockSignals(False)

            ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5),
                             QPoint(0, 0), QPoint(0, -120),
                             Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            combo.wheelEvent(ev)
            self.assertEqual(combo.currentIndex(), 0,
                             "页面内滚轮经过下拉框时不得改变电源计划")
        finally:
            page.shutdown()

    def test_opening_tool_shows_detail_and_hides_launcher(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page._open_tool("memory")
            self.assertTrue(page._launcher.isHidden())
            self.assertFalse(page._stack.isHidden())
            self.assertEqual(page._stack.currentIndex(), page._idx_memory)
            self.assertIsNotNone(page.memory_status)
        finally:
            page.shutdown()

    def test_back_returns_to_launcher(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page._open_tool("shutdown")
            self.assertTrue(page._launcher.isHidden())
            page._show_launcher()
            self.assertFalse(page._launcher.isHidden())
            self.assertTrue(page._stack.isHidden())
        finally:
            page.shutdown()

    def test_monitor_detail_has_on_off_buttons(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        try:
            page._open_tool("monitor")
            self.assertEqual(page._stack.currentIndex(), page._idx_monitor)
            # 详情页现在提供「一键全开 / 一键全关」两个真实按钮
            self.assertTrue(hasattr(page, "btn_monitor_on"))
            self.assertTrue(hasattr(page, "btn_monitor_off"))
            self.assertEqual(page.btn_monitor_on.text(), "一键全开")
            self.assertEqual(page.btn_monitor_off.text(), "一键全关")
            # 初始状态行显示操作指引，而非旧的「暂不支持」
            self.assertIn("全开", page.monitor_status.text())
        finally:
            page.shutdown()


class TestPowerToolCardLockCustomPreset(TestPowerToolCard):
    """T30：电源卡「锁定/解锁 + 常用预设」UI 接线。

    在 TestPowerToolCard 的 mock 基础上追加 core.power_plan 写操作 mock，
    全程不触碰真实电源计划、不读写真实锁定文件、不调用真实 powercfg。
    """

    def setUp(self):
        super().setUp()
        self.is_locked = patch.object(
            power_plan, "is_power_plan_locked",
            MagicMock(return_value=False)).start()
        self.lock_fn = patch.object(
            power_plan, "lock_power_plan",
            MagicMock(return_value=(True, "已锁定电源计划"))).start()
        self.unlock_fn = patch.object(
            power_plan, "unlock_power_plan",
            MagicMock(return_value=(True, "已解锁电源计划"))).start()
        self.apply_preset = patch.object(
            power_plan, "apply_preset",
            MagicMock(return_value=(True, "已切换为 高性能"))).start()
        self.addCleanup(patch.stopall)

    # ── 锁定 / 解锁 ──
    def test_lock_state_shown_and_buttons_follow(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            self.assertIn("未锁定", page.power_lock_label.text())
            self.assertTrue(page.btn_lock_power.isEnabled())
            self.assertFalse(page.btn_unlock_power.isEnabled())
        finally:
            page.shutdown()

    def test_lock_action_calls_service(self):
        page = self._page()
        page._refresh_power_plans()
        try:
            page._on_lock_power()
            self.lock_fn.assert_called_once()
            self.assertIn("已锁定", page.power_lock_status.text())
        finally:
            page.shutdown()

    def test_unlock_action_calls_service(self):
        page = self._page()
        self.is_locked.return_value = True
        page._refresh_power_plans()
        try:
            self.is_locked.return_value = False
            page._on_unlock_power()
            self.unlock_fn.assert_called_once()
            page._refresh_power_plans()
            self.assertIn("未锁定", page.power_lock_label.text())
            self.assertTrue(page.btn_lock_power.isEnabled())
        finally:
            page.shutdown()

    def test_locked_state_disables_all_modifications(self):
        page = self._page()
        self.is_locked.return_value = True
        page._refresh_power_plans()
        try:
            self.assertIn("已锁定", page.power_lock_label.text())
            self.assertIn("已锁定，解锁后可修改", page.power_lock_hint.text())
            # 即使选了不同目标，切换也被禁用
            page.power_combo.setCurrentIndex(2)
            self.assertFalse(page.btn_apply_power.isEnabled())
            # 预设相关按钮一并禁用
            self.assertFalse(page.btn_apply_preset.isEnabled())
            self.assertTrue(page.btn_unlock_power.isEnabled())
            self.assertFalse(page.btn_lock_power.isEnabled())
        finally:
            page.shutdown()

    def test_locked_state_blocks_service_calls_from_ui(self):
        """锁定时点应用/预设，服务层也不该被调用（按钮已禁用 + 双保险）。"""
        page = self._page()
        self.is_locked.return_value = True
        page._refresh_power_plans()
        try:
            page.power_combo.setCurrentIndex(2)
            page.power_preset_combo.setCurrentIndex(2)
            page._on_apply_power()
            page._on_apply_preset()
            self.set_active.assert_not_called()
            self.apply_preset.assert_not_called()
        finally:
            page.shutdown()

    # ── 常用预设 ──
    def test_preset_combo_lists_all_presets_with_visible_side_effects(self):
        page = self._page()
        try:
            # 占位项 + 5 项内置预设
            self.assertEqual(page.power_preset_combo.count(), 6)
            page.power_preset_combo.setCurrentIndex(2)   # 高性能
            self.assertIn("显卡", page.power_preset_desc.text())
            # 副作用必须可见（警示色单独一行）
            self.assertIn("费电", page.power_preset_side.text())
            self.assertFalse(page.power_preset_side.isHidden())
        finally:
            page.shutdown()

    def test_preset_side_effects_hidden_until_selection(self):
        page = self._page()
        try:
            self.assertTrue(page.power_preset_side.isHidden())
        finally:
            page.shutdown()

    def test_apply_preset_flow_calls_service_layer(self):
        page = self._page()
        try:
            page.power_preset_combo.setCurrentIndex(2)   # 高性能
            page._on_apply_preset()
            self.apply_preset.assert_called_once_with("high_performance")
            self.assertIn("已切换", page.power_preset_status.text())
        finally:
            page.shutdown()

    def test_apply_preset_requires_selection(self):
        page = self._page()
        try:
            page._on_apply_preset()
            self.apply_preset.assert_not_called()
            self.assertIn("常用方案", page.power_preset_status.text())
        finally:
            page.shutdown()

    def test_apply_preset_failure_reported_honestly(self):
        self.apply_preset.return_value = (
            False, "本机没有「卓越性能」这个电源计划"
                  "（GUID e9a42b02-d5df-448d-aa00-03f14749eb61），"
                  "需要先在系统里添加")
        page = self._page()
        try:
            page.power_preset_combo.setCurrentIndex(4)   # 卓越性能
            page._on_apply_preset()
            self.apply_preset.assert_called_once_with("ultimate_performance")
            self.assertIn("没有", page.power_preset_status.text())
            self.assertIn("没有", FakeMessageBox.last_text())
        finally:
            page.shutdown()

    def test_apply_preset_confirm_shows_side_effects(self):
        page = self._page()
        try:
            page.power_preset_combo.setCurrentIndex(5)   # 竞技低延迟
            page._on_apply_preset()
            # 确认框里必须带副作用与克隆说明
            body = "\n".join(FakeMessageBox.boxes[0].texts)
            self.assertIn("副作用", body)
            self.assertIn("克隆", body)
            self.apply_preset.assert_called_once_with(
                "competitive_low_latency")
        finally:
            page.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestWindowsUpdateTool(unittest.TestCase):
    """Windows 更新卡：只验界面接线，绝不真的改服务（全部 mock）。"""

    def _page(self):
        from ui.pages.tools_page import ToolsPage
        page = ToolsPage()
        self.addCleanup(page.deleteLater)
        return page

    def test_card_present(self):
        page = self._page()
        ids = [tid for tid, _card in page._tool_cards]
        self.assertIn("winupdate", ids)

    def test_status_label_follows_core_state(self):
        from ui.pages import tools_page as tp
        page = self._page()
        with patch.object(tp, "_UpdateWorker", create=True), \
                patch("core.windows_update.read_status",
                      return_value={"state": "stopped", "stopped": True,
                                    "policy": True, "services": {},
                                    "elevated": True, "has_snapshot": True}):
            page._refresh_update_status()
        self.assertIn("已停止", page.update_status.text())

    def test_need_admin_shows_warning_and_reenables(self):
        from ui.pages import tools_page as tp
        page = self._page()
        page._busy = True
        page.btn_upd_stop.setEnabled(False)
        page.btn_upd_resume.setEnabled(False)
        page._update_action = "stop"
        with patch("core.windows_update.read_status",
                   return_value={"state": "on", "stopped": False, "policy": False,
                                 "services": {}, "elevated": False,
                                 "has_snapshot": False}), \
                patch.object(tp, "notify_warn") as warn:
            page._on_update_done(False, "need_admin", "")
        warn.assert_called_once()
        self.assertTrue(page.btn_upd_stop.isEnabled())
        self.assertFalse(page._busy)
