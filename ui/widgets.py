"""
通用 UI 控件（与业务无关，可复用）
"""

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QSize, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSpinBox,
    QApplication, QComboBox, QHBoxLayout, QLabel, QListWidget, QProxyStyle,
    QSizePolicy, QSlider, QStyle, QToolTip, QWidget,
)


class ElidedLabel(QLabel):
    """单行文字：宽度不够时显示省略号，完整内容放 tooltip。

    为什么需要它：QLabel 的 minimumSizeHint 等于整段文字的宽度，放进横向
    布局后宁可把整行撑宽、把右侧按钮挤出可视区，也不肯压缩自己。列表行
    因此出现过「说明一长，右边的应用/恢复按钮就被裁掉半截」的问题。

    做法：把最小宽度放宽到 0，并在 resize 时用 QFontMetrics.elidedText
    重新排版；文字颜色仍由样式表（QSS）控制，不做自绘。
    """

    def __init__(self, text="", parent=None, mode=Qt.ElideRight):
        super().__init__(parent)
        self._mode = mode
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    # ── 对外：setText 记全量，text() 返回当前实际显示（可能带省略号）──
    def setText(self, text):
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def fullText(self):
        return self._full_text

    def minimumSizeHint(self):
        fm = self.fontMetrics()
        return QSize(0, fm.height() + 2)

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full_text) + 4, fm.height() + 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self):
        fm = self.fontMetrics()
        avail = max(0, self.width() - 2)
        shown = fm.elidedText(self._full_text, self._mode, avail)
        # 直接调 QLabel.setText，避免回到本类的 setText 把省略结果当成全文
        if QLabel.text(self) != shown:
            QLabel.setText(self, shown)


class AutoHideLabel(QLabel):
    """没有文字时自动隐藏自己的一行。

    卡片底部常见的「莫名空白带」大多来自这种占位标签：内容是空的，但仍占
    一行高度和一份布局间距。让它在空文本时直接隐藏，卡片高度就贴合内容。
    """

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._sync_visibility(str(text or ""))
        QLabel.setText(self, str(text or ""))

    def setText(self, text):
        text = str(text or "")
        QLabel.setText(self, text)
        self._sync_visibility(text)

    def _sync_visibility(self, text):
        self.setVisible(bool(text.strip()))


class NoWheelComboBox(QComboBox):
    """
    未展开时滚轮不再切换选项，而是把事件交还给外层滚动容器。

    背景：Qt 的 QComboBox 默认会处理滚轮事件并切换选项。当下拉框位于
    滚动页面里时，用户想滚动页面、鼠标却正好停在下拉框上，选项就被
    意外改掉了——这在「选了电源计划却不知情」这类场景里是有害的。

    策略（只影响本控件自身，不装全局事件过滤器，不全局屏蔽滚轮）：
    - 弹出列表可见（已展开）→ 完全交给 Qt 默认行为，仍可用滚轮浏览选项。
    - 弹出列表不可见（未展开）→ 忽略该滚轮事件，使其冒泡到父级滚动区，
      页面照常滚动，选项保持不变。

    键盘操作、鼠标点击、焦点切换全部沿用 Qt 默认行为，不做任何拦截。
    """

    def wheelEvent(self, event):
        if self._popup_open():
            # 已展开：保留原生行为（滚轮浏览/选择选项）
            super().wheelEvent(event)
            return

        # 未展开：先忽略，再显式向上转发给能滚动的祖先。
        #
        # 为什么不能只 ignore：Qt 对「合成派发」的滚轮事件并不自动向父级冒泡
        # （已实测：sendEvent / notify 两种路径父级均收不到）。真实桌面会话里
        # 能生效是靠窗口系统的派发路径，属于无法在本仓库自动验证的行为。
        # 因此改为显式转发，让结果确定：一旦某个祖先接受了事件就立即停止，
        # 事件对象也随之变成 accepted，Qt 不会再重复派发一次（不会双倍滚动）。
        event.ignore()
        self._forward_to_scrollable_ancestor(event)

    def _forward_to_scrollable_ancestor(self, event, max_depth=32):
        """依次把滚轮事件交给各级祖先，直到有祖先接受它为止。"""
        from PySide6.QtWidgets import QApplication

        widget = self.parentWidget()
        depth = 0
        while widget is not None and depth < max_depth:
            QApplication.sendEvent(widget, event)
            if event.isAccepted():
                return
            widget = widget.parentWidget()
            depth += 1

    def _popup_open(self):
        """弹出列表是否可见。取不到时按未展开处理（保守，不改变选项）。"""
        try:
            view = self.view()
            return view is not None and view.isVisible()
        except Exception:
            return False


