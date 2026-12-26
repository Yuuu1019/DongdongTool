"""
启动逻辑测试：单实例锁冲突处理 + Ctrl+C 正常退出

锁文件指向临时目录，弹窗用假对象，不会结束任何真实进程。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QLockFile  # noqa: E402

import main as main_module  # noqa: E402


class FakeMessageBox:
    """替代 QMessageBox：记录文本，按 click_mode 决定点了哪个按钮"""

    Warning = "warning"
    Information = "information"
    DestructiveRole = "destructive"
    RejectRole = "reject"
    AcceptRole = "accept"

    click_mode = "cancel"
    last_warning = ""
    last = None

    def __init__(self, parent=None):
        self.buttons = []
        self.texts = []
        FakeMessageBox.last = self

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
        want = "destructive" if FakeMessageBox.click_mode == "kill" else "reject"
        for button in self.buttons:
            if button[1] == want:
                return button
        return None

    @classmethod
    def button_labels(cls):
        return [label for label, _role in cls.last.buttons]

    @classmethod
    def all_text(cls):
        return " ".join(cls.last.texts)

    @staticmethod
    def warning(parent, title, text):
        FakeMessageBox.last_warning = f"{title}：{text}"


class StartupTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.lock_path = str(Path(self.tmpdir.name) / "single.lock")
        self._holders = []
        p = patch.object(main_module, "LOCK_PATH", self.lock_path)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        # 必须先释放锁，否则 Windows 上删不掉临时目录里的锁文件
        for holder in self._holders:
            holder.unlock()
        self._holders.clear()
        self.tmpdir.cleanup()

    def hold_lock(self):
        holder = QLockFile(self.lock_path)
        self.assertTrue(holder.tryLock(100), "测试自身应能拿到锁")
        self._holders.append(holder)
        return holder


class TestLockHolderPid(StartupTestBase):
    def test_reads_pid_from_lock_file(self):
        Path(self.lock_path).write_text("4321\npython\nHOST\nuuid\n",
                                        encoding="utf-8")
        self.assertEqual(main_module._lock_holder_pid(), 4321)

    def test_garbage_content_returns_none(self):
        Path(self.lock_path).write_text("not-a-pid\n", encoding="utf-8")
        self.assertIsNone(main_module._lock_holder_pid())

    def test_missing_file_returns_none(self):
        self.assertIsNone(main_module._lock_holder_pid())


class TestSingleInstanceLock(StartupTestBase):
    def test_lock_acquired_when_free(self):
        lock = main_module.acquire_single_instance_lock()
        self.assertIsNotNone(lock, "没有实例在运行时应能正常启动")
        lock.unlock()

    def test_conflict_reports_pid_and_cancel_ends_nothing(self):
        self.hold_lock()
        FakeMessageBox.click_mode = "cancel"

        with patch.object(main_module, "QMessageBox", FakeMessageBox), \
                patch.object(main_module, "_is_python_process",
                             return_value=True), \
                patch("psutil.Process") as proc:
            result = main_module.acquire_single_instance_lock()

        self.assertIsNone(result, "用户取消时不应继续启动")
        self.assertIn(str(os.getpid()), FakeMessageBox.all_text(),
                      "弹窗应显示占用进程的 PID")
        proc.assert_not_called()

    def test_kill_option_offered_only_for_python_process(self):
        """PID 对应的不是 Python 进程时不提供结束选项（防 PID 复用误杀）"""
        self.hold_lock()
        FakeMessageBox.click_mode = "cancel"

        with patch.object(main_module, "QMessageBox", FakeMessageBox), \
                patch.object(main_module, "_is_python_process",
                             return_value=False):
            main_module.acquire_single_instance_lock()

        self.assertNotIn("结束该进程并继续启动",
                         FakeMessageBox.button_labels(),
                         "非 Python 进程不给结束按钮")

    def test_confirmed_kill_terminates_recorded_pid_only(self):
        self.hold_lock()
        FakeMessageBox.click_mode = "kill"

        with patch.object(main_module, "QMessageBox", FakeMessageBox), \
                patch.object(main_module, "_is_python_process",
                             return_value=True), \
                patch("psutil.Process") as proc_cls:
            result = main_module.acquire_single_instance_lock()

        proc_cls.assert_called_once_with(os.getpid())
        proc_cls.return_value.terminate.assert_called_once()
        # 本测试里锁没有真的释放，不能继续启动
        self.assertIsNone(result)

    def test_kill_failure_shows_manual_instruction(self):
        self.hold_lock()
        FakeMessageBox.click_mode = "kill"
        FakeMessageBox.last_warning = ""

        with patch.object(main_module, "QMessageBox", FakeMessageBox), \
                patch.object(main_module, "_is_python_process",
                             return_value=True), \
                patch("psutil.Process",
                      side_effect=RuntimeError("拒绝访问")):
            result = main_module.acquire_single_instance_lock()

        self.assertIsNone(result)
        self.assertIn("拒绝访问", FakeMessageBox.last_warning)
        self.assertIn(str(os.getpid()), FakeMessageBox.last_warning)


class TestSigintHandler(StartupTestBase):
    def test_handler_quits_through_normal_shutdown(self):
        """Ctrl+C 必须走 quit_app（停线程 → 隐藏托盘 → 退出事件循环）"""
        window = MagicMock()

        with patch.object(main_module.signal, "signal") as sig:
            pump = main_module.install_sigint_handler(window)
        pump.stop()

        self.assertEqual(sig.call_args[0][0], main_module.signal.SIGINT)
        handler = sig.call_args[0][1]
        handler()   # 模拟收到 Ctrl+C
        window.quit_app.assert_called_once()

    def test_signal_pump_started(self):
        """需要一个空定时器把控制权还给 Python，否则信号不会被处理"""
        window = MagicMock()
        with patch.object(main_module.signal, "signal"):
            pump = main_module.install_sigint_handler(window)
        self.assertTrue(pump.isActive(), "信号泵定时器应在运行")
        pump.stop()


if __name__ == "__main__":
    unittest.main()
