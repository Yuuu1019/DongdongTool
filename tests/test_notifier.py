"""通知去重逻辑测试（offscreen，不依赖真实桌面渲染）。

只验证 core/notifier._Notifier 的纯逻辑：
- 首次通知一定弹窗
- 3 秒去重窗口内、相同 (标题, 消息) 重复被拦截
- 窗口过后再次相同内容重新弹出、并刷新时间戳
- 不同标题 / 不同消息不算重复
- 历史记录超过 30 条且含过期项时，过期项被清理（不无限增长）
- Toast 构造抛异常时 notify 不向上传播（有 print 兜底）
- set_tray 旧接口兼容为 no-op

★ 真实浮窗像素级表现（位置/动画/样式）无法自动验收，
  必须在真实桌面人工确认（记录为 NEEDS_REVIEW）。
"""

import sys
import unittest
from unittest import mock

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import notifier  # noqa: E402
from core.notifier import _Notifier  # noqa: E402


def _app():
    app = QApplication.instance()
    return app or QApplication(sys.argv)


class TestNotifierDedup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        # 每用例独立实例，避免全局单例状态串扰
        self.n = _Notifier()
        self.toast_patcher = mock.patch.object(
            notifier, "Toast", new=mock.MagicMock()
        )
        self.MockToast = self.toast_patcher.start()
        self.addCleanup(self.toast_patcher.stop)

    def _patch_time(self, t):
        return mock.patch.object(notifier.time, "time", return_value=t)

    def test_default_dedup_window_is_three_seconds(self):
        self.assertEqual(self.n._dedup_sec, 3.0)

    def test_set_tray_is_noop_and_returns_none(self):
        self.assertIsNone(self.n.set_tray(object()))

    def test_first_notification_always_shows(self):
        with self._patch_time(1000.0):
            self.n.notify("正在应用设置", title="咚咚游戏助手")
        self.MockToast.assert_called_once()
        _, kwargs = self.MockToast.call_args
        self.assertGreaterEqual(kwargs.get("duration") or 0, 6000,
                                "默认时长按内容自适应，不再固定 5 秒")
        self.assertEqual(kwargs.get("icon"), "✓")

    def test_background_notification_defaults_to_screen_bottom_right(self):
        """第 56 轮：监控触发 / 动作执行的提示必须和关闭窗口提示一样在右下角。

        不传 corner 时 Notifier 必须自己带 corner=True；以前默认 False，
        Toast 会锚到主窗口当前板块中心，看着像弹在「程序中心」。
        """
        with self._patch_time(1000.0):
            self.n.notify("检测到三角洲行动已启动")
        _, kwargs = self.MockToast.call_args
        self.assertIs(kwargs.get("corner"), True)

    def test_corner_can_still_be_overridden_explicitly(self):
        """保留显式覆盖能力，别把参数写死成常量。"""
        with self._patch_time(1000.0):
            self.n.notify("调试用居中提示", corner=False)
        _, kwargs = self.MockToast.call_args
        self.assertIs(kwargs.get("corner"), False)

    def test_duplicate_within_window_is_suppressed(self):
        with self._patch_time(1000.0):
            self.n.notify("A")
        with self._patch_time(1002.0):  # 1000 + 2 < 3 → 窗口内
            self.n.notify("A")
        self.MockToast.assert_called_once()  # 第二次被去重

    def test_duplicate_after_window_shows_again(self):
        with self._patch_time(1000.0):
            self.n.notify("B")
        with self._patch_time(1004.0):  # 1000 + 4 >= 3 → 窗口外
            self.n.notify("B")
        self.assertEqual(self.MockToast.call_count, 2)
        self.assertAlmostEqual(self.n._recent["咚咚游戏助手|B"], 1004.0)

    def test_different_message_not_deduped(self):
        with self._patch_time(1000.0):
            self.n.notify("M1")
            self.n.notify("M2")
        self.assertEqual(self.MockToast.call_count, 2)

    def test_different_title_not_deduped(self):
        with self._patch_time(1000.0):
            self.n.notify("same", title="T1")
            self.n.notify("same", title="T2")
        self.assertEqual(self.MockToast.call_count, 2)

    def test_old_entries_evicted_when_over_cap(self):
        # 注入 31 条已全部过期（>60s）的旧记录
        now = 2000.0
        self.n._recent = {f"k{i}": now - 100 for i in range(31)}
        with self._patch_time(now):
            self.n.notify("fresh")
        # 超过 30 条触发清理：所有 >60s 的旧项被清掉，仅留 fresh
        self.assertEqual(len(self.n._recent), 1)
        self.assertIn("咚咚游戏助手|fresh", self.n._recent)
        self.MockToast.assert_called_once()

    def test_toast_construction_failure_does_not_propagate(self):
        self.MockToast.side_effect = RuntimeError("boom")
        with self._patch_time(1000.0):
            # 不应抛异常（内部 try/except + print 兜底）
            self.n.notify("C")
        self.MockToast.assert_called_once()


if __name__ == "__main__":
    unittest.main()
