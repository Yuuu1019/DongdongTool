"""左侧导航栏（品牌区 / 分组导航 / 主题色板）。

为什么单独拆一个文件：
原来侧栏是 `main_window.py` 里 20 行 `QPushButton` 平铺，图标、分组、
底部状态全都没有落点。现在侧栏的几个部件各自可独立测试，塞回主窗口会让
那个文件既管窗口生命周期又管绘制细节。这里只负责"长什么样 + 点了发信号"，
切页逻辑留在 MainWindow。

底部原来有一张"当前档案"卡片（头像 + 档案名 + 状态）。它和上面的档案下拉框
是同一件事的两种入口，且占掉了侧栏的收尾留白，已移除——档案切换统一在
自动化页的档案区做。

图标全部用 QPainter 画（1.5px 描边、圆头圆角），不引入图标字体或 SVG：
- 图标字体在 Windows 上会因为字体缺失/字体回退变成方框；
- 位图在 125%/150% 缩放下糊；
- 手绘笔画在任意 DPI 下都锐利，且换色只是改 QColor。
"""

from PySide6.QtCore import Qt, Signal, QRectF
from PySide6.QtGui import (
    QColor, QPainter, QPainterPath, QPen, QLinearGradient, QFont,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from core.i18n import _
from ui import theme

# ── 导航结构：分组标题键 + [(页面 key, 图标类型)] ──
# 顺序即页面栈顺序，MainWindow 直接照这个建 QStackedWidget。
NAV_LAYOUT = [
    ("", [
        ("home", "home"),
    ]),
    ("nav.section.main", [
        ("automation", "activity"),
        ("iccfilter", "contrast"),
        ("optimize", "bolt"),
        ("tools", "grid"),
    ]),
    ("nav.section.system", [
        ("settings", "sliders"),
        ("log", "doc"),
        ("about", "info"),
    ]),
]

SIDEBAR_W = 232        # 第 202 轮：悬浮岛式侧栏（内宽 232，圆角 22，离窗口边 12）
SIDEBAR_RADIUS = 22    # 悬浮岛圆角（对齐 PureTune UnifiedSidebar CornerRadius=22）
NAV_ITEM_H = 40
# 行间距。原来只有 2px，四行主功能挨在一起像一堵墙；6px 与下方「系统」组
# 的节奏一致，同时四行总高仍然放得下 600px 最小窗口。
NAV_ITEM_GAP = 6
ICON_SIZE = 18.0


# ══════════════════════════════════════════════════════════
# 矢量图标
# ══════════════════════════════════════════════════════════
def _stroke(color, width=1.5):
    pen = QPen(QColor(color))
    pen.setWidthF(width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def _polyline(points):
    path = QPainterPath()
    path.moveTo(*points[0])
    for pt in points[1:]:
        path.lineTo(*pt)
    return path


def paint_nav_icon(painter, kind, rect, color):
    """在 rect 内画 18×18 坐标系下的线性图标。

    统一 translate+scale 到 18 单位，所有坐标按 18 写，改尺寸不用重算路径。
    """
    painter.save()
    painter.translate(rect.x(), rect.y())
    painter.scale(rect.width() / ICON_SIZE, rect.height() / ICON_SIZE)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(_stroke(color))

    if kind == "home":
        # 指南针：首页，沿用 PureTune 侧栏主页的视觉符号
        painter.drawEllipse(QRectF(2.2, 2.2, 13.6, 13.6))
        path = QPainterPath()
        path.moveTo(12.4, 5.6)
        path.lineTo(9.5, 9.5)
        path.lineTo(5.6, 12.4)
        path.lineTo(8.5, 8.5)
        path.closeSubpath()
        painter.drawPath(path)

    elif kind == "activity":
        # 心跳线：监控/自动触发的语义
        painter.drawPath(_polyline([
            (1.8, 9.4), (5.2, 9.4), (7.2, 4.0),
            (10.0, 14.0), (12.0, 9.4), (16.2, 9.4),
        ]))

    elif kind == "contrast":
        # 对比圆（摄影软件里的标准"对比度"符号）：右半实心 + 外圈 + 中间竖径。
        # 只有半圆会被看成"月牙"，补一条竖径才读得出是对比。
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawPie(QRectF(2.8, 2.8, 12.4, 12.4), 90 * 16, -180 * 16)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(_stroke(color))
        painter.drawEllipse(QRectF(2.8, 2.8, 12.4, 12.4))
        painter.drawPath(_polyline([(9.0, 2.8), (9.0, 15.2)]))

    elif kind == "bolt":
        # 闪电：一键优化
        painter.drawPath(_polyline([
            (10.6, 1.6), (4.6, 9.8), (8.6, 9.8),
            (7.4, 16.4), (13.4, 8.2), (9.4, 8.2), (10.6, 1.6),
        ]))

    elif kind == "grid":
        # 四宫格：实用工具
        for x, y in ((1.6, 1.6), (10.2, 1.6), (1.6, 10.2), (10.2, 10.2)):
            painter.drawRoundedRect(QRectF(x, y, 6.2, 6.2), 1.2, 1.2)

    elif kind == "sliders":
        # 三条推子：设置。18px 下齿轮的齿会被描边糊成一个"太阳"，
        # 推子只有直线 + 圆点，任何尺寸都不变形，语义照样是"设置"。
        for y, knob_x in ((4.2, 12.2), (9.0, 6.4), (13.8, 11.0)):
            painter.drawPath(_polyline([(2.2, y), (15.8, y)]))
            painter.save()
            painter.setBrush(QColor(theme.BG_SIDEBAR))
            painter.drawEllipse(QRectF(knob_x - 1.9, y - 1.9, 3.8, 3.8))
            painter.restore()

    elif kind == "doc":
        # 折角文档：日志
        path = QPainterPath()
        path.moveTo(4.4, 2.2)
        path.lineTo(10.6, 2.2)
        path.lineTo(13.6, 5.4)
        path.lineTo(13.6, 15.8)
        path.lineTo(4.4, 15.8)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawPath(_polyline([(10.6, 2.2), (10.6, 5.4), (13.6, 5.4)]))
        painter.drawPath(_polyline([(7.0, 9.2), (11.2, 9.2)]))
        painter.drawPath(_polyline([(7.0, 12.2), (11.2, 12.2)]))

    elif kind == "info":
        # 信息圈：关于
        painter.drawEllipse(QRectF(2.6, 2.6, 12.8, 12.8))
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(8.2, 5.2, 1.7, 1.7))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(_stroke(color))
        painter.drawPath(_polyline([(9.0, 8.6), (9.0, 13.0)]))

    painter.restore()


# ══════════════════════════════════════════════════════════
# 导航项
# ══════════════════════════════════════════════════════════
class NavButton(QPushButton):
    """图标 + 文字的导航项。

    图标不能做成 QIcon 塞进 QPushButton：那样图标颜色写死在 pixmap 里，
    选中/悬停换色要重新生成三套图。改成 paintEvent 里画，颜色随时跟着
    状态走，也省掉 DPR 缩放。
    """

    def __init__(self, kind, text, parent=None):
        super().__init__(text, parent)
        self._kind = kind
        self._hover = False
        self.setObjectName("NavItem")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(NAV_ITEM_H)
        self.setFocusPolicy(Qt.NoFocus)

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)          # 先让 QSS 画底与文字
        if self.isChecked():
            color = theme.TEXT
        elif self._hover:
            color = theme.TEXT
        else:
            color = theme.TEXT_MUTED
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self.isChecked():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(theme.ACCENT))
            painter.drawRoundedRect(QRectF(4.0, (self.height() - 18.0) / 2.0,
                                           3.0, 18.0), 1.5, 1.5)
        top = (self.height() - ICON_SIZE) / 2.0
        paint_nav_icon(painter, self._kind, QRectF(13.0, top, ICON_SIZE, ICON_SIZE), color)
        painter.end()


