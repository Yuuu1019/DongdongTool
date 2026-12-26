"""右下角 toast 堆叠间距测试（offscreen，几何可精确断言）。

第 58 轮：用户实测多条通知浮在右下角时卡片之间空隙过大。原因是
_place_corner 按「整个窗口高度」错开，窗口四周 18px 是给投影留的透明区，
两张可见卡片因此被撑开 2*18+12=48px；且某条淡出后剩下的不补位。

验收：
- 相邻可见卡片空隙恒等于 CORNER_GAP
- 中间一条消失后，上面的自动补位，最下面那条不动
- 超过 CORNER_MAX 条时关掉最老的
- 居中模式（corner=False）不参与右下角重排
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ui.toast import (  # noqa: E402
    Toast, CORNER_GAP, CORNER_MAX, CORNER_SHADOW_PAD,
)


def _app():
    return QApplication.instance() or QApplication(sys.argv)


class TestCornerStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        # 隔离：别的用例可能留下 toast，别让它们混进布局计算
        self._saved = list(Toast._active)
        Toast._active.clear()
        self._made = []

        def cleanup():
            for t in self._made:
                try:
                    t._dead = True
                    t.hide()
                    t.deleteLater()
                except RuntimeError:
                    pass
            Toast._active[:] = self._saved

        self.addCleanup(cleanup)

    def _make(self, n, corner=True):
        out = []
        for i in range(n):
            t = Toast("标题 %d" % i, "正文内容 %d" % i,
                      duration=60000, corner=corner)
            out.append(t)
            self._made.append(t)
        QApplication.processEvents()
        self._wait_settled(out)
        return out

    @staticmethod
    def _wait_settled(toasts, timeout_ms=4000):
        """等到每张卡片的 y 连续两次不再变化。

        原来固定 qWait(400)：机器一忙动画还没跑完就断言，几何是中间值，
        会偶发「底部卡片离屏幕底 410px」这种假失败。
        """
        deadline = timeout_ms
        last = {id(t): None for t in toasts}
        while deadline > 0:
            QTest.qWait(60)
            deadline -= 60
            stable = True
            for t in toasts:
                try:
                    y = t.y()
                except RuntimeError:
                    continue          # 卡片已被销毁（关闭动画结束），跳过
                if last[id(t)] != y:
                    last[id(t)] = y
                    stable = False
            if stable:
                return

    @staticmethod
    def _card_span(t):
        """可见卡片的 (顶, 底)，不含窗口四周的透明投影区。"""
        top = t.y() + CORNER_SHADOW_PAD
        return top, top + t._visible_h()

    def test_visible_gap_is_constant(self):
        ts = self._make(3)
        spans = [self._card_span(t) for t in ts]
        for i in range(1, len(spans)):
            self.assertEqual(spans[i][0] - spans[i - 1][1], CORNER_GAP)

    def test_bottom_card_hugs_screen_bottom(self):
        ts = self._make(2)
        sg = self.app.primaryScreen().availableGeometry()
        bottom = self._card_span(ts[-1])[1]
        # 20px 外边距 + 18px 投影留白 = 38px，位置不随条数变化
        self.assertEqual(sg.y() + sg.height() - bottom, 20 + CORNER_SHADOW_PAD)

    def test_removed_toast_reflows_without_leaving_a_hole(self):
        ts = self._make(3)
        bottom_before = self._card_span(ts[-1])
        ts[1]._close_immediate()
        QApplication.processEvents()
        QTest.qWait(400)

        live = [ts[0], ts[2]]
        spans = [self._card_span(t) for t in live]
        self.assertEqual(spans[1][0] - spans[0][1], CORNER_GAP)
        # 最下面那条不该被拖动
        self.assertEqual(self._card_span(ts[-1]), bottom_before)

    def test_stack_is_capped(self):
        self._make(CORNER_MAX + 2)
        self.assertLessEqual(len(Toast._corner_toasts()), CORNER_MAX)

    def test_center_toast_does_not_join_corner_stack(self):
        corner = self._make(1)[0]
        centered = self._make(1, corner=False)[0]
        live = Toast._corner_toasts()
        self.assertIn(corner, live)
        self.assertNotIn(centered, live)


if __name__ == "__main__":
    unittest.main()


class TestToastCloseButton(unittest.TestCase):
    """第 145 轮：右下角浮窗会盖住那块屏幕，必须能手动关掉。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_close_button_dismisses(self):
        from ui.toast import Toast
        t = Toast("已开始监控", "后台正在检测已配置的程序。",
                  duration=60000, corner=False)
        def _cleanup(toast=t):
            try:
                if toast.isVisible():
                    toast.hide()
            except RuntimeError:
                pass                 # 已被自动销毁
        self.addCleanup(_cleanup)
        self.app.processEvents()
        self.assertTrue(t.btn_close.isVisible(), "没有关闭按钮")

        t.btn_close.click()
        QTest.qWait(500)
        try:
            self.assertFalse(t.isVisible(), "点了叉提示还在")
        except RuntimeError:
            pass                     # 已经销毁，等价于关闭成功
