"""
ElidedLabel：宽度不足时省略，而不是把整行撑宽把按钮挤出去。

这组测试只验证可客观度量的行为（最小宽度、省略号、tooltip），
真实观感仍属人工验收（NEEDS_REVIEW）。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


LONG = "开启 Windows 的窗口化 / 无边框游戏优化（DirectX 交换链升级，改善窗口化模式的呈现）。"


class TestElidedLabel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _label(self, text=LONG):
        from ui.widgets import ElidedLabel
        lb = ElidedLabel(text)
        # Qt 对「未显示」的控件不会派发 resizeEvent，必须 show + 处理事件
        lb.show()
        self._app.processEvents()
        lb.resize(400, 20)
        self._app.processEvents()
        return lb

    def test_minimum_width_is_zero(self):
        """最小宽度必须放开到 0，否则横向布局仍会被长文本撑爆。"""
        lb = self._label()
        self.assertEqual(lb.minimumSizeHint().width(), 0)

    def test_wide_enough_keeps_full_text(self):
        from PySide6.QtGui import QFontMetrics
        from ui.widgets import ElidedLabel
        lb = ElidedLabel("短文本")
        lb.show()
        self._app.processEvents()
        need = QFontMetrics(lb.font()).horizontalAdvance("短文本") + 40
        lb.resize(need, 20)
        self._app.processEvents()
        self.assertEqual(lb.text(), "短文本")

    def test_narrow_shows_ellipsis_and_keeps_tooltip(self):
        lb = self._label()
        lb.resize(120, 20)
        self._app.processEvents()
        shown = lb.text()
        self.assertLess(len(shown), len(LONG), "窄宽度下必须被省略")
        self.assertIn("…", shown, "省略必须可见，不能直接粗暴截断")
        self.assertEqual(lb.toolTip(), LONG, "完整内容必须保留在 tooltip")
        self.assertEqual(lb.fullText(), LONG, "全文不能被省略结果覆盖")

    def test_settext_updates_full_text_and_tooltip(self):
        lb = self._label("旧文本")
        lb.setText("新文本")
        self.assertEqual(lb.fullText(), "新文本")
        self.assertEqual(lb.toolTip(), "新文本")

    def test_in_row_layout_does_not_force_overflow(self):
        """放进真实横向行里：长文本不能让那一行的最小宽度失控。"""
        from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget
        from ui.widgets import ElidedLabel

        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(4, 6, 4, 6)
        h.setSpacing(10)
        name = ElidedLabel(LONG)
        h.addWidget(name, 1)
        for _ in range(3):
            b = QPushButton("应用")
            b.setFixedSize(54, 28)
            h.addWidget(b)

        row.show()
        self._app.processEvents()
        # 顶层控件 show() 会先按 sizeHint 定宽，这里再压到窄宽度
        row.resize(520, 60)
        self._app.processEvents()
        # 三个按钮 + 间距必须留得下：行最小宽度不能超过 520
        self.assertLessEqual(row.minimumSizeHint().width(), 520,
                             "长文本不应把行最小宽度顶到超出可视区")
        self.assertLessEqual(h.minimumSize().width(), 520)
        self.assertIn("…", name.text(), "空间不足时文本应省略而不是挤掉按钮")


if __name__ == "__main__":
    unittest.main()