class InnerScrollList(QListWidget):
    """嵌在滚动页面里的列表：滚轮只滚列表自己，滚到头也不带动整页。

    背景：QListWidget 滚到顶/底之后会把滚轮事件 ignore 掉，Qt 于是把同一次
    滚轮交给父级 QScrollArea——用户想继续翻动作列表，结果整个页面向下窜一段。
    这里在默认处理之后强制 accept，事件不再向上冒泡。

    只影响本控件：页面里其它控件、页面的滚动条、列表自身的滚动逻辑都不变。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # 按像素滚：默认按行跳，一格滚轮直接跳一整行（24px+），长列表手感很硬
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # ★ 横向不参与最小宽度计算：列表行里字多，QListWidget 会把整行宽度
        #   当成最小宽度上报，把整张卡片顶到 636px，窗口必须 980 宽才不出现
        #   横向滚动条（125% 笔记本上等于逼用户开大窗）。这里改成忽略，
        #   行内文字由代理自己省略。
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def wheelEvent(self, event):
        # ★ accept 必须放在 super() 之后。先 accept 会让列表自己收不到滚动；
        #   放在后面才能在"还能滚"时正常滚、"滚到头"时把事件拦在这里。
        super().wheelEvent(event)
        event.accept()


class _WheelGuard(QObject):
    """滚轮别乱改值：下拉框 / 数字框 / 滑块只有**获得焦点**时才响应滚轮。

    ★ 真实事故：鼠标划过「触发时机」下拉框时滚一下，选项直接被改掉
      （档案从「程序启动时」变成别的），用户根本没点过它。
      Windows 上的标准做法是「点过它才轮到滚轮」，很多软件都栽在这。

    没焦点时把滚轮转给最近的滚动区，用户滚的是页面，不是控件值。
    """

    WATCHED = (QComboBox, QAbstractSpinBox, QSlider)

    def eventFilter(self, obj, event):
        try:
            if event.type() != QEvent.Wheel or not isinstance(obj, self.WATCHED):
                return False
            if obj.hasFocus():
                return False                       # 用户先点过它，滚轮就是调值
            area = obj.parentWidget()
            while area is not None and not isinstance(area, QAbstractScrollArea):
                area = area.parentWidget()
            if area is not None:
                bar = area.verticalScrollBar()
                if bar is not None and bar.maximum() > 0:
                    QApplication.sendEvent(bar, event)   # 滚页面，不改值
                    return True
            event.ignore()
            return True
        except Exception:                          # noqa: BLE001 - 拦截失败也别崩
            return False


def install_wheel_guard(app):
    """在 QApplication 上挂全局滚轮守卫（只需调用一次）。"""
    guard = _WheelGuard(app)
    app.installEventFilter(guard)
    app._wheel_guard = guard                       # 持有引用，别被 GC 掉
    return guard


class _InstantTip(QLabel):
    """自绘 tooltip：鼠标离开立刻消失，不经过 Qt 的超时机制。

    为什么不用 QToolTip：它显示后要等自己超时才收，鼠标离开图标时提示框
    常常还贴在旁边，看起来「甩不掉」。自己画一个 16x16 图标旁的提示，
    进/出完全由我们控制，还能保证不抢鼠标事件。
    """

    _instance = None
    MAX_WIDTH = 360

    def __init__(self):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setObjectName("InstantTip")
        self.setWordWrap(True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setContentsMargins(0, 0, 0, 0)
        # 滚轮 / 点击 / 切窗口时也立刻收掉，避免提示挂在界面上
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def eventFilter(self, obj, event):
        if self.isVisible() and event.type() in (
                QEvent.Wheel, QEvent.MouseButtonPress, QEvent.WindowDeactivate,
                QEvent.ApplicationDeactivate):
            self.hide()
        return False

    @classmethod
    def show_for(cls, anchor, text):
        if not text:
            return
        tip = cls._instance
        if tip is None:
            tip = cls._instance = cls()
        tip.setText(text)
        tip.adjustSize()
        width = min(tip.width(), cls.MAX_WIDTH)
        tip.setFixedWidth(width)
        tip.adjustSize()

        pos = anchor.mapToGlobal(anchor.rect().bottomLeft())
        pos.setY(pos.y() + 6)
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            if pos.x() + tip.width() > area.right() - 8:
                pos.setX(max(area.left() + 8, area.right() - 8 - tip.width()))
            if pos.y() + tip.height() > area.bottom() - 8:
                pos.setY(anchor.mapToGlobal(anchor.rect().topLeft()).y()
                         - tip.height() - 6)
        tip.move(pos)
        tip.show()
        tip.raise_()

    @classmethod
    def hide_now(cls):
        if cls._instance is not None:
            cls._instance.hide()


class InfoDot(QWidget):
    """圆圈里一个 i，鼠标停在上面才显示说明。

    自绘而不是用 QLabel + 圆角样式表：圆角在 125%/150% 缩放下会糊成一块，
    自绘的描边和字形在任何缩放比例下都清晰。尺寸固定 16，图标垂直居中。
    """

    SIZE = 16

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._hover = False
        self._text = text or ""
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.WhatsThisCursor)
        self.setAttribute(Qt.WA_Hover, True)
        # ★ 不设置原生 tooltip：设置了就会出现「系统提示 + 自绘提示」两个框。
        #   文案存在 _text 里，由 _InstantTip 独占显示。

    def tip_text(self):
        return self._text

    def set_tip(self, text):
        self._text = text or ""

    # ── 悬停变色 ──
    def enterEvent(self, event):
        self._hover = True
        self.update()
        _InstantTip.show_for(self, self._text)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        _InstantTip.hide_now()          # 立刻消失，不等超时
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        _InstantTip.hide_now()
        super().mousePressEvent(event)

    def hideEvent(self, event):
        _InstantTip.hide_now()
        super().hideEvent(event)

    def paintEvent(self, event):
        from ui import theme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        color = QColor(theme.ACCENT if self._hover else theme.TEXT_DIM)
        rect = QRectF(self.rect()).adjusted(0.8, 0.8, -0.8, -0.8)

        pen = QPen(color)
        pen.setWidthF(1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(rect)

        painter.setPen(color)
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(10)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignCenter, "i")
        painter.end()


class _FastTooltipStyle(QProxyStyle):
    """把 tooltip 的唤醒延迟压到 0：鼠标一停就出提示。

    Qt 默认 SH_ToolTip_WakeUpDelay 是 700ms，用户会觉得「放上去没反应，
    要等一下才弹」。这个值只能从 QStyle 层改，逐控件设置没用。
    """

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint in (QStyle.SH_ToolTip_WakeUpDelay, QStyle.SH_ToolTip_FallAsleepDelay):
            return 0
        return super().styleHint(hint, option, widget, returnData)


def install_fast_tooltips(app):
    """在 QApplication 上装「秒出」tooltip 的样式代理。

    自身可重复调用：当前样式已经是代理就直接返回；被别处换掉（测试里常见）
    就重新包一层，绝不层层套壳。
    """
    current = app.style()
    if isinstance(current, _FastTooltipStyle):
        return current
    proxy = _FastTooltipStyle(current)
    app.setStyle(proxy)
    app._fast_tooltip_style = proxy                   # 持有引用，别被 GC 掉
    return proxy

# ══════════════════════════════════════════════════════════
# 第 204 轮：胶囊分段控件 + iOS 式开关（参考 PureTune 设置页）
# ══════════════════════════════════════════════════════════
class _PillSegButton(QAbstractButton):
    """分段控件里的单段：整段药丸自绘（选中 = 强调色底 + ACCENT_ON 字）。"""

    MIN_W = 56

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self._hover = False
        self.setText(text)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        return QSize(max(self.MIN_W, fm.horizontalAdvance(self.text()) + 28), 26)

    def minimumSizeHint(self):
        return self.sizeHint()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        from ui import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        enabled = self.isEnabled()
        if self.isChecked():
            col = QColor(theme.ACCENT_HOVER if (self._hover and enabled) else theme.ACCENT)
            if not enabled:
                col.setAlpha(150)
            p.fillPath(path, col)
            text_col = QColor(theme.ACCENT_ON)
            font = p.font()
            font.setBold(True)
            p.setFont(font)
        else:
            if self._hover and enabled:
                bg = QColor(theme.BG_BTN_HOVER)
                p.fillPath(path, bg)
            text_col = QColor(theme.TEXT if (self._hover and enabled)
                              else (theme.TEXT_MUTED if enabled else theme.TEXT_DISABLED))
        p.setPen(QPen(text_col))
        p.drawText(self.rect(), Qt.AlignCenter, self.text())
        p.end()


class PillSegmented(QWidget):
    """胶囊分段控件：整体圆角轨道 + 选中段强调色药丸（无 1px 实线边框）。

    ``changed(value)`` 只在用户点击切到别的段时发出；外部用 ``set_selected``
    同步选中态。按钮可通过 ``button(value)`` 取出（兼容既有测试/重翻）。
    """

    changed = Signal(str)

    def __init__(self, items=None, selected=None, parent=None,
                 height=32, pad=3, spacing=2):
        super().__init__(parent)
        self.setObjectName("PillSegmented")
        self._pad = pad
        self._spacing = spacing
        self._height = height
        self._items = {}
        self._order = []
        self._selected = None
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(pad, pad, pad, pad)
        self._lay.setSpacing(spacing)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        for value, text in (items or []):
            self.add_item(value, text)
        if selected is not None:
            self.set_selected(selected)
        self.refresh_layout()

    def add_item(self, value, text):
        btn = _PillSegButton(text, self)
        btn.clicked.connect(lambda _c=False, v=value: self._on_clicked(v))
        self._lay.addWidget(btn)
        self._items[value] = btn
        self._order.append(value)
        return btn

    def _on_clicked(self, value):
        if self._selected == value:
            # 已选中再点：保持选中，不重复触发切换
            self.set_selected(value)
            return
        self.set_selected(value)
        self.changed.emit(value)

    def set_selected(self, value):
        self._selected = value
        for v, btn in self._items.items():
            btn.setChecked(v == value)
        self.update()

    def current(self):
        return self._selected

    def button(self, value):
        return self._items.get(value)

    def buttons(self):
        return dict(self._items)

    def refresh_layout(self):
        """文本变化（切语言）后重算每段宽度并固定整条轨道宽度。"""
        total = self._pad * 2 + self._spacing * max(0, len(self._order) - 1)
        for v in self._order:
            w = self._items[v].sizeHint().width()
            self._items[v].setFixedWidth(w)
            total += w
        self.setFixedWidth(total)

    def paintEvent(self, event):
        from ui import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect())
        # 轨道底色：比卡片深一档的灰（深色往 BG_APP 压，浅色往 BG_INPUT 压）
        track = QColor(theme._mix(theme.BG_APP, theme.BG_INPUT, 0.35))
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        p.end()


class ToggleSwitch(QAbstractButton):
    """iOS 式开关（文字在左、胶囊轨道 + 圆形滑块在右）。

    继承 QAbstractButton：保留 text / isChecked / setChecked / toggled /
    blockSignals 等既有 QCheckBox 用法，设置页可原位替换。
    """

    TRACK_W = 40
    TRACK_H = 22
    GAP = 10

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self._hover = False
        # 第 205 轮：compact 模式只画开关本体（体积仅 TRACK_W），文字由外部
        # 设置行标题承担；text()/toggled/setChecked 保持原样以兼容既有调用。
        self._compact = False
        self.setText(text)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set_compact(self, compact=True):
        self._compact = bool(compact)
        self.updateGeometry()
        self.update()

    def setText(self, text):
        super().setText(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        if getattr(self, "_compact", False):
            return QSize(self.TRACK_W, 26)
        fm = QFontMetrics(self.font())
        w = fm.horizontalAdvance(self.text()) + 4
        if self.text():
            w += self.GAP + self.TRACK_W
        return QSize(w, 26)

    def minimumSizeHint(self):
        return self.sizeHint()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        from ui import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        enabled = self.isEnabled()
        # 文字（compact 模式不画，文字在左侧设置行标题里）
        if self.text() and not getattr(self, "_compact", False):
            font = p.font()
            font.setPixelSize(theme.FS_SMALL)
            p.setFont(font)
            p.setPen(QPen(QColor(theme.TEXT if enabled else theme.TEXT_DISABLED)))
            tw = self.width() - self.TRACK_W - self.GAP
            p.drawText(QRectF(0, 0, tw, self.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, self.text())
        # 轨道
        x = self.width() - self.TRACK_W
        y = (self.height() - self.TRACK_H) / 2.0
        track = QRectF(x, y, self.TRACK_W, self.TRACK_H)
        tpath = QPainterPath()
        tpath.addRoundedRect(track, self.TRACK_H / 2.0, self.TRACK_H / 2.0)
        if self.isChecked():
            col = QColor(theme.ACCENT_HOVER if (self._hover and enabled) else theme.ACCENT)
        else:
            col = QColor(theme._mix(theme.BORDER, theme.TEXT, 0.18))
            if self._hover and enabled:
                col = QColor(theme._mix(theme.BORDER, theme.TEXT, 0.28))
        if not enabled:
            col.setAlpha(120)
        p.fillPath(tpath, col)
        # 圆形滑块
        d = self.TRACK_H - 6.0
        kx = (x + self.TRACK_W - 3.0 - d) if self.isChecked() else (x + 3.0)
        ky = y + 3.0
        knob = QColor(250, 248, 246)
        if not enabled:
            knob.setAlpha(190)
        p.setPen(Qt.NoPen)
        p.setBrush(knob)
        p.drawEllipse(QRectF(kx, ky, d, d))
        p.end()

