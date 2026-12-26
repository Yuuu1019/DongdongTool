"""页面骨架与通用布局组件。

统一三件事，解决"各页面各写一套边距"造成的参差：

1. **内容列居中且限宽**：窗口拉宽时内容不会被扯散；窄窗口时左右留白自动收窄。
2. **页头居中**：标题 + 副标题一律水平居中，层级和间距固定。
3. **操作行居中 / 表单列对齐**：按钮组用 `centered_row()`；表单用 `FormGrid`
   （标签列固定宽度、右对齐，输入控件左边缘对齐）。

所有页面都应使用 `PageShell`，不要在页面里再手写 `QVBoxLayout(self)` +
`setContentsMargins(32, 32, 32, 32)`。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QFrame,
    QScrollArea, QSizePolicy,
)

from ui.frost import CardFrame
from ui import theme


class PageShell(QWidget):
    """带滚动区的居中页面骨架。

    用法::

        shell = PageShell(self)
        shell.add_header("游戏优化", "副标题")
        shell.add_widget(some_card)

    文件拖入（如 ICC 滤镜页「拖 .icc 进窗口」）不在这里处理——
    由 MainWindow 拦截原生 WM_DROPFILES 统一接管，整窗任意位置都能接收，
    避免 Qt 拖放事件在 QScrollArea / 视口 / 堆叠窗口间被吞。
    """

    def __init__(self, parent=None, max_width=theme.MAX_CONTENT_WIDTH,
                 scrollable=True):
        super().__init__(parent)

        # ★ 传进来的 parent 通常是页面本身。页面没有布局时，这里自动补一个，
        #   否则 PageShell 只是一个"浮"在页面上的子控件，不会跟随页面缩放。
        if parent is not None and parent.layout() is None:
            host = QVBoxLayout(parent)
            host.setContentsMargins(0, 0, 0, 0)
            host.setSpacing(0)
            host.addWidget(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.scroll = None
        if scrollable:
            self.scroll = QScrollArea(self)
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.NoFrame)
            # 窄窗口（125% 笔记本）下内容可能比可视区宽。原来设成 AlwaysOff，
            # 超出的控件会被直接裁掉（删除按钮看不见也点不到）；改成按需出现，
            # 极端情况下至少能横向滚过去。
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            root.addWidget(self.scroll)

        holder = QWidget()
        holder.setObjectName("PageHolder")
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self.column = QWidget()
        self.column.setObjectName("PageColumn")
        self.column.setMaximumWidth(max_width)
        self.column.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        row.addStretch(1)
        row.addWidget(self.column, 100)
        row.addStretch(1)

        if self.scroll is not None:
            self.scroll.setWidget(holder)
        else:
            root.addWidget(holder, 1)

        #: 往这里加卡片
        self.layout = QVBoxLayout(self.column)
        self.layout.setContentsMargins(
            theme.PAGE_X, theme.PAGE_Y, theme.PAGE_X, theme.PAGE_Y
        )
        self.layout.setSpacing(theme.GAP)
        self.layout.setAlignment(Qt.AlignTop)

        self.header = None
        # 第 202 轮：响应式缩放 —— 以 960 为基准列宽，窗口变宽时按比例放大
        # 内容列（最多 1680）并同步放大内边距/字号；窄窗口保持原样不缩。
        self._base_width = int(max_width)
        self._scale = 1.0

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w = self.width()
        col = max(self._base_width, min(1680.0, w * 0.86))
        self._apply_scale(col / float(self._base_width))

    def _apply_scale(self, s):
        s = max(1.0, min(1.75, float(s)))
        if abs(s - self._scale) < 0.03:
            return
        self._scale = s
        col_w = int(round(self._base_width * s))
        self.column.setMaximumWidth(col_w)
        # 页面内边距 + 段间距按比例放大
        self.layout.setContentsMargins(
            int(round(theme.PAGE_X * s)), int(round(theme.PAGE_Y * s)),
            int(round(theme.PAGE_X * s)), int(round(theme.PAGE_Y * s)))
        self.layout.setSpacing(int(round(theme.GAP * s)))
        if self.header is not None and self.header.layout() is not None:
            hl = self.header.layout()
            hl.setContentsMargins(0, 0, 0, int(round(theme.GAP_S * s)))
            hl.setSpacing(max(theme.GAP_XS, int(round(theme.GAP_XS * s))))
        # 卡片内边距同步放大（记录首次基准，避免重复乘）
        for card in self.column.findChildren(CardFrame):
            lay = card.layout()
            if lay is None:
                continue
            base = card.property("_baseMargins")
            if base is None:
                m = lay.contentsMargins()
                base = (m.left(), m.top(), m.right(), m.bottom())
                card.setProperty("_baseMargins", base)
            lay.setContentsMargins(*[int(round(v * s)) for v in base])
            bsp = card.property("_baseSpacing")
            if bsp is None:
                bsp = lay.spacing()
                card.setProperty("_baseSpacing", bsp)
            if bsp and bsp > 0:
                lay.setSpacing(int(round(bsp * s)))
        # 字号：仅在放大档覆写，1.0 时清空内联样式走全局 QSS
        if s > 1.02:
            self.column.setStyleSheet(
                "QLabel#PageTitle { font-size: %dpx; }"
                "QLabel#PageSubtitle { font-size: %dpx; }"
                "QLabel#CardTitle { font-size: %dpx; }"
                "QLabel#CardSubHeading { font-size: %dpx; }"
                "QLabel#HintText { font-size: %dpx; }"
                "QLabel#ToolCardTitle { font-size: %dpx; }"
                "QLabel#ToolCardSubtitle { font-size: %dpx; }"
                % (int(round(theme.FS_TITLE * s)),
                   int(round(theme.FS_SMALL * s)),
                   int(round(theme.FS_CARD_TITLE * s)),
                   int(round(theme.FS_BODY * s)),
                   int(round(theme.FS_SMALL * s)),
                   int(round(theme.FS_CARD_TITLE * s)),
                   int(round(theme.FS_SMALL * s)))
            )
        else:
            self.column.setStyleSheet("")

    # ── 页头 ──
    def add_header(self, title, subtitle=""):
        """编辑式页头：左对齐标题 + 可选副标题（不带小标签）。"""
        wrap = QWidget()
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, 0, 0, theme.GAP_S)
        v.setSpacing(3)

        lbl_title = QLabel(title)
        lbl_title.setObjectName("PageTitle")
        lbl_title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        lbl_title.setWordWrap(True)
        v.addWidget(lbl_title)

        lbl_sub = None
        if subtitle:
            lbl_sub = QLabel(subtitle)
            lbl_sub.setObjectName("PageSubtitle")
            lbl_sub.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            lbl_sub.setWordWrap(True)
            v.addWidget(lbl_sub)

        self.layout.addWidget(wrap)
        self.header = wrap
        self.eyebrow_label = None
        self.title_label = lbl_title
        self.subtitle_label = lbl_sub
        return wrap

    # ── 内容 ──
    def add_widget(self, widget):
        self.layout.addWidget(widget)
        return widget

    def add_stretch(self, n=1):
        self.layout.addStretch(n)

    def scroll_to_top(self):
        self.scroll.verticalScrollBar().setValue(0)


class SectionCard(CardFrame):
    """标准卡片：统一圆角/内边距，可选居中标题与标题下的操作行。

    ``card.body`` 是一个 QVBoxLayout，往里塞内容即可。
    """

    def __init__(self, title="", subtitle="", parent=None):
        super().__init__(parent, panel_kind="card")
        self.setObjectName("Card")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            theme.CARD_PAD_X, theme.CARD_PAD_Y, theme.CARD_PAD_X, theme.CARD_PAD_Y
        )
        outer.setSpacing(theme.GAP_S)

        self._outer = outer
        self.title_label = None
        self.subtitle_label = None
        self.actions_layout = None

        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("CardTitle")
            self.title_label.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
            self.title_label.setWordWrap(True)
            outer.addWidget(self.title_label)

        if subtitle:
            self.subtitle_label = QLabel(subtitle)
            self.subtitle_label.setObjectName("HintText")
            self.subtitle_label.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.subtitle_label.setWordWrap(True)
            outer.addWidget(self.subtitle_label)

        #: 卡片内容
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(theme.GAP_S)
        outer.addLayout(self.body)

    def add_actions(self, *widgets, spacing=theme.GAP_S):
        """在卡片内加一行**居中**的操作按钮（标题下方 / 内容上方）。"""
        row = centered_row(*widgets, spacing=spacing)
        # 插到 body 之前
        idx = self._outer.indexOf(self.body)
        self._outer.insertLayout(max(idx, 0), row)
        self.actions_layout = row
        return row


def centered_row(*widgets, spacing=None):
    """一行水平居中的控件（左右各一个弹性空白）。"""
    row = QHBoxLayout()
    row.setSpacing(theme.GAP_S if spacing is None else spacing)
    row.setContentsMargins(0, 0, 0, 0)
    row.addStretch(1)
    for w in widgets:
        if isinstance(w, int):          # 传数字 = 额外间距
            row.addSpacing(w)
        elif w is None:
            row.addStretch(1)
        else:
            row.addWidget(w)
    row.addStretch(1)
    return row


class FormGrid(QGridLayout):
    """表单网格：标签列固定宽度、右对齐；控件列左对齐且纵向居中。

    标签长短不一时输入框仍对齐，不会出现"标签和输入框上下错位"。
    """

    def __init__(self, label_width=theme.LABEL_COL_W, spacing=None):
        super().__init__()
        self._row = 0
        self._label_width = label_width
        self.setHorizontalSpacing(12)
        self.setVerticalSpacing(theme.GAP_S if spacing is None else spacing)
        self.setColumnStretch(1, 1)

    def add_row(self, label, field, hint=None, expand=False):
        if label is None:
            self.addWidget(field, self._row, 0, 1, 2)
            self._row += 1
            return field

        lbl = QLabel(label)
        lbl.setObjectName("FormLabel")
        lbl.setFixedWidth(self._label_width)
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.addWidget(lbl, self._row, 0, Qt.AlignRight | Qt.AlignVCenter)
        if expand:
            # 输入框/组合行横向撑满，避免右侧留一大块空洞
            self.addWidget(field, self._row, 1)
        else:
            self.addWidget(field, self._row, 1, Qt.AlignLeft | Qt.AlignVCenter)
        self._row += 1

        if hint:
            h = QLabel(hint)
            h.setObjectName("HintText")
            h.setWordWrap(True)
            self.addWidget(h, self._row, 1, 1, 1)
            self._row += 1
        return field


def field_with_button(field, *buttons, spacing=None):
    """输入框 + 右侧按钮的组合行（浏览…/扫描…这类）。

    放进 `FormGrid.add_row(..., expand=True)` 后整行会撑满列宽，
    按钮宽度统一由 QSS 的 `#DialogAction` 控制，不会长短不一。
    """
    wrap = QWidget()
    h = QHBoxLayout(wrap)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(theme.GAP_S if spacing is None else spacing)
    h.addWidget(field, 1)
    for b in buttons:
        h.addWidget(b)
    return wrap


def hline():
    """1px 分隔线（卡片内分组用，比再加一层卡片轻）。"""
    line = QFrame()
    line.setObjectName("HLine")
    line.setFrameShape(QFrame.HLine)
    line.setFixedHeight(1)
    return line
