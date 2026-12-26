# -*- coding: utf-8 -*-
"""托盘态内存回收接线测试：closeEvent → hide → _trim_after_hide 真调 mem_trim。

★ 为什么要在进程内测：外部发 WM_CLOSE 在沙箱/无交互会话下经常打不到窗口
  （IsWindowVisible 反复翻转、日志里连 closeEvent 都不触发）。直接调
  closeEvent 才是这条链路唯一的确定性验证方式。

覆盖：
1. 托盘就绪时 closeEvent 不退出、窗口隐藏
2. 隐藏后 _trim_after_hide 真调 mem_trim.maybe_trim 并写 INFO 日志
3. 窗口可见时不清理（避免开着界面也清，造成恢复时重新读盘抖动）
4. 回收失败不抛异常、不影响托盘
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtGui import QCloseEvent      # noqa: E402

import ui.main_window as mw_mod            # noqa: E402
from core.config import Config             # noqa: E402
from core.logger import Logger             # noqa: E402
from core import mem_trim                  # noqa: E402
from tests.test_main_window_drop import _FakeTray, reset_for_test  # noqa: E402


class TestTrayTrim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")
        reset_for_test()
        _FakeTray.instances.clear()

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    def _window(self):
        with patch.object(mw_mod, "QSystemTrayIcon", _FakeTray):
            win = mw_mod.MainWindow()
        return win

    def test_close_hides_when_tray_ready(self):
        win = self._window()
        win._tray_ready = True
        ev = QCloseEvent()
        win.closeEvent(ev)
        self.assertFalse(ev.isAccepted(), "托盘可用时关闭应被拦下")
        self.assertFalse(win.isVisible(), "窗口应隐藏而不是退出")

    def test_trim_called_after_hide(self):
        """隐藏后必须真的调用回收（打包版用户都开着自动监控，
        之前按监控状态跳过导致优化永不生效，这里锁死不再回归）。"""
        win = self._window()
        calls = []

        def fake_maybe_trim(*a, **kw):
            calls.append((a, kw))
            return (True, 180.0, 0.9)

        with patch.object(mem_trim, "maybe_trim", side_effect=fake_maybe_trim):
            win.hide()
            win._trim_after_hide()

        self.assertEqual(len(calls), 1, "退托盘后应调用一次回收")
        self.assertEqual(calls[0][0], (), "不应再传 active 参数")
        self.assertEqual(calls[0][1], {}, "不应再传 active 关键字")

    def test_trim_skipped_when_visible(self):
        """窗口还开着就别清：清了用户切页会重新读盘。"""
        win = self._window()
        calls = []
        with patch.object(mem_trim, "maybe_trim",
                          side_effect=lambda *a, **k: calls.append(1) or (True, 1, 1)):
            win.show()
            win._trim_after_hide()
        self.assertEqual(calls, [], "窗口可见时不应清理")

    def test_trim_failure_does_not_raise(self):
        win = self._window()
        with patch.object(mem_trim, "maybe_trim",
                          side_effect=OSError("boom")):
            win.hide()
            try:
                win._trim_after_hide()
            except Exception as e:            # noqa: BLE001
                self.fail(f"回收失败不该抛异常：{e}")


if __name__ == "__main__":
    unittest.main()
