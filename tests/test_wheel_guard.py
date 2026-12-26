"""滚轮事件守卫：没获得焦点的下拉框 / 数字框不该被滚轮改值。

真实事故：鼠标划过「触发时机」下拉框时滚一下，档案的触发方式就被改掉了，
用户根本没点过那个框。这类问题在 Qt 里非常常见 —— 所有 QComboBox 默认都吃滚轮。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from ui.widgets import install_wheel_guard  # noqa: E402


def _wheel(target, delta=-120):
    ev = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, delta),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )
    QApplication.sendEvent(target, ev)


class TestWheelGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.guard = install_wheel_guard(cls.app)

    def _combo_in_scroll(self):
        """一个很高的滚动区 + 中间一个下拉框（内容和真实页面一致）。"""
        area = QScrollArea()
        area.setWidgetResizable(True)
        holder = QWidget()
        lay = QVBoxLayout(holder)
        for _ in range(30):
            lay.addWidget(QLabel("fill"))
        combo = QComboBox()
        combo.addItems(["程序启动时", "程序关闭时", "手动"])
        lay.addWidget(combo)
        for _ in range(30):
            lay.addWidget(QLabel("fill"))
        area.setWidget(holder)
        area.resize(300, 200)
        area.show()
        self.app.processEvents()
        area.verticalScrollBar().setValue(50)
        return area, combo

    def test_unfocused_combo_does_not_change_value(self):
        area, combo = self._combo_in_scroll()
        self.addCleanup(area.deleteLater)
        combo.clearFocus()
        before = combo.currentIndex()
        _wheel(combo)
        self.assertEqual(combo.currentIndex(), before,
                         "没点过的下拉框被滚轮改了值")

    def test_wheel_scrolls_page_instead(self):
        area, combo = self._combo_in_scroll()
        self.addCleanup(area.deleteLater)
        combo.clearFocus()
        before = area.verticalScrollBar().value()
        _wheel(combo)
        self.assertGreater(area.verticalScrollBar().value(), before,
                           "滚轮既没改值也没滚页面，等于被吞掉了")

    def test_focused_combo_still_responds(self):
        area, combo = self._combo_in_scroll()
        self.addCleanup(area.deleteLater)
        combo.setFocus()
        self.app.processEvents()
        before = combo.currentIndex()
        _wheel(combo)
        self.assertNotEqual(combo.currentIndex(), before,
                            "用户主动聚焦后滚轮应当能调值")

    def test_spinbox_is_guarded_too(self):
        area = QScrollArea()
        area.setWidgetResizable(True)
        holder = QWidget()
        lay = QVBoxLayout(holder)
        for _ in range(40):
            lay.addWidget(QLabel("fill"))
        spin = QSpinBox()
        spin.setRange(1, 999)
        spin.setValue(50)
        lay.addWidget(spin)
        area.setWidget(holder)
        area.resize(300, 200)
        area.show()
        self.addCleanup(area.deleteLater)
        self.app.processEvents()
        spin.clearFocus()
        _wheel(spin)
        self.assertEqual(spin.value(), 50, "没点过的数字框被滚轮改了值")


if __name__ == "__main__":
    unittest.main()


class TestInstantTooltip(unittest.TestCase):
    """tooltip 要秒出，不能等 700ms。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_wakeup_delay_is_zero(self):
        from PySide6.QtWidgets import QStyle
        from ui.widgets import install_fast_tooltips
        install_fast_tooltips(self.app)
        self.assertEqual(
            self.app.style().styleHint(QStyle.SH_ToolTip_WakeUpDelay), 0,
            "tooltip 仍有唤醒延迟，鼠标放上去不会立刻出现")
        self.assertEqual(
            self.app.style().styleHint(QStyle.SH_ToolTip_FallAsleepDelay), 0)

    def test_install_is_idempotent(self):
        """重复安装不应把行为搞坏（只验结果，不比对象：全套件里别的用例
        可能换过样式，PySide 的包装对象也不保证是同一个）。"""
        from PySide6.QtWidgets import QStyle
        from ui.widgets import install_fast_tooltips
        install_fast_tooltips(self.app)
        first = self.app.style().styleHint(QStyle.SH_ToolTip_WakeUpDelay)
        install_fast_tooltips(self.app)
        second = self.app.style().styleHint(QStyle.SH_ToolTip_WakeUpDelay)
        self.assertEqual((first, second), (0, 0),
                         "重复安装后延迟又回来了，说明代理被套坏")


class TestInstantTip(unittest.TestCase):
    """ⓘ 的提示必须进得快、走得更快（鼠标一离开就消失）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_tip_shows_on_enter_and_hides_on_leave(self):
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QEnterEvent
        from ui.widgets import InfoDot, _InstantTip
        dot = InfoDot("测试说明")
        dot.show()
        self.addCleanup(dot.deleteLater)
        self.app.processEvents()
        self.assertEqual(dot.toolTip(), "",
                         "ⓘ 不能再挂原生 tooltip，否则会和自绘提示同时弹出两个框")

        dot.enterEvent(QEnterEvent(QPointF(2, 2), QPointF(2, 2), QPointF(2, 2)))
        self.assertTrue(_InstantTip._instance.isVisible(), "进入图标后没显示提示")
        self.assertEqual(_InstantTip._instance.text(), "测试说明")

        dot.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertFalse(_InstantTip._instance.isVisible(),
                         "鼠标离开后提示还挂着，就是用户说的「黏手」")
