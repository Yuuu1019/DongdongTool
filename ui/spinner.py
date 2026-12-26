# -*- coding: utf-8 -*-
"""加载指示器（第 202 轮）：旋转弧圈 + 可选文字 + 页面级遮罩。

- Spinner：QWidget 自绘旋转弧圈（QPainter 抗锯齿、QTimer ~16ms 一帧、颜色取
  theme.ACCENT，圆角/圆头笔帽）。可独立内嵌（如扫描对话框列表区），也可放进遮罩。
- BusyOverlay：半透明主题底遮罩 + 居中 Spinner + 一行文字，盖在某个容器上，
  用来挡住切换主题/玻璃档期间的点击（防连点）并给出「正在切换主题…」反馈。
  遮罩吃掉鼠标事件（非透明），但自身不是窗口、不抢焦点。

所有颜色都在 paintEvent 里现读 ui.theme，换主题后 update() 即跟着变。
"""
from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QSizePolicy

from ui import theme as theme_mod

#: 每帧间隔（ms）：约 60fps，旋转视觉连续
_FRAME_MS = 16


class Spinner(QWidget):
    """旋转弧圈。size 为外接方框边长；可带中心文字（仅独立使用时）。"""

    def __init__(self, parent=None, size=28, line_width=3.0,
                 text="", text_color=None):
        super().__init__(parent)
        self._size = max(12, int(size))
        self._line_width = max(1.5, float(line_width))
        self._text = text
        self._text_color = text_color
        self._angle = 0.0
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._timer = QTimer(self)
        self._timer.setInterval(_FRAME_MS)
        self._timer.timeout.connect(self._tick)

    # ── 生命周期 ──
    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()

    def is_spinning(self):
        return self._timer.isActive()

    def setText(self, text):
        self._text = text or ""
        self.update()

    def _tick(self):
        # 每帧转 12°：一圈约 1.2 秒，不至于晃眼也不至于像卡住
        self._angle = (self._angle + 12.0) % 360.0
        self.update()

    # ── 绘制 ──
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect())
        lw = self._line_width
        d = min(rect.width(), rect.height()) - lw
        ring = QRectF(rect.center().x() - d / 2.0,
                      rect.center().y() - d / 2.0, d, d)
        # 底环：极淡强调色（同色低 alpha），让弧圈有「轨道」不显孤立
        track = QColor(theme_mod.ACCENT)
        track.setAlpha(46)
        pen = QPen(track, lw)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawEllipse(ring)
        # 前景弧：90° 弧段，绕中心旋转
        arc_pen = QPen(QColor(theme_mod.ACCENT), lw)
        arc_pen.setCapStyle(Qt.RoundCap)
        p.setPen(arc_pen)
        # Qt 角度单位 1/16 度；从 3 点钟方向逆时针为正，这里顺时针转
        start_deg = 90.0 - self._angle
        p.drawArc(ring, int(start_deg * 16), int(-100 * 16))
        if self._text:
            color = self._text_color or QColor(theme_mod.TEXT_MUTED)
            if isinstance(color, str):
                color = QColor(color)
            f = QFont(self.font())
            f.setPixelSize(max(11, int(self._size * 0.24)))
            p.setFont(f)
            p.setPen(color)
            p.drawText(rect, Qt.AlignCenter, self._text)
        p.end()


class BusyOverlay(QWidget):
    """覆盖在宿主容器上的加载遮罩：半透明主题底 + 居中 Spinner + 文字。

    用法：
        ov = BusyOverlay(host, _("theme.switching"))
        ov.start()          # 自动贴满 host、raise、挡住点击
        ov.stop()           # 隐藏并停止定时器（隐藏后不挡点击）
    """

    def __init__(self, host, text=""):
        super().__init__(host)
        self._host = host
        self._text = text or ""
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setFocusPolicy(Qt.NoFocus)
        self._spinner = Spinner(self, size=34, line_width=3.2)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addStretch(1)
        lay.addWidget(self._spinner, 0, Qt.AlignHCenter)
        self._label = QLabel(self._text, self)
        self._label.setAlignment(Qt.AlignCenter)
        self._label.setWordWrap(False)
        lay.addWidget(self._label, 0, Qt.AlignHCenter)
        lay.addStretch(1)
        self._apply_text_style()
        self.hide()

    def _apply_text_style(self):
        self._label.setStyleSheet(
            "color: %s; font-size: 14px; font-weight: bold; background: transparent;"
            % theme_mod.TEXT)

    def setText(self, text):
        self._text = text or ""
        self._label.setText(self._text)
        self._apply_text_style()

    def refresh_theme(self):
        """主题切换完成后刷新文字色（遮罩本身颜色在 paintEvent 现读）。"""
        self._apply_text_style()
        self.update()

    def _fit(self):
        try:
            self.setGeometry(self._host.rect())
        except RuntimeError:
            pass

    def start(self):
        if self._host is None:
            return
        self._apply_text_style()
        self._fit()
        self.raise_()
        self.show()
        self._spinner.start()

    def stop(self):
        self._spinner.stop()
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 半透明主题底：遮住底下的卡片/控件，仍能透出一点当前主题色
        bg = QColor(theme_mod.BG_APP)
        bg.setAlpha(214)
        p.fillRect(self.rect(), bg)
        p.end()
