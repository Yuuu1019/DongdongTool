"""
自定义标题栏（VSCode 风格 · 精确绘制图标）
"""

from PySide6.QtWidgets import QWidget, QHBoxLayout, QPushButton, QApplication
from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QPainter, QPen, QColor


class TitleBarButton(QPushButton):
    """自绘标题栏按钮：图标用 QPainter 精确绘制，与 VSCode 一致"""

    def __init__(self, kind, parent=None):
        """
        kind: 'min' / 'max' / 'restore' / 'close'
        """
        super().__init__(parent)
        self.kind = kind
        self._hover = False

        self.setFixedSize(38, 28)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

        if kind == "close":
            self.setObjectName("TitleBarCloseBtn")
        else:
            self.setObjectName("TitleBarBtn")

    def set_kind(self, kind):
        self.kind = kind
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        # 先让 QSS 画背景（hover / pressed 效果）
        super().paintEvent(event)

        # 再手绘图标
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 颜色随主题：常态次级文字色，hover 主文字色；关闭按钮 hover 用 DANGER_ON
        # （QSS 里 hover 背景是 DANGER，浅/深主题各自保证可读）
        from ui import theme
        if self._hover:
            color = QColor(theme.DANGER_ON) if self.kind == "close" else QColor(theme.TEXT)
        else:
            color = QColor(theme.TEXT_MUTED)

        pen = QPen(color)
        pen.setWidthF(1.0)
        pen.setCapStyle(Qt.FlatCap)
        pen.setJoinStyle(Qt.MiterJoin)
        painter.setPen(pen)

        cx = self.width() // 2
        cy = self.height() // 2
        s = 10  # 图标整体大小

        if self.kind == "min":
            # 最小化：横线，宽 10px
            half = s // 2
            painter.drawLine(cx - half, cy, cx + half, cy)

        elif self.kind == "max":
            # 最大化：空心方框 10×10
            half = s // 2
            painter.drawRect(cx - half, cy - half, s, s)

        elif self.kind == "restore":
            # 还原：两个叠起来的框
            half = s // 2
            # 后面那个框（只画左上两边）
            painter.drawLine(cx - half, cy - half, cx + half - 2, cy - half)
            painter.drawLine(cx - half, cy - half, cx - half, cy + half - 2)
            # 前面那个框（完整）
            painter.drawRect(cx - half + 2, cy - half + 2, s - 2, s - 2)

        elif self.kind == "close":
            # 关闭：X
            half = s // 2
            painter.drawLine(cx - half, cy - half, cx + half, cy + half)
            painter.drawLine(cx + half, cy - half, cx - half, cy + half)

        painter.end()


class TitleBar(QWidget):
    def __init__(self, parent_window):
        super().__init__(parent_window)
        self.parent_window = parent_window
        self._drag_pos = None

        self.setFixedHeight(36)
        self.setObjectName("TitleBar")

        self._build_ui()

    def _build_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(0)

        # ★ 品牌（图标 + 名称）已经挪进侧栏顶部，这里只留拖拽区和窗口按钮。
        #   整条留白都是拖拽热区，双击最大化——比原来 14px 起的窄条好按。
        layout.addStretch()

        # 流光胶囊：把窗口按钮收进一枚独立玻璃胶囊，与正文的圆角卡片呼应。
        self.controls = QWidget(self)
        self.controls.setObjectName("TitleBarControls")
        self.controls.setFixedSize(120, 32)
        controls_layout = QHBoxLayout(self.controls)
        controls_layout.setContentsMargins(3, 2, 3, 2)
        controls_layout.setSpacing(0)

        # 三个按钮（自绘图标）
        self.btn_min = TitleBarButton("min")
        self.btn_min.setToolTip("最小化")
        self.btn_min.clicked.connect(self.parent_window.showMinimized)
        controls_layout.addWidget(self.btn_min)

        self.btn_max = TitleBarButton("max")
        self.btn_max.setToolTip("最大化")
        self.btn_max.clicked.connect(self._toggle_max)
        controls_layout.addWidget(self.btn_max)

        self.btn_close = TitleBarButton("close")
        self.btn_close.setToolTip("关闭")
        self.btn_close.clicked.connect(self.parent_window.close)
        controls_layout.addWidget(self.btn_close)
        layout.addWidget(self.controls, 0, Qt.AlignVCenter)

    def _toggle_max(self):
        if self.parent_window.isMaximized():
            self.parent_window.showNormal()
            self.btn_max.set_kind("max")
        else:
            self.parent_window.showMaximized()
            self.btn_max.set_kind("restore")

    # ── 拖拽移动窗口 ──
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint()
                - self.parent_window.frameGeometry().topLeft()
            )
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_pos and event.buttons() & Qt.LeftButton:
            target = event.globalPosition().toPoint() - self._drag_pos
            self.parent_window.move(self._clamp_to_screen(target))
            event.accept()

    def _clamp_to_screen(self, pos):
        """拖动时把窗口按住，别让标题栏跑到屏幕外面。

        旧实现直接 move()，用户把窗口往上拖过头，标题栏出屏之后就再也抓不到，
        只能点下面的按钮关闭重开 —— 这是实打实的使用事故。
        """
        win = self.parent_window
        try:
            screen = win.screen() or QApplication.primaryScreen()
            geo = screen.availableGeometry()
        except Exception:                              # noqa: BLE001
            return pos

        min_visible = 160                              # 横向至少留这么宽可抓
        title_h = 36                                   # 纵向至少留一条标题栏
        x = min(max(pos.x(), geo.left() - win.width() + min_visible),
                geo.right() - min_visible)
        y = min(max(pos.y(), geo.top()), geo.bottom() - title_h)
        return QPoint(int(x), int(y))

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._toggle_max()
