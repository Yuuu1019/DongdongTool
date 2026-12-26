"""
下拉框滚轮行为测试

安全前提：offscreen 平台，纯 Qt 事件模拟。
不启动真实进程、不改任何系统设置、不触碰用户文件。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QComboBox, QListWidget, QWidget,
)

from ui.widgets import InnerScrollList, NoWheelComboBox  # noqa: E402


def _wheel(delta_y=-120):
    """构造一个向上滚的滚轮事件。"""
    return QWheelEvent(
        QPointF(5, 5), QPointF(5, 5),
        QPoint(0, 0), QPoint(0, delta_y),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )


class WheelComboTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])


class TestNoWheelComboBox(WheelComboTestBase):
    def _combo(self):
        c = NoWheelComboBox()
        c.addItem("A", "a")
        c.addItem("B", "b")
        c.addItem("C", "c")
        c.setCurrentIndex(0)
        return c

    def test_is_a_combobox(self):
        self.assertIsInstance(self._combo(), QComboBox)

    def test_closed_popup_wheel_does_not_change_selection(self):
        """未展开时滚轮不得改选项——这是本任务要修的核心问题。"""
        c = self._combo()
        ev = _wheel()
        c.wheelEvent(ev)
        self.assertEqual(c.currentIndex(), 0, "未展开时滚轮不应改变选中项")

    def test_closed_popup_wheel_is_ignored_so_parent_can_scroll(self):
        """未展开时必须 ignore，事件才能冒泡到外层滚动容器。"""
        c = self._combo()
        ev = _wheel()
        c.wheelEvent(ev)
        self.assertFalse(ev.isAccepted(), "未展开时应忽略滚轮事件，交还给父级")

    def test_closed_popup_wheel_actually_reaches_parent(self):
        """把控件放进父窗口，验证父级确实收到了滚轮事件（页面才能滚动）。"""

        # 必须真正子类化才能覆盖 Qt 的虚函数派发，
        # 给实例赋值 wheelEvent 是无效的（这也是前一版测试误报的原因）。
        class _SpyWidget(QWidget):
            def __init__(self):
                super().__init__()
                self.got = []

            def wheelEvent(self, event):
                self.got.append(event)

        parent = _SpyWidget()
        c = NoWheelComboBox(parent)
        c.addItem("A", "a")
        c.addItem("B", "b")

        # 派发给子控件，子控件忽略后由本控件显式转发给父级
        QApplication.instance().sendEvent(c, _wheel())
        self.assertEqual(len(parent.got), 1, "父级应收到被转发的滚轮事件")
        self.assertEqual(c.currentIndex(), 0, "转发过程中不得改变选中项")

    def test_forwarding_stops_at_first_acceptor(self):
        """一旦有祖先接受就停止，避免同一个滚动被处理两次。"""

        class _Acceptor(QWidget):
            def __init__(self):
                super().__init__()
                self.got = []

            def wheelEvent(self, event):
                self.got.append(event)
                event.accept()

        top = _Acceptor()
        inner = QWidget(top)
        c = NoWheelComboBox(inner)
        c.addItem("A", "a")
        c.addItem("B", "b")

        ev = _wheel()
        QApplication.instance().sendEvent(c, ev)
        self.assertEqual(len(top.got), 1, "只应被处理一次")
        self.assertTrue(ev.isAccepted(), "被接受后事件应标记为已处理")

    def test_open_popup_keeps_native_behaviour(self):
        """展开时不能把事件 ignore 掉，必须交给 Qt 默认逻辑（可滚轮浏览选项）。"""
        c = self._combo()
        ev = _wheel()
        with patch.object(NoWheelComboBox, "_popup_open", return_value=True):
            c.wheelEvent(ev)
        self.assertTrue(ev.isAccepted(), "展开时不应忽略滚轮事件")

    def test_popup_open_reflects_view_visibility(self):
        c = self._combo()
        self.assertFalse(c._popup_open())
        with patch.object(type(c.view()), "isVisible", return_value=True):
            self.assertTrue(c._popup_open())

    def test_focus_and_click_selection_still_work(self):
        """键盘/点击/程序选择不受影响。"""
        c = self._combo()
        seen = []
        c.currentIndexChanged.connect(seen.append)
        c.setCurrentIndex(2)
        self.assertEqual(c.currentIndex(), 2)
        self.assertEqual(seen[-1], 2)

    def test_focus_policy_untouched(self):
        """不得破坏焦点切换：焦点策略保持 Qt 默认。"""
        c = self._combo()
        self.assertEqual(c.focusPolicy(), QComboBox().focusPolicy())


class TestNoGlobalBlocking(WheelComboTestBase):
    def test_plain_combobox_still_responds_to_wheel(self):
        """
        证明不是全局屏蔽：普通 QComboBox 的原生滚轮行为未被改动。
        （若这里也变了，说明用了全局事件过滤器，属于禁止做法。）
        """
        c = QComboBox()
        c.addItem("A", "a")
        c.addItem("B", "b")
        c.addItem("C", "c")
        c.setCurrentIndex(0)
        ev = _wheel()
        c.wheelEvent(ev)
        self.assertTrue(ev.isAccepted(),
                        "原生 QComboBox 仍应处理滚轮（说明未被全局屏蔽）")


class TestAutomationPageComboBoxes(WheelComboTestBase):
    """图六回归：自动化页的「检测间隔」等下拉框不得被滚轮误改。"""

    def _page(self):
        from ui.pages.automation_page import AutomationPage
        return AutomationPage()

    def test_interval_and_profile_combo_use_no_wheel(self):
        page = self._page()
        self.assertIsInstance(
            page.combo_interval, NoWheelComboBox,
            "检测间隔下拉框必须用不吃滚轮的控件（图六）")
        self.assertIsInstance(
            page.profile_combo, NoWheelComboBox,
            "档案下拉框同样在滚动页内，也应不吃滚轮")

    def test_wheel_over_interval_does_not_change_selection(self):
        page = self._page()
        page.combo_interval.setCurrentIndex(0)
        ev = _wheel()
        QApplication.instance().sendEvent(page.combo_interval, ev)
        self.assertEqual(
            page.combo_interval.currentIndex(), 0,
            "滚轮经过检测间隔下拉框时不得改变选项")


class TestInnerScrollList(WheelComboTestBase):
    """列表内的滚轮只滚列表：滚到顶/底也不能带动整页。

    真实窗口里 Qt 只在事件「未被接受」时才把同一次滚轮交给父级控件，
    所以这里断言 accepted —— 接受了就不会再上抛，页面不会跟着动。
    """

    def _list(self, count=80):
        lw = InnerScrollList()
        lw.resize(260, 180)
        for i in range(count):
            lw.addItem(f"row {i}")
        lw.show()
        QApplication.instance().processEvents()
        return lw

    def test_is_a_qlistwidget(self):
        self.assertIsInstance(InnerScrollList(), QListWidget)

    def test_wheel_inside_list_is_accepted(self):
        lw = self._list()
        ev = _wheel()
        QApplication.instance().sendEvent(lw, ev)
        self.assertTrue(ev.isAccepted(), "列表内的滚轮必须被列表吃下，不能交给页面")

    def test_wheel_at_bottom_is_still_accepted(self):
        """这是本次要修的场景：滚到底再往下滚，整页不能跟着往下窜。"""
        lw = self._list(300)
        bar = lw.verticalScrollBar()
        bar.setValue(bar.maximum())
        ev = _wheel()
        QApplication.instance().sendEvent(lw, ev)
        self.assertTrue(ev.isAccepted(), "列表滚到底之后不得把滚轮上抛给页面")

    def test_wheel_at_top_is_still_accepted(self):
        lw = self._list(300)
        lw.verticalScrollBar().setValue(0)
        ev = _wheel(120)
        QApplication.instance().sendEvent(lw, ev)
        self.assertTrue(ev.isAccepted(), "列表滚到顶之后同样不带动页面")

    def test_wheel_accepted_even_when_list_has_no_scrollbar(self):
        lw = self._list(1)
        ev = _wheel()
        QApplication.instance().sendEvent(lw, ev)
        self.assertTrue(ev.isAccepted(), "内容不足一屏时也不该把滚轮交给页面")

    def test_native_handling_runs_before_accept(self):
        """拦截必须发生在原生处理之后，否则列表自己就滚不动了。

        离屏环境下视口没有真正布局，scrollbar 不会动，所以这里用源码守卫：
        先 super().wheelEvent(...) 再 accept()。顺序反过来 = 列表彻底不能滚。
        """
        import inspect
        from ui import widgets as widgets_mod

        src = inspect.getsource(widgets_mod.InnerScrollList.wheelEvent)
        native = src.find("super().wheelEvent")
        accept = src.find(".accept()")
        self.assertGreater(native, -1, "必须调用原生 wheelEvent")
        self.assertGreater(accept, -1, "必须显式 accept")
        self.assertLess(native, accept, "accept 必须在原生处理之后")

    def test_uses_pixel_scrolling(self):
        lw = InnerScrollList()
        self.assertEqual(lw.verticalScrollMode(), QAbstractItemView.ScrollPerPixel)

    def test_automation_page_action_list_locks_wheel(self):
        from ui.pages.automation_page import AutomationPage
        page = AutomationPage()
        self.assertIsInstance(
            page.action_list, InnerScrollList,
            "动作列表必须用 InnerScrollList，否则滚到底会把整页拽下去")


if __name__ == "__main__":
    unittest.main()