class NavSection(QLabel):
    """分组小标题（"主功能" / "系统"）。"""

    def __init__(self, key, parent=None):
        super().__init__(_(key), parent)
        self._key = key
        self.setObjectName("NavSection")
        self.setFixedHeight(16)

    def retranslate(self):
        self.setText(_(self._key))


# ══════════════════════════════════════════════════════════
# 品牌区
# ══════════════════════════════════════════════════════════
class LogoTile(QWidget):
    """品牌方块：保留几何 D，但改成流光绯红玻璃底 + 白色标记。"""

    def __init__(self, size=34, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        from core.brand import _glyph
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            s = float(self.width())
            body = QRectF(0.5, 0.5, s - 1.0, s - 1.0)
            grad = QLinearGradient(0, 0, 0, s)
            grad.setColorAt(0.0, QColor(theme.ACCENT_HOVER))
            grad.setColorAt(1.0, QColor(theme.ACCENT))
            painter.setPen(Qt.NoPen)
            painter.setBrush(grad)
            painter.drawRoundedRect(body, s * 0.235, s * 0.235)
            # 极淡顶部高光
            hi = QLinearGradient(0, 0, 0, s * 0.55)
            hi.setColorAt(0.0, QColor(255, 255, 255, 68))
            hi.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(hi)
            painter.drawRoundedRect(body, s * 0.235, s * 0.235)
            painter.setBrush(QColor(255, 255, 255, 246))
            painter.drawPath(_glyph(s))
        finally:
            painter.end()


class StatusDot(QWidget):
    """监控状态灯：运行=绿色带光晕，空闲=灰点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self.setFixedSize(16, 16)
        self.setToolTip(_("nav.status.idle"))

    def set_active(self, active):
        if self._active == active:
            return
        self._active = active
        self.setToolTip(_("nav.status.running") if active else _("nav.status.idle"))
        self.update()

    def retranslate(self):
        self.setToolTip(_("nav.status.running") if self._active else _("nav.status.idle"))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self._active:
            halo = QColor(theme.OK)
            halo.setAlpha(55)
            painter.setPen(Qt.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(1.5, 1.5, 13, 13))
            painter.setBrush(QColor(theme.OK))
            painter.drawEllipse(QRectF(4.5, 4.5, 7, 7))
        else:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(theme.TEXT_DIM))
            painter.drawEllipse(QRectF(5, 5, 6, 6))
        painter.end()


class BrandHeader(QWidget):
    """品牌区：方块 + 名称 + "DESKTOP · vX" + 状态灯，整块可拖动窗口。"""

    def __init__(self, version="v1.0.0", parent=None):
        super().__init__(parent)
        # 高度取内容自然高度（标题 19 + 副标题 14 + 行距 ≈ 37）再留 3px 余量。
        # 写死 60 会让内容顶到块首、下方空出 25px 死区；
        # 压到 36 又让两行文字贴着上下沿，看起来"挤"。
        self.setFixedHeight(40)
        self._drag_pos = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(10)

        self.logo = LogoTile()
        layout.addWidget(self.logo)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        # 主副标题之间 2px：1px 在 100% 缩放下两行几乎粘在一起
        text_col.setSpacing(2)
        self.lbl_title = QLabel(_("app.title"))
        self.lbl_title.setObjectName("BrandTitle")
        self.lbl_sub = QLabel(f"DESKTOP · {version}")
        self.lbl_sub.setObjectName("BrandSub")
        text_col.addWidget(self.lbl_title)
        text_col.addWidget(self.lbl_sub)
        layout.addLayout(text_col, 1)

        self.dot = StatusDot()
        layout.addWidget(self.dot, 0, Qt.AlignVCenter)

    def retranslate(self):
        self.lbl_title.setText(_("app.title"))
        self.dot.retranslate()

    # ── 拖动整窗（侧栏顶部没有标题栏覆盖，必须自己接管） ──
    def mousePressEvent(self, event):
        window = self.window()
        if event.button() == Qt.LeftButton and window is not None:
            self._drag_pos = (event.globalPosition().toPoint()
                              - window.frameGeometry().topLeft())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)


# ══════════════════════════════════════════════════════════
# 主题色板
# ══════════════════════════════════════════════════════════
class AccentDot(QWidget):
    """单个主题色圆点：选中态画外环。"""

    picked = Signal(str)

    def __init__(self, color, label_key, parent=None):
        super().__init__(parent)
        self._color = color
        self._label_key = label_key
        self._selected = False
        self.setFixedSize(16, 16)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(_(label_key))

    def set_selected(self, selected):
        if self._selected == selected:
            return
        self._selected = selected
        self.update()

    def retranslate(self):
        self.setToolTip(_(self._label_key))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        if self._selected:
            ring = QColor(self._color)
            ring.setAlpha(110)
            painter.setBrush(ring)
            painter.drawEllipse(QRectF(0.5, 0.5, 15, 15))
        painter.setBrush(QColor(self._color))
        radius = 4.6 if self._selected else 5.2
        center = 8.0
        painter.drawEllipse(QRectF(center - radius, center - radius,
                                   radius * 2, radius * 2))
        painter.end()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.picked.emit(self._color)
        super().mouseReleaseEvent(event)


class AccentPicker(QWidget):
    """底部一行：主题色板。"""

    accent_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(30)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 0, 6, 0)
        layout.setSpacing(5)

        self.lbl = QLabel(_("nav.theme"))
        self.lbl.setObjectName("ThemeLabel")
        layout.addWidget(self.lbl)
        layout.addStretch(1)

        self.dots = []
        current = theme.ACCENT.lower()
        for color, key in theme.ACCENT_PRESETS:
            dot = AccentDot(color, key)
            dot.set_selected(color.lower() == current)
            dot.picked.connect(self._on_picked)
            layout.addWidget(dot)
            self.dots.append(dot)

    def _on_picked(self, color):
        for dot in self.dots:
            dot.set_selected(dot._color.lower() == color.lower())
        self.accent_changed.emit(color)

    def select(self, color):
        """外部设置当前色（启动时按配置回填）。"""
        for dot in self.dots:
            dot.set_selected(dot._color.lower() == (color or "").lower())

    def retranslate(self):
        self.lbl.setText(_("nav.theme"))
        for dot in self.dots:
            dot.retranslate()


# ══════════════════════════════════════════════════════════
# 侧边栏
# ══════════════════════════════════════════════════════════
class SidebarShadow(QWidget):
    """悬浮侧栏外侧的柔和投影层（第 204 轮）。

    单独一层垫在 Sidebar 下方：主窗口根布局留白 12px，投影向外扩散 10px
    后刚好落在留白里，不改动 Sidebar 本身的几何/宽度/圆角布局。
    多层低 alpha 圆角叠出柔边，不画 1px 实线边框、不做实时高斯模糊。
    """

    PAD = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

    def paintEvent(self, event):
        # 第 205 轮：改用 ui.frost.paint_shadow 统一外投影（与页面卡片同一套
        # 层数/alpha/基色），并比第 204 轮减淡一档（用户：侧边栏阴影略淡一点）。
        from ui import frost
        p = QPainter(self)
        try:
            card = QRectF(self.rect()).adjusted(self.PAD, self.PAD,
                                                -self.PAD, -self.PAD)
            frost.paint_shadow(p, card, SIDEBAR_RADIUS)
        finally:
            p.end()


class Sidebar(QFrame):
    """整条侧栏。对外只暴露：nav_buttons / 切页同步 / 状态灯 / 色板。"""

    page_requested = Signal(str)
    accent_changed = Signal(str)

    def __init__(self, version="v1.0.0", parent=None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(SIDEBAR_W)
        # 第 202 轮：悬浮岛式侧栏 —— 不贴窗口边、圆角 22 独立玻璃卡片，
        # 背景由 paintEvent 抗锯齿自绘（QSS 圆角透底不可靠且边缘有锯齿）。
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAutoFillBackground(False)

        self._monitoring = False

        layout = QVBoxLayout(self)
        # 顶部 16px：品牌块原来贴着窗口上沿（只有 10px），视觉上"顶到死角"。
        # 底部收到 12px 收尾，色板不至于贴着窗口下沿。
        layout.setContentsMargins(10, 16, 10, 12)
        layout.setSpacing(0)

        self.brand = BrandHeader(version)
        layout.addWidget(self.brand)
        layout.addSpacing(18)

        self.nav_buttons = []
        self.sections = []
        for index, (section_key, items) in enumerate(NAV_LAYOUT):
            if index > 0:
                layout.addSpacing(16)
            if section_key:
                section = NavSection(section_key)
                self.sections.append(section)
                layout.addWidget(section)
                layout.addSpacing(8)
            for row, (key, kind) in enumerate(items):
                # 只在行与行之间留白：组尾再多一段空隙会把下一组标题推远
                if row:
                    layout.addSpacing(NAV_ITEM_GAP)
                btn = NavButton(kind, _("nav." + key))
                btn.clicked.connect(
                    lambda checked=False, k=key: self.page_requested.emit(k)
                )
                layout.addWidget(btn)
                self.nav_buttons.append((key, btn))

        layout.addStretch(1)

        self.accent_picker = AccentPicker()
        self.accent_picker.accent_changed.connect(self.accent_changed)
        layout.addWidget(self.accent_picker)

        self.dot = self.brand.dot

    # ── 第 202 轮：悬浮岛式玻璃底（抗锯齿圆角 22，无实线边框） ──
    def paintEvent(self, event):
        from ui import frost
        p = QPainter(self)
        try:
            brush = frost.panel_brush("sidebar")
            # 顶部极淡提亮（<=14），底部不加阴影线：边界靠外侧投影 + 底色差
            lift = QColor(255, 255, 255, 14 if not theme.is_dark() else 10)
            frost.paint_glass_panel(p, self.rect(), SIDEBAR_RADIUS, brush,
                                    highlight_alpha=16, top_lift=lift)
        finally:
            p.end()

    # ── 状态同步 ──
    def set_current(self, key):
        for k, btn in self.nav_buttons:
            btn.setChecked(k == key)

    def set_monitoring(self, active):
        """监控启停 → 品牌区状态灯（绿色带光晕 / 灰点）。"""
        self._monitoring = bool(active)
        self.dot.set_active(self._monitoring)

    def retranslate(self):
        for key, btn in self.nav_buttons:
            btn.setText(_("nav." + key))
        for section in self.sections:
            section.retranslate()
        self.brand.retranslate()
        self.accent_picker.retranslate()
