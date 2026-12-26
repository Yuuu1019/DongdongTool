"""无边框对话框外壳：自绘深色标题栏 + 可滚动内容区 + 底部按钮栏。

为什么单独拆一个模块：
原生 Windows 标题栏跟随系统主题绘制，深色界面上顶着一条浅灰/白条非常割裂，
而且没法做圆角、没法跟应用配色联动。把标题栏自己画之后，标题、关闭按钮、
圆角、边距全部由 QSS 控制，和主界面是同一套 token。

结构（子类只需要往 `content_layout` / `footer_layout` 里塞东西）：

    QDialog (frameless, translucent, 带阴影留白)
     └ _DialogSurface                  圆角 24 + 磨砂模糊底图 + 半透明主题 tint
        ├ DialogTitleBar               44px，标题 + 关闭
        ├ QScrollArea#DialogScroll     内容区，超高时自己滚
        │   └ QWidget                  子类内容
        └ QFrame#DialogFooter          底部按钮栏（无分隔线）

第 200 轮：二级窗口真实磨砂玻璃（抓父窗口画面 → frost_backdrop 模糊 → tint）。
第 201 轮（照抄 PureTune MainWindow.xaml:4079-4140 / UpdateGlassIntensityVisuals）：
- 圆角 24px；遮罩 #5A0B0E18（rgba(11,14,24,90)）；
- 阴影 DropShadow BlurRadius 44 / ShadowDepth 12 / Opacity 0.28 / Color #22120C：
  窗口四周留 SHADOW_PAD 透明边，在 FramelessDialog.paintEvent 里画自烘焙圆角投影；
- 弹窗 tint 按 core/glass.py 的 profile：浅色 standard 184 / strong 154，
  Carbon 200/164，PureBlack 206/170（底图仍是父窗口该区域的模糊画面，不再提饱和）。
- 抓不到父窗口时用实心主题色兜底，绝不透出底下的可读文字；模态压暗遮罩保留。
"""

