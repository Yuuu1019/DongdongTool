"""启动画面测试（offscreen，不依赖真实桌面渲染）。

只验证状态与逻辑：
- 阶段文字/进度会更新，且进度只前进不回退（回退会让人以为卡住又重来）
- `finish()` 之后不再接受更新
- `fail()` 把失败原因显示出来、进度条变红、并且不会抛异常
- `create_splash(enabled=False)` 返回 None（供测试/排查关闭动画）
- 任何环境下创建失败都不能抛异常挡住启动

★ 真实淡出动画、透明度、任务栏居中这些**像素级表现**无法自动验收，
  必须在真实桌面上人工看一眼（记录为 NEEDS_REVIEW）。
"""

import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import Qt, QEventLoop  # noqa: E402

from ui.splash import SplashScreen, create_splash  # noqa: E402


def _app():
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app


class TestSplashState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _make(self):
        s = SplashScreen()
        s.setAttribute(Qt.WA_DontShowOnScreen, True)
        s.show()
        return s

    def test_stage_updates_text_and_percent(self):
        s = self._make()
        s.set_stage("读取配置与日志", 26)
        self.assertIn("配置", s.lbl_stage.text())
        self.assertEqual(s.bar.value(), 26)
        self.assertEqual(s.lbl_pct.text(), "26%")
        s.close()

    def test_progress_never_goes_backwards(self):
        s = self._make()
        s.set_stage("创建主界面", 78)
        s.set_stage("回退阶段", 40)   # 非法回退
        self.assertEqual(s.bar.value(), 78, "进度条不允许倒退")
        self.assertIn("回退阶段", s.lbl_stage.text(), "文字仍应更新")
        s.close()

    def test_percent_is_clamped(self):
        s = self._make()
        s.set_stage("越界", 250)
        self.assertEqual(s.bar.value(), 100)
        s.set_stage("负数", -5)
        self.assertEqual(s.bar.value(), 100)
        s.close()

    def test_none_percent_keeps_value(self):
        s = self._make()
        s.set_stage("起始", 30)
        s.set_stage("只改文字")
        self.assertEqual(s.bar.value(), 30)
        s.close()

    def test_finish_sets_100_and_stops_updates(self):
        s = self._make()
        s.set_stage("准备显示窗口", 96)
        s.finish()
        self.assertEqual(s.bar.value(), 100)
        # 关闭后继续调用不能崩
        s.set_stage("迟到的更新", 50)
        s.fail("迟到的错误")
        self.assertTrue(s._closed)

    def test_fail_marks_stage_and_stops(self):
        s = self._make()
        s.fail("启动失败：配置文件损坏")
        self.assertIn("配置文件损坏", s.lbl_stage.text())
        self.assertTrue(s._failing, "失败态应被锁住，避免后续阶段覆盖错误信息")
        # 失败后再来一次阶段更新，不能把错误信息冲掉
        s.set_stage("创建主界面", 78)
        self.assertIn("配置文件损坏", s.lbl_stage.text())
        # 红色进度条样式已应用
        self.assertIn("#", s.bar.styleSheet())

    def test_create_splash_disabled_returns_none(self):
        self.assertIsNone(create_splash(enabled=False))


class TestSplashPresentation(unittest.TestCase):
    """验证启动画面"真的会被呈现到屏幕上"（上一版的真实根因）。

    这些用例不再用 WA_DontShowOnScreen，而是真正 show 并泵事件，断言窗口已可见、
    已被映射（winId 非空），以及每个阶段都会主动泵事件让画面更新。
    """

    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_create_splash_is_visible_and_mapped(self):
        """create_splash() 之后窗口必须真的可见、且已被系统映射（winId 非空）。

        这正是修复点：只 show() 不泵事件，窗口不会被呈现；本断言验证修复后
        首次映射确实发生了。
        """
        s = create_splash(enabled=True)
        self.assertIsNotNone(s, "create_splash 不应在 offscreen 下返回 None")
        try:
            self.assertTrue(s.isVisible(), "启动画面 show 后必须可见")
            self.assertNotEqual(
                int(s.winId()), 0, "窗口必须已被映射（winId 非空）才会显示出来"
            )
        finally:
            s.close()
            QApplication.processEvents()

    def test_set_stage_pumps_process_events(self):
        """每个阶段都必须泵事件，否则画面不会刷新、用户看不到进度。"""
        s = SplashScreen()
        s.show()
        try:
            with mock.patch.object(
                QApplication, "processEvents", wraps=QApplication.processEvents
            ) as m:
                s.set_stage("读取配置与日志", 26)
                self.assertTrue(m.called, "set_stage 必须调用 processEvents 呈现画面")
                # 必须用 ExcludeUserInputEvents，避免初始化中途误触用户输入
                flag = m.call_args[0][0]
                self.assertEqual(
                    flag, QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
                )
        finally:
            s.close()

    def test_finish_eventually_closes_window(self):
        """完成后启动画面必须真正关闭（淡出或兜底 close），不能一直挂在屏幕上。"""
        s = create_splash(enabled=True)
        self.assertIsNotNone(s)
        s.finish()
        # 让淡出动画 / 兜底 close 有机会执行
        deadline = time.time() + 5.0   # 全量测试时事件循环更忙，短截止会偶发超时
        while time.time() < deadline:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents)
            if not s.isVisible():
                break
            time.sleep(0.02)
        self.assertFalse(s.isVisible(), "finish 后窗口应已关闭")
        self.assertTrue(s._closed)


if __name__ == "__main__":
    unittest.main()