from PySide6.QtCore import (
    QEvent, QPoint, QPointF, QRect, QSize, Qt, QRectF, QTimer, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
    QPixmap, QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from core.i18n import _
from ui import theme

TITLE_BAR_H = 44

#: 第 201 轮：弹窗投影（抄 PureTune SettingsCard DropShadowEffect）
#: 第 207 轮后用户反馈「阴影太大、四周都有」：缩小、减淡，并改为只向下（见
#: _shadow_pixmap 的下半部渐显蒙版）。
SHADOW_BLUR = 24
SHADOW_DEPTH = 8
SHADOW_OPACITY = 0.20
SHADOW_COLOR = "#22120C"
#: 弹窗阴影留白（左, 上, 右, 下）：投影向下偏移 12 + 模糊 44，四周留足空间不裁切
SHADOW_PAD_LEFT = 28
SHADOW_PAD_TOP = 20
SHADOW_PAD_RIGHT = 28
SHADOW_PAD_BOTTOM = 36
SHADOW_PAD_X = SHADOW_PAD_LEFT + SHADOW_PAD_RIGHT
SHADOW_PAD_Y = SHADOW_PAD_TOP + SHADOW_PAD_BOTTOM
#: 模态压暗遮罩颜色：PureTune #5A0B0E18 -> rgba(11, 14, 24, 90)
SCRIM_R, SCRIM_G, SCRIM_B, SCRIM_A = 0x0B, 0x0E, 0x18, 0x5A


class DialogGlyph(QWidget):
    """标题栏左侧的小图标：圆角方块 + 两条推子（"设置"语义）。

    不引图标字体、不用位图：字体缺失会变方框，位图在 150% 缩放下发糊。
    18×18 坐标系手绘，随主题色走。三条杠会和"汉堡菜单"混淆，所以只画
    两条带滑块的线，跟侧栏「全局设置」的图标同一套语言。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.ACCENT_SOFT))
        painter.drawRoundedRect(QRectF(0, 0, 18, 18), 5, 5)

        painter.setBrush(QColor(theme.ACCENT_TEXT))
        for y, knob_x in ((6.8, 11.6), (11.2, 6.6)):
            painter.drawRoundedRect(QRectF(4.2, y - 0.85, 9.6, 1.7), 0.85, 0.85)
            # 滑块用底色挖出来，读起来才是"推子"而不是一条横线
            painter.save()
            painter.setBrush(QColor(theme.ACCENT_SOFT))
            painter.drawEllipse(QRectF(knob_x - 1.5, y - 1.5, 3.0, 3.0))
            painter.restore()
        painter.end()


class DialogTitleBar(QWidget):
    """自绘标题栏：图标 + 标题 + 关闭按钮，空白处可拖动整个窗口。"""

    close_requested = Signal()

    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self.setObjectName("DialogTitleBar")
        self.setFixedHeight(TITLE_BAR_H)

        self._drag_from = None          # 按下时的全局坐标
        self._win_from = None           # 按下时的窗口左上角

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 8, 0)
        layout.setSpacing(9)

        self.glyph = DialogGlyph()
        layout.addWidget(self.glyph)

        self.lbl_title = QLabel(title)
        self.lbl_title.setObjectName("DialogBarTitle")
        layout.addWidget(self.lbl_title)
        layout.addStretch(1)

        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("DialogClose")
        self.btn_close.setFixedSize(34, 26)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setFocusPolicy(Qt.NoFocus)
        self.btn_close.clicked.connect(self.close_requested)
        layout.addWidget(self.btn_close)

    def set_title(self, text):
        self.lbl_title.setText(text)

    # ── 拖动 ──
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            # 用全局坐标：窗口移动过程中局部坐标会跟着变，按局部差值算会抖
            self._drag_from = event.globalPosition().toPoint()
            self._win_from = self.window().frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_from is not None and (event.buttons() & Qt.LeftButton):
            delta = event.globalPosition().toPoint() - self._drag_from
            self.window().move(self._win_from + delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_from = None
        self._win_from = None
        super().mouseReleaseEvent(event)


#: 可拖拽缩放的边缘宽度（像素）
RESIZE_MARGIN = 6
RESIZE_CORNER = 12


def edges_at(pos, width, height, margin=RESIZE_MARGIN, corner=RESIZE_CORNER):
    """判断窗口内坐标落在哪条边 / 哪个角，返回 Qt.Edges 组合。

    抽成纯函数是为了能单测：真的拖拽要经过系统缩放循环，测试里没法模拟。
    """
    x, y = pos.x(), pos.y()
    left = x < margin
    right = x >= width - margin
    top = y < margin
    bottom = y >= height - margin
    in_left = x < corner
    in_right = x >= width - corner
    in_top = y < corner
    in_bottom = y >= height - corner

    edges = Qt.Edges()
    if top or (in_top and (left or right)):
        edges |= Qt.TopEdge
    if bottom or (in_bottom and (left or right)):
        edges |= Qt.BottomEdge
    if left or (in_left and (top or bottom)):
        edges |= Qt.LeftEdge
    if right or (in_right and (top or bottom)):
        edges |= Qt.RightEdge
    return edges


class _ResizeEdge(QWidget):
    """无边框对话框的边缘拖动条。

    为什么不用 WS_THICKFRAME：对话框是 WA_TranslucentBackground（圆角需要），
    加系统边框会在四角画出一圈不透明的框。这里改成透明小控件 + 
    QWindow.startSystemResize()，圆角和缩放两不误。
    """

    def __init__(self, parent, edges, cursor):
        super().__init__(parent)
        self._edges = edges
        self.setCursor(cursor)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setMouseTracking(True)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            window = self.window()
            handle = window.windowHandle() if window else None
            if handle is not None:
                handle.startSystemResize(self._edges)
                event.accept()
                return
        super().mousePressEvent(event)


class _DialogScrim(QWidget):
    """模态二级窗口打开时盖在父窗口上的压暗遮罩（第 199 轮）。

    - 只负责画半透明暗层：不抢焦点（NoFocus）、不吃鼠标（TransparentForMouseEvents），
      模态行为仍由 QDialog 自己保证；
    - 是父窗口的子控件，随父窗口 resize 同步几何；
    - 对话框隐藏/销毁时由 FramelessDialog 移除。
    """

    def __init__(self, host):
        super().__init__(host)
        self.setObjectName("DialogScrim")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(host.rect())

    def paintEvent(self, event):
        painter = QPainter(self)
        # 第 201 轮：照抄 PureTune SettingsOverlay #5A0B0E18 -> rgba(11,14,24,90)
        painter.fillRect(self.rect(), QColor(SCRIM_R, SCRIM_G, SCRIM_B, SCRIM_A))
        painter.end()


class _DialogSurface(QFrame):
    """二级窗口表面（第 201 轮：圆角 24 + 磨砂底图 + PureTune tint）。

    paintEvent：
      1) 裁 24px 圆角路径；
      2) 有磨砂底图（backdrop，来自父窗口该区域的模糊画面）→ 先 drawPixmap；
      3) 叠 core.glass.dialog_tint 给出的 tint（浅色 standard 184 / strong 154，
         Carbon 200/164，PureBlack 206/170）；无底图或 off 档用实心主题色纵向微渐变
         兜底（alpha 255），绝不透出底下的可读文字；
      4) 最后描一圈 alpha <= 18 的 1px 极淡高光边（不是实线硬边框）。
    """

    RADIUS = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DialogSurface")
        self._backdrop = None          # QPixmap：父窗口区域的磨砂模糊底图
        self._backdrop_level = None    # 底图对应的玻璃档（切档后旧图不顶用）

    @staticmethod
    def glass_level():
        try:
            from core import glass as _glass
            from core.config import Config as _Cfg
            lvl = str(_Cfg.get("glass_level", _glass.DEFAULT_LEVEL)
                      or _glass.DEFAULT_LEVEL)
            return lvl if lvl in _glass.LEVELS else _glass.DEFAULT_LEVEL
        except Exception:
            return "standard"

    def set_backdrop(self, pixmap, level=None):
        self._backdrop = pixmap
        self._backdrop_level = level if level is not None else self.glass_level()
        self.update()

    def backdrop(self):
        return self._backdrop

    def paintEvent(self, event):
        from core import glass as _glass
        level = self.glass_level()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        p.setClipPath(path)

        tk = dict(theme.TOKENS, _DARK=theme.is_dark(),
                  _GLASS_KIND=theme.current_glass_kind())
        tr, tg, tb, ta = _glass.dialog_tint(
            level, tk, ambient=theme.AMBIENT_COLORS, dark=theme.is_dark())
        backdrop = self._backdrop
        if (backdrop is not None and level != "off"
                and self._backdrop_level == level and not backdrop.isNull()):
            p.drawPixmap(self.rect(), backdrop)
            p.fillPath(path, QColor(int(round(tr)), int(round(tg)),
                                    int(round(tb)), int(ta)))
        else:
            # off 档或抓不到父窗口：profile 弹窗底色实心纵向微渐变（alpha 恒 255），
            # 深色也不再是死平灰，alpha 255 保证不透底
            solid = QColor(int(round(tr)), int(round(tg)), int(round(tb)), 255)
            top = QColor(solid)
            lift = 0.05 if theme.is_dark() else 0.35
            top.setRed(min(255, int(solid.red() + (255 - solid.red()) * lift)))
            top.setGreen(min(255, int(solid.green() + (255 - solid.green()) * lift)))
            top.setBlue(min(255, int(solid.blue() + (255 - solid.blue()) * lift)))
            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, solid)
            p.fillPath(path, QBrush(grad))

        # 极淡高光边：统一走 ui.frost（alpha <= 16，抗锯齿，不是硬边框）
        p.setClipping(False)
        try:
            from ui.frost import paint_highlight, HIGHLIGHT_ALPHA
            paint_highlight(p, path, HIGHLIGHT_ALPHA)
        except Exception:
            pen = QPen(QColor(255, 255, 255, 16), 1.0)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        p.end()


class FramelessDialog(QDialog):
    """带自绘标题栏的模态对话框基类。

    子类在 `__init__` 里调 `super().__init__(parent, title)`，然后：
    - 往 `self.content_layout` 加内容（该区域会滚动）；
    - 往 `self.footer_layout` 加按钮（该区域固定，不随内容滚走）。
    """

    def __init__(self, parent=None, title=""):
        super().__init__(parent)
        self.setObjectName("FramelessDialog")
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        # 只有透明背景才能让 #DialogSurface 的圆角外面透出去；不透明的话
        # 四角会留下一块方形的底色，比不做圆角更难看。
        # 第 199 轮：表面本身已改为实心合成色（DialogSurface alpha=255），
        # 透明属性只用于圆角外那圈 0 像素，不会把内容透出来。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setWindowTitle(title)
        self._scrim = None
        self._scrim_host = None
        self._shadow_pix = None
        self._shadow_key = None

        outer = QVBoxLayout(self)
        # 第 201 轮：四周留白给 44/12/0.28 的圆角投影（自绘于 paintEvent）
        outer.setContentsMargins(SHADOW_PAD_LEFT, SHADOW_PAD_TOP,
                                 SHADOW_PAD_RIGHT, SHADOW_PAD_BOTTOM)
        outer.setSpacing(0)

        self.surface = _DialogSurface()
        outer.addWidget(self.surface)

        root = QVBoxLayout(self.surface)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.title_bar = DialogTitleBar(title)
        self.title_bar.close_requested.connect(self.reject)
        root.addWidget(self.title_bar)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("DialogScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)

        self.scroll_body = QWidget()
        self.scroll_body.setObjectName("DialogScrollBody")
        self.content_layout = QVBoxLayout(self.scroll_body)
        self.content_layout.setContentsMargins(26, 4, 26, 12)
        self.content_layout.setSpacing(16)
        self.scroll.setWidget(self.scroll_body)

        self.footer = QFrame()
        self.footer.setObjectName("DialogFooter")
        self.footer_layout = QHBoxLayout(self.footer)
        self.footer_layout.setContentsMargins(26, 14, 26, 16)
        self.footer_layout.setSpacing(10)
        root.addWidget(self.footer)

        self._auto_height = None        # (宽, 最大高, 最小高)，见 fit_to_content

        # 用户反馈：二级窗口在大屏上偏大、却没法拖小。给所有 FramelessDialog
        # 装上八向缩放（四边 + 四角），默认最小 360x200 不挡小提示框。
        self.setMinimumSize(360, 200)
        self._resize_edges = []
        self._install_resize_edges()

        # 磨砂底图重建计时器（resize / move / 主题切换时去抖重建）
        self._backdrop_timer = QTimer(self)
        self._backdrop_timer.setSingleShot(True)
        self._backdrop_timer.timeout.connect(self._capture_backdrop)

    def _install_resize_edges(self):
        """四边 + 四角各一个透明拖动条，按下即交给系统缩放循环。"""
        specs = (
            (Qt.LeftEdge, Qt.SizeHorCursor),
            (Qt.RightEdge, Qt.SizeHorCursor),
            (Qt.TopEdge, Qt.SizeVerCursor),
            (Qt.BottomEdge, Qt.SizeVerCursor),
            (Qt.TopEdge | Qt.LeftEdge, Qt.SizeFDiagCursor),
            (Qt.TopEdge | Qt.RightEdge, Qt.SizeBDiagCursor),
            (Qt.BottomEdge | Qt.LeftEdge, Qt.SizeBDiagCursor),
            (Qt.BottomEdge | Qt.RightEdge, Qt.SizeFDiagCursor),
        )
        for edges, cursor in specs:
            self._resize_edges.append(_ResizeEdge(self, edges, cursor))
        self._position_edges()

    def _position_edges(self):
        width, height = self.width(), self.height()
        m, c = RESIZE_MARGIN, RESIZE_CORNER
        rects = (
            (Qt.LeftEdge, 0, 0, m, height),
            (Qt.RightEdge, width - m, 0, m, height),
            (Qt.TopEdge, 0, 0, width, m),
            (Qt.BottomEdge, 0, height - m, width, m),
            (Qt.TopEdge | Qt.LeftEdge, 0, 0, c, c),
            (Qt.TopEdge | Qt.RightEdge, width - c, 0, c, c),
            (Qt.BottomEdge | Qt.LeftEdge, 0, height - c, c, c),
            (Qt.BottomEdge | Qt.RightEdge, width - c, height - c, c, c),
        )
        by_edges = {edges: (x, y, w, h) for edges, x, y, w, h in rects}
        for edge in getattr(self, "_resize_edges", ()):
            x, y, w, h = by_edges[edge._edges]
            edge.setGeometry(int(x), int(y), max(1, int(w)), max(1, int(h)))
            edge.raise_()                 # 必须在内容之上，否则拖不到

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_edges()
        self._shadow_pix = None
        self._shadow_key = None
        # 尺寸变了：父窗口同位置的画面区域也变了，去抖重建磨砂底图
        if self.isVisible() and getattr(self, "_backdrop_timer", None) is not None:
            self._backdrop_timer.start(30)

    def _shadow_pixmap(self):
        """自烘焙弹窗投影：圆角 24 面板下移 8px，色 #22120C @0.20，模糊 24px。

        投影只保留在下半部：用竖向蒙版把上半部渐隐为 0，避免弹窗四周一圈
        等量阴影（用户反馈「阴影太大、四周都有」）。
        """
        from core import glass as _glass
        w, h = self.width(), self.height()
        key = (w, h)
        if self._shadow_key == key and self._shadow_pix is not None:
            return self._shadow_pix
        if w <= 4 or h <= 4:
            return None
        img = QImage(w, h, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        c = QColor(SHADOW_COLOR)
        c.setAlpha(int(round(SHADOW_OPACITY * 255)))
        p.setBrush(c)
        g = self.surface.geometry().translated(0, SHADOW_DEPTH)
        path = QPainterPath()
        path.addRoundedRect(QRectF(g), _DialogSurface.RADIUS, _DialogSurface.RADIUS)
        p.drawPath(path)
        p.end()
        blurred = _glass.blur_image(img, SHADOW_BLUR)
        # 第 207 轮后：只向下投影 —— 上半部 alpha=0，下半部渐显到 1
        mp = QPainter(blurred)
        mp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        top = float(self.surface.y())
        bottom = float(self.surface.y() + self.surface.height())
        mask = QLinearGradient(0.0, top, 0.0, bottom)
        mask.setColorAt(0.0, QColor(0, 0, 0, 0))
        mask.setColorAt(0.45, QColor(0, 0, 0, 0))
        mask.setColorAt(1.0, QColor(0, 0, 0, 255))
        mp.fillRect(blurred.rect(), QBrush(mask))
        mp.end()
        pix = QPixmap.fromImage(blurred)
        self._shadow_pix = pix
        self._shadow_key = key
        return pix

    def paintEvent(self, event):
        # 只画投影；表面像素由上层子控件 _DialogSurface 覆盖
        try:
            pix = self._shadow_pixmap()
            if pix is not None:
                p = QPainter(self)
                p.drawPixmap(0, 0, pix)
                p.end()
        except Exception:
            pass

    def moveEvent(self, event):
        super().moveEvent(event)
        # 移动后弹窗背后的父窗口区域变了：去抖重抓
        if self.isVisible() and getattr(self, "_backdrop_timer", None) is not None:
            self._backdrop_timer.start(80)

    def fit_to_content(self, width=None, max_height=900, min_height=320):
        """按内容真实高度定高，首次显示时生效。

        内容少时（比如只导入 2 条规则）固定高会留半屏空白；内容多时又需要
        滚动。这里取「内容高度」并夹在 [min_height, max_height] 之间：
        少则不空，多则滚。
        """
        self._auto_height = (width, max_height, min_height)

    def _apply_auto_height(self):
        width, max_height, min_height = self._auto_height
        if width:
            self.resize(width + SHADOW_PAD_X, self.height())
        layout = self.layout()
        if layout is not None:
            layout.activate()
        body = self.scroll_body.sizeHint().height()
        chrome = self.title_bar.height() + self.footer.sizeHint().height()
        # 目标高度指表面（内容区）高度；窗口额外含上下阴影留白
        target = max(min_height, min(max_height, body + chrome + 6))
        self.resize(self.width(), target + SHADOW_PAD_Y)

    def fit_to_screen(self, width=620, height=780):
        """按偏好尺寸打开，但不超过屏幕可用区域的 92%（笔记本 768 高的屏）。"""
        screen = self.screen() or QApplication.primaryScreen()
        w, h = width + SHADOW_PAD_X, height + SHADOW_PAD_Y
        if screen is None:
            self.resize(w, h)
            return
        avail = screen.availableGeometry()
        self.resize(min(w, int(avail.width() * 0.88)),
                    min(h, int(avail.height() * 0.85)))

    def center_on_parent(self):
        """居中到父窗口（没有父窗口就居中到屏幕）。"""
        anchor = self.parentWidget()
        if anchor is not None and anchor.window() is not None:
            rect = anchor.window().frameGeometry()
        else:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is None:
                return
            rect = screen.availableGeometry()
        self.move(rect.center().x() - self.width() // 2,
                  rect.center().y() - self.height() // 2)

    def showEvent(self, event):
        # 首次显示才定高度/居中：之后用户拖动过窗口，再显示必须保持原位
        first = not getattr(self, "_centered_once", False)
        if first and self._auto_height is not None:
            self._apply_auto_height()
        super().showEvent(event)
        if first:
            self._centered_once = True
            self.center_on_parent()
        # 先抓父窗口画面（遮罩还没盖上去，避免二次压暗）→ 再装模态压暗遮罩
        self._capture_backdrop()
        self._install_scrim()
        # 布局/位置稳定后再抓一次（首次 show 时 surface 几何可能还没最终生效）
        if getattr(self, "_backdrop_timer", None) is not None:
            self._backdrop_timer.start(0)

    def hideEvent(self, event):
        self._remove_scrim()
        self._clear_backdrop()
        super().hideEvent(event)

    def done(self, result):
        self._remove_scrim()
        self._clear_backdrop()
        super().done(result)

    def closeEvent(self, event):
        self._remove_scrim()
        self._clear_backdrop()
        super().closeEvent(event)

    # ── 磨砂玻璃底图（第 200 轮） ──
    def _backdrop_host(self):
        """磨砂底图的宿主：父控件所属的顶层窗口（抓它的画面）。"""
        parent = self.parentWidget()
        if parent is None:
            return None
        host = parent.window()
        if host is None or host is self:
            return None
        return host

    def _clear_backdrop(self):
        try:
            timer = getattr(self, "_backdrop_timer", None)
            if timer is not None:
                timer.stop()
            surface = getattr(self, "surface", None)
            if surface is not None:
                surface.set_backdrop(None)
        except Exception:
            pass

    def _grab_host(self, host):
        """抓父窗口画面；临时藏起压暗遮罩，避免把遮罩也抓进底图（二次压暗）。"""
        scrim = getattr(self, "_scrim", None)
        hidden = False
        if scrim is not None and scrim.isVisible():
            scrim.setVisible(False)
            hidden = True
        try:
            return host.grab()
        finally:
            if hidden:
                try:
                    scrim.setVisible(True)
                    scrim.raise_()
                except Exception:
                    pass

    def _capture_backdrop(self):
        """抓父窗口当前画面 → 裁弹窗区域 → 模糊（不提饱和）→ 表面控件绘制。"""
        surface = getattr(self, "surface", None)
        if surface is None:
            return
        try:
            from core import glass as _glass
        except Exception:
            return
        level = surface.glass_level()
        if level == "off" or not self.isVisible():
            surface.set_backdrop(None, level)
            return
        host = self._backdrop_host()
        if host is None or not host.isVisible():
            surface.set_backdrop(None, level)
            return
        try:
            w, h = surface.width(), surface.height()
            if w < 8 or h < 8:
                surface.set_backdrop(None, level)
                return
            host_pix = self._grab_host(host)
            if host_pix is None or host_pix.isNull():
                surface.set_backdrop(None, level)
                return
            dpr = float(host_pix.devicePixelRatio() or 1.0)
            # 弹窗表面左上角在父窗口坐标系里的偏移（逻辑像素）
            h_org = host.mapToGlobal(QPoint(0, 0))
            d_org = self.surface.mapToGlobal(QPoint(0, 0))
            dx, dy = d_org.x() - h_org.x(), d_org.y() - h_org.y()
            tw, th = max(1, int(round(w * dpr))), max(1, int(round(h * dpr)))
            src = QRect(int(round(dx * dpr)), int(round(dy * dpr)), tw, th)
            img = _glass.frost_backdrop(
                host_pix.toImage(), src, tw, th, level,
                dark=theme.is_dark(), fallback=theme.BG_APP)
            if img is None:
                surface.set_backdrop(None, level)
                return
            pix = QPixmap.fromImage(img)
            pix.setDevicePixelRatio(dpr)
            surface.set_backdrop(pix, level)
        except Exception:
            try:
                surface.set_backdrop(None, level)
            except Exception:
                pass

    def on_theme_applied(self):
        """主题 / 玻璃档切换后：重建磨砂底图并按新 tint 重绘表面。"""
        try:
            self._capture_backdrop()
        except Exception:
            pass
        try:
            self.surface.update()
        except Exception:
            pass

    # ── 父窗口压暗遮罩 ──
    def _scrim_target(self):
        """遮罩宿主：父窗口（顶层窗口）；父窗口本身也是本类对话框时不压暗，
        避免把自身的表面也一起盖住。"""
        parent = self.parentWidget()
        if parent is None:
            return None
        host = parent.window()
        if host is None or host is self:
            return None
        try:
            if isinstance(host, FramelessDialog):
                return None
        except Exception:
            pass
        return host

    def _install_scrim(self):
        host = self._scrim_target()
        if host is None:
            return
        try:
            if self._scrim is not None and self._scrim_host is host:
                self._scrim.setGeometry(host.rect())
                self._scrim.raise_()
                self._scrim.show()
                return
            self._remove_scrim()
            scrim = _DialogScrim(host)
            scrim.show()
            scrim.raise_()
            host.installEventFilter(self)
            self._scrim = scrim
            self._scrim_host = host
        except Exception:
            self._remove_scrim()

    def _remove_scrim(self):
        scrim, host = getattr(self, "_scrim", None), getattr(self, "_scrim_host", None)
        self._scrim = None
        self._scrim_host = None
        if host is not None:
            try:
                host.removeEventFilter(self)
            except Exception:
                pass
        if scrim is not None:
            try:
                scrim.hide()
                scrim.deleteLater()
            except Exception:
                pass

    def eventFilter(self, obj, event):
        if getattr(self, "_scrim_host", None) is obj and getattr(self, "_scrim", None) is not None:
            try:
                from PySide6.QtCore import QEvent
                if event.type() == QEvent.Resize:
                    self._scrim.setGeometry(obj.rect())
                    self._scrim.raise_()
            except Exception:
                pass
        return super().eventFilter(obj, event)

    # ── 内容区页头 ──
    def set_heading(self, title, subtitle=""):
        """内容区顶部的大标题 + 一句说明；切语言时再调一次即可完成重翻。

        标题栏显示的是应用名，这里才是「这个对话框在干什么」——
        两处都写同一句话等于把同一件事说两遍。
        """
        if getattr(self, "_head_widget", None) is None:
            head = QWidget()
            head_layout = QVBoxLayout(head)
            head_layout.setContentsMargins(2, 6, 2, 0)
            head_layout.setSpacing(5)

            self.head_title = QLabel("")
            self.head_title.setObjectName("DialogTitle")
            head_layout.addWidget(self.head_title)

            self.head_subtitle = QLabel("")
            self.head_subtitle.setObjectName("DialogSubtitle")
            self.head_subtitle.setWordWrap(True)
            head_layout.addWidget(self.head_subtitle)

            self._head_widget = head
            self.content_layout.insertWidget(0, head)

        self.head_title.setText(title)
        self.head_subtitle.setText(subtitle)
        self.head_subtitle.setVisible(bool(subtitle))


class InputDialog(FramelessDialog):
    """单行文本输入（替代 QInputDialog.getText，样式跟应用一致）。

    `get_text()` 的返回签名与 QInputDialog 对齐：`(文本, 是否确认)`，
    调用方不用改判断逻辑。
    """

    def __init__(self, parent=None, title="", label="", text="", placeholder=""):
        super().__init__(parent, title)
        # 尺寸先定再建控件：fit_to_screen 依赖屏幕信息，与控件无关
        self.setMinimumWidth(420)
        self.resize(460, 210)
        self.fit_to_content(460, 300, 180)

        self.content_layout.setContentsMargins(26, 18, 26, 8)
        self.content_layout.setSpacing(10)

        self._label = QLabel(label)
        self._label.setObjectName("FieldLabel")
        # 这里标签独占一行，不需要表单那 7px 基线下移
        self._label.setProperty("role", "inline")
        self._label.setWordWrap(True)
        self.content_layout.addWidget(self._label)

        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText(placeholder)
        self.edit.selectAll()
        self.edit.returnPressed.connect(self._on_ok)
        self.content_layout.addWidget(self.edit)
        self.content_layout.addStretch(1)

        self.footer_layout.addStretch(1)
        self.btn_cancel = QPushButton(_("common.cancel"))
        self.btn_cancel.setMinimumWidth(88)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("common.ok"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(88)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.footer_layout.addWidget(self.btn_ok)

    def _on_ok(self):
        if not self.edit.text().strip():
            # 空名字没有意义，停在原地让用户补
            self.edit.setFocus()
            return
        self.accept()

    def value(self):
        return self.edit.text().strip()

    @classmethod
    def get_text(cls, parent=None, title="", label="", text="", placeholder=""):
        dlg = cls(parent, title, label, text, placeholder)
        ok = dlg.exec() == QDialog.Accepted
        return dlg.value(), ok


class ChoiceDialog(FramelessDialog):
    """单选项列表（替代 QInputDialog.getItem），每项一行、可点整行选中。"""

    def __init__(self, parent=None, title="", label="", items=None, current=0):
        super().__init__(parent, title)
        self._items = list(items or [])

        self.setMinimumWidth(440)
        self.resize(500, 300)
        self.fit_to_content(500, 460, 210)

        self.content_layout.setContentsMargins(26, 18, 26, 8)
        self.content_layout.setSpacing(10)

        self._label = QLabel(label)
        self._label.setObjectName("FieldLabel")
        # 这里标签独占一行，不需要表单那 7px 基线下移
        self._label.setProperty("role", "inline")
        self._label.setWordWrap(True)
        self.content_layout.addWidget(self._label)

        self.list = QListWidget()
        self.list.setObjectName("ChoiceList")
        self.list.setAlternatingRowColors(False)
        self.list.setFixedHeight(min(44 * max(len(self._items), 1) + 12, 220))
        for text in self._items:
            item = QListWidgetItem(text)
            # 行高固定 40：默认行高在 150% 缩放下会挤成一团
            item.setSizeHint(QSize(0, 40))
            self.list.addItem(item)
        if 0 <= current < self.list.count():
            self.list.setCurrentRow(current)
        self.list.itemDoubleClicked.connect(lambda _i: self._on_ok())
        self.content_layout.addWidget(self.list)
        self.content_layout.addStretch(1)

        self.footer_layout.addStretch(1)
        self.btn_cancel = QPushButton(_("common.cancel"))
        self.btn_cancel.setMinimumWidth(88)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("common.ok"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(88)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.footer_layout.addWidget(self.btn_ok)

    def _on_ok(self):
        if self.list.currentRow() < 0:
            return
        self.accept()

    def value(self):
        row = self.list.currentRow()
        return self._items[row] if 0 <= row < len(self._items) else ""

    def value_index(self):
        return self.list.currentRow()

    @classmethod
    def get_item(cls, parent=None, title="", label="", items=None, current=0,
                 _editable=False):
        """签名与 QInputDialog.getItem 对齐（末位参数保留但不用）。"""
        dlg = cls(parent, title, label, items, current)
        ok = dlg.exec() == QDialog.Accepted
        return dlg.value(), ok


# ══════ 统一确认框（替代 QMessageBox.question / 自定义 addButton 实例） ══════

class ConfirmGlyph(QWidget):
    """28×28 手绘状态图标：问号圆 / 警告三角 / 危险圆。

    不用 QStyle 标准图标：那是系统主题画的，深色界面上要么发白要么带
    白色方底，正是要消灭的东西。手绘跟着配色走，任何缩放下都清晰。
    """

    KIND_QUESTION = "question"
    KIND_WARNING = "warning"
    KIND_DANGER = "danger"

    def __init__(self, kind=KIND_QUESTION, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(28, 28)

    def set_kind(self, kind):
        self._kind = kind
        self.update()

    def paintEvent(self, event):
        from ui import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)

        if self._kind == self.KIND_WARNING:
            p.setBrush(QColor(theme.WARN))
            p.drawPolygon(QPolygonF([
                QPointF(14, 2), QPointF(27, 25), QPointF(1, 25),
            ]))
            text_rect = QRectF(0, 8, 28, 15)
            text_color = theme.WARN_ON
            mark = "!"
        else:
            # 问号 = 普通确认；危险 = 删除/清空这类不可逆动作
            if self._kind == self.KIND_DANGER:
                color, text_color = theme.DANGER, theme.DANGER_ON
            else:
                color, text_color = theme.ACCENT, theme.ACCENT_ON
            p.setBrush(QColor(color))
            p.drawEllipse(QRectF(1, 1, 26, 26))
            text_rect = QRectF(0, 0, 28, 28)
            mark = "!"

        p.setPen(QColor(text_color))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(15)
        p.setFont(font)
        p.drawText(text_rect, Qt.AlignCenter, mark)
        p.end()


class ConfirmDialog(FramelessDialog):
    """是 / 否确认。`ask()` 直接返回 bool，替代 QMessageBox.question。

    原生消息框在 Windows 上永远是系统标题栏（浅色，深色主题下是一条白条），
    圆角、按钮配色也跟应用对不上，所以这里整个自绘。

    默认焦点落在「取消」：确认框大多用于删除、清空、关防护这类不可逆动作，
    回车走安全的那一边。
    """

    def __init__(self, parent=None, title="", text="", ok_text="",
                 cancel_text="", danger=False, informative="", kind=None,
                 default_ok=False):
        super().__init__(parent, title)
        self._danger = bool(danger)
        self._default_ok = bool(default_ok)
        self._kind = kind or (
            ConfirmGlyph.KIND_DANGER if danger else ConfirmGlyph.KIND_QUESTION
        )
        self._ok_text = ok_text or _("common.ok")
        self._cancel_text = cancel_text or _("common.cancel")
        self._title_text = title
        self._text = text
        self._informative = informative or ""

        # 标题栏挂应用名，内容区大标题才是「这个框在干什么」——
        # 两处写同一句话等于把同一件事说两遍。
        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(460)
        self.resize(500, 240)
        self.fit_to_content(500, 360, 210)
        self._build_ui()
        self._retranslate()

    def _build_ui(self):
        root = self.content_layout

        card = QFrame()
        # 用独立 objectName + QSS 定义，不要 setStyleSheet：
        # 父控件挂内联样式表后，子 QLabel 会脱离应用级 QSS（正文会变回默认灰）
        card.setObjectName("ConfirmCard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(2, 6, 2, 2)
        lay.setSpacing(14)
        # 顶部对齐：正文换行成三行时，图标不该悬在卡片正中
        lay.setAlignment(Qt.AlignTop)

        self.glyph = ConfirmGlyph(self._kind)
        lay.addWidget(self.glyph, 0, Qt.AlignTop)

        self.lbl_text = QLabel()
        # 主正文用 ConfirmText（正常前景色 13px），不是 HintText 的灰字：
        # 「确定删除吗」是要用户判断的那句话，不该读成脚注
        self.lbl_text.setObjectName("ConfirmText")
        self.lbl_text.setWordWrap(True)
        self.lbl_text.setMinimumWidth(360)
        # 垂直方向按 sizeHint 固定：滚动区在高度紧张时会把 QLabel 压扁，
        # 压扁后最后一行就被窗口下沿切掉了
        self.lbl_text.setSizePolicy(
            QSizePolicy.Preferred, QSizePolicy.Minimum
        )
        lay.addWidget(self.lbl_text, 1)
        root.addWidget(card)

        self.lbl_info = QLabel()
        self.lbl_info.setObjectName("DialogSubtitle")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setVisible(bool(self._informative))
        root.addWidget(self.lbl_info)

        root.addStretch(1)

        foot = self.footer_layout
        foot.addStretch(1)

        self.btn_cancel = QPushButton()
        self.btn_cancel.setMinimumWidth(96)
        # 默认焦点：危险动作落在「取消」，避免一条回车就把东西删了。
        # 少数场景（如执行失败的「跳过/停止」）需要默认走确认侧，由调用方指定。
        self.btn_cancel.setDefault(not self._default_ok)
        self.btn_cancel.clicked.connect(self.reject)
        foot.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton()
        self.btn_ok.setObjectName("DangerButton" if self._danger else "PrimaryButton")
        self.btn_ok.setCursor(Qt.PointingHandCursor)
        self.btn_ok.setMinimumWidth(96)
        self.btn_ok.setDefault(self._default_ok)
        self.btn_ok.clicked.connect(self.accept)
        foot.addWidget(self.btn_ok)

    def _retranslate(self):
        self.set_heading(self._title_text, "")
        self.lbl_text.setText(self._text)
        self.lbl_info.setText(self._informative)
        self.lbl_info.setVisible(bool(self._informative))
        self.btn_ok.setText(self._ok_text)
        self.btn_cancel.setText(self._cancel_text)

    def _fit_body_height(self):
        """按真实换行宽度锁定正文高度。

        QLabel(wordWrap=True).sizeHint() 只按单行算高度，滚动区照这个值定高
        就会把多行正文压扁 —— 表现是最后一行被窗口下沿切掉。这里用
        heightForWidth 拿到真实多行高度，写成 minimumHeight 顶住布局。
        """
        label = self.lbl_text
        width = label.width()
        if width <= 0:
            # 还没布局过：按窗口宽扣掉图标列 + 左右边距估一个可用宽度
            width = max(label.minimumWidth(), self.width() - 26 * 2 - 28 - 14)
        need = label.heightForWidth(width)
        if need > 0 and need != label.minimumHeight():
            label.setMinimumHeight(need)

    def showEvent(self, event):
        # 先按真实宽度定正文高度，父类才会算出够用的窗口高度
        self._fit_body_height()
        super().showEvent(event)
        self._fit_body_height()
        if self._auto_height is not None:
            self._apply_auto_height()

    @classmethod
    def ask(cls, parent, title, text, ok_text="", cancel_text="",
            danger=False, informative="", kind=None, default_ok=False):
        """弹确认框并返回 True / False。语义与 QMessageBox.question 的 Yes 判断一致。"""
        dlg = cls(parent, title, text, ok_text, cancel_text,
                  danger, informative, kind, default_ok)
        return dlg.exec() == QDialog.Accepted
