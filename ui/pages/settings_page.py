"""全局设置页：通知 / 开机自启动 / 界面语言（图标卡片式布局）

★ 第 81 轮：单卡行式被吐槽「标签在左、控件全甩到最右边，中间一大片空白」。
改成三张结构统一的紧凑设置卡：

    [图标徽章]  标题（CardTitle）
                说明小字（HintText）
                控件行（左对齐，跟说明文字同列，不甩右边）

图标 QPainter 手绘（铃铛 / 电源 / 地球），徽章底色 ACCENT_SOFT、
线条 ACCENT_TEXT——paintEvent 里实时读 ui.theme 模块常量，
换主题色后全局 QSS 重推触发重绘，颜色自动跟随，不需要额外监听。
"""

from PySide6.QtCore import QPointF, QRectF, Qt, QSize, QTimer
from ui.frost import CardFrame
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QBrush, QCursor, QLinearGradient
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QFrame,
    QPushButton, QComboBox, QApplication, QSizePolicy, QScrollArea,
)
from ui.widgets import PillSegmented, ToggleSwitch

from ui import theme as theme_mod
from ui.page_shell import PageShell
from ui.notify import notify_info, notify_warn
from core.config import Config
from core.logger import Logger
from core import autostart, elevate, glass
from core.i18n import (
    _, set_language, current_language, available_languages, register_listener,
)


class _ThemeCard(QFrame):
    """主题卡片（参考「偏好设置」的六主题卡）：渐变预览条 + 强调色点 + 名称 + 描述。

    整卡自绘（QPainterPath + Antialiasing）：圆角 14、极淡描边，选中态用该主题
    自己的强调色描边 + 外发光环，不用 QSS 边框避免浅色主题出现硬黑框。
    卡片文字走 QSS（#ThemeCardName / #ThemeCardSub），换主题自动跟着变。
    """

    CARD_W = 120   # 第 202 轮：悬浮侧栏后内容变窄，3 列卡片 132->120
    CARD_H = 88

    def __init__(self, tid, name_zh, accent, ambient, selected, on_pick):
        super().__init__()
        self.tid = tid
        self.name_zh = name_zh
        self.accent = accent
        self.ambient = ambient
        self.selected = selected
        self.on_pick = on_pick
        self._hover = False
        self.setObjectName("ThemeCard")
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFixedSize(self.CARD_W, self.CARD_H)
        self.setAttribute(Qt.WA_Hover, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(11, 44, 10, 8)
        lay.setSpacing(2)
        self._lbl = QLabel(name_zh)
        self._lbl.setObjectName("ThemeCardName")
        self._lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl)
        self._desc = QLabel("")
        self._desc.setObjectName("ThemeCardSub")
        self._desc.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._desc)
        self._sync_texts()

    def _sync_texts(self):
        self._desc.setText(_("theme.%s.desc" % self.tid))

    def retranslate(self):
        self._lbl.setText(_("theme." + self.tid))
        self._sync_texts()

    def set_selected(self, selected):
        if self.selected != selected:
            self.selected = bool(selected)
            self.update()

    def _refresh_style(self, glass_alpha=None):
        """兼容旧调用：现在样式由 paintEvent 自绘，直接重绘即可。"""
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.on_pick(self.tid)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        th = theme_mod
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        spec = th.THEMES[self.tid]
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 14.0
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)

        # 卡底：当前主题的卡片色（半透明让外壳渐变透一点）；无边框，靠底色差区分
        base = QColor(th.BG_CARD_HOVER)
        if spec["dark"]:
            base = QColor(th.BG_CARD)
        if self._hover and not self.selected:
            base = QColor(th.BG_CARD)
        base.setAlpha(238 if not self.selected else 248)
        p.fillPath(path, QBrush(base))

        # 预览条：该主题自己的三段渐变（左上→右下），圆角 8
        sw = QRectF(r.left() + 9, r.top() + 9, r.width() - 18, 26)
        sw_path = QPainterPath()
        sw_path.addRoundedRect(sw, 8.0, 8.0)
        g = QLinearGradient(sw.topLeft(), sw.bottomRight())
        g.setColorAt(0.0, QColor(spec["AMBIENT_START"]))
        g.setColorAt(0.5, QColor(spec["AMBIENT_MID"]))
        g.setColorAt(1.0, QColor(spec["AMBIENT_END"]))
        p.fillPath(sw_path, QBrush(g))
        # 预览条上的小强调色圆点（让用户一眼看到这套主题的强调色）
        dot = QColor(spec["ACCENT"])
        p.setPen(Qt.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(sw.left() + 12, sw.center().y()), 4.5, 4.5)
        # 预览条内的一小条"卡片"示意，呼应玻璃卡片语言
        mini = QRectF(sw.left() + 24, sw.top() + 6, sw.width() * 0.42, sw.height() - 12)
        mini_path = QPainterPath()
        mini_path.addRoundedRect(mini, 5.0, 5.0)
        mini_col = QColor(spec["BG_CARD"])
        mini_col.setAlpha(175)
        p.fillPath(mini_path, QBrush(mini_col))

        # 边框 / 选中环
        if self.selected:
            accent = QColor(spec["ACCENT"])
            glow = QColor(accent)
            glow.setAlpha(48)
            p.setPen(QPen(glow, 4.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setPen(QPen(accent, 1.8))
            p.drawPath(path)
            # 右上角选中勾（实心圆 + 对勾）
            cx, cy = r.right() - 15, r.top() + 15
            p.setPen(Qt.NoPen)
            p.setBrush(accent)
            p.drawEllipse(QPointF(cx, cy), 7.5, 7.5)
            pen = QPen(QColor(spec["ACCENT_ON"]), 1.7)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawPolyline([QPointF(cx - 3.2, cy + 0.2),
                            QPointF(cx - 0.8, cy + 2.6),
                            QPointF(cx + 3.2, cy - 2.2)])
        p.end()


class _ThemeSeparator(QWidget):
    """默认浅色/深色与六套风格主题之间的竖向渐变分隔线。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(1)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        h = max(1, self.height())
        c = QColor(theme_mod.BORDER)
        g = QLinearGradient(0.0, 0.0, 0.0, float(h))
        g.setColorAt(0.0, QColor(c.red(), c.green(), c.blue(), 0))
        g.setColorAt(0.18, QColor(c.red(), c.green(), c.blue(), 210))
        g.setColorAt(0.5, QColor(c.red(), c.green(), c.blue(), 255))
        g.setColorAt(0.82, QColor(c.red(), c.green(), c.blue(), 210))
        g.setColorAt(1.0, QColor(c.red(), c.green(), c.blue(), 0))
        p.fillRect(self.rect(), QBrush(g))
        p.end()


class _ThemeGrid(QWidget):
    """主题区容器：左侧默认两张竖排，右侧八套按可用宽度 4/3/2 列回流。"""

    def __init__(self, cards, parent=None):
        super().__init__(parent)
        self.setObjectName("ThemeGrid")
        self._cards = cards
        self._cols = 0
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 2, 0, 2)
        self._row.setSpacing(16)

        self._default_grid = QGridLayout()
        self._default_grid.setContentsMargins(0, 0, 0, 0)
        self._default_grid.setHorizontalSpacing(8)
        self._default_grid.setVerticalSpacing(10)
        self._default_host = QWidget(self)
        self._default_host.setLayout(self._default_grid)
        for row, tid in enumerate(theme_mod.DEFAULT_THEME_IDS):
            self._default_grid.addWidget(cards[tid], row, 0)
        self._row.addWidget(self._default_host, 0, Qt.AlignVCenter)
        self._row.addWidget(_ThemeSeparator())

        self._style_grid = QGridLayout()
        self._style_grid.setContentsMargins(0, 0, 0, 0)
        self._style_grid.setVerticalSpacing(10)
        self._row.addLayout(self._style_grid)
        self._row.addStretch(1)
        self._apply_cols(2)

    def _apply_cols(self, cols):
        if cols == self._cols:
            return
        self._cols = cols
        while self._style_grid.count():
            self._style_grid.takeAt(0)
        for idx, tid in enumerate(theme_mod.STYLE_THEME_ORDER):
            self._style_grid.addWidget(self._cards[tid], idx // cols, idx % cols)
        if cols >= 3:
            self._row.setSpacing(16)
            self._style_grid.setHorizontalSpacing(8)
        else:
            # 760 窄窗横向余量极小（全量测试/英文下只有 ~388px），收紧一点
            self._row.setSpacing(8)
            self._style_grid.setHorizontalSpacing(4)

    def _available_width(self):
        q = self.parentWidget()
        scroll = None
        while q is not None:
            if isinstance(q, QScrollArea):
                scroll = q
                break
            q = q.parentWidget()
        if scroll is not None:
            card = self.parentWidget()
            col = card.parentWidget() if card is not None else None
            if (col is not None and col.layout() is not None
                    and card.layout() is not None):
                m1 = col.layout().contentsMargins()
                m2 = card.layout().contentsMargins()
                return (scroll.viewport().width() - m1.left() - m1.right()
                        - m2.left() - m2.right())
        return self.width()

    def _sync_cols(self):
        avail = self._available_width()
        if avail >= 657:
            self._apply_cols(4)
        elif avail >= 529:
            self._apply_cols(3)
        else:
            self._apply_cols(2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_cols()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_cols()


class _Badge(QWidget):
    """36×36 圆角图标徽章：accent 软底 + accent 文字色线条。

    kind: "bell"（通知）/ "power"（启动）/ "palette"（主题）/ "globe"（语言）/ "shield"。
    图标按 18×18 单位、以徽章中心为原点手绘。
    """

    def __init__(self, kind):
        super().__init__()
        self._kind = kind
        self.setFixedSize(36, 36)

    def paintEvent(self, event):
        from ui import theme  # 运行时读取：换主题色后重绘即跟随
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # 徽章底：与卡片同圆角语言的小色块
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_SOFT))
        p.drawRoundedRect(QRectF(0.5, 0.5, 35, 35), 10, 10)

        p.translate(18, 18)
        pen = QPen(QColor(theme.ACCENT_TEXT), 1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        if self._kind == "bell":
            # 铃铛：上半圆穹顶 + 微外扩的底沿 + 下方铃锤
            p.drawArc(QRectF(-4.5, -4.5, 9, 9), 0, 180 * 16)
            p.drawLine(-6, 0, 6, 0)
            p.drawArc(QRectF(-2, 1.5, 4, 4), 180 * 16, 180 * 16)
        elif self._kind == "power":
            # 电源符号：顶部留缺口的圆环 + 竖线穿过缺口
            p.drawArc(QRectF(-5.5, -5.5, 11, 11), 300 * 16, 300 * 16)
            p.drawLine(0, -7.5, 0, -1.5)
        elif self._kind == "shield":
            # 盾牌 + 对勾：系统恢复
            path = QPainterPath()
            path.moveTo(0, -7.5)
            path.lineTo(6.2, -4.8)
            path.lineTo(6.2, 0.4)
            path.cubicTo(6.2, 4.2, 3.4, 6.4, 0, 7.6)
            path.cubicTo(-3.4, 6.4, -6.2, 4.2, -6.2, 0.4)
            path.lineTo(-6.2, -4.8)
            path.closeSubpath()
            p.drawPath(path)
            p.drawPolyline([QPointF(-2.6, 0.3), QPointF(-0.6, 2.3), QPointF(3.0, -1.7)])
        elif self._kind == "palette":
            # 调色盘：大圆弧 + 三个小色点（主题外观）
            p.drawArc(QRectF(-7, -6.5, 14, 13), 20 * 16, 250 * 16)
            p.setBrush(QColor(theme.ACCENT_TEXT))
            for dx, dy in ((-3.2, -2.4), (1.6, -3.6), (4.0, 0.4)):
                p.drawEllipse(QPointF(dx, dy), 1.3, 1.3)
        else:  # globe
            # 地球：外圆 + 赤道 + 经线椭圆
            p.drawEllipse(QRectF(-6.5, -6.5, 13, 13))
            p.drawLine(-6.5, 0, 6.5, 0)
            p.drawEllipse(QRectF(-2.8, -6.5, 5.6, 13))


class _SettingRow(QWidget):
    """PureTune 式「设置行」（第 205 轮）：左列标题（+可选副说明），右列控件，
    行与行之间一条两端淡出的极淡分隔线（QFrame#CardRule，DIVIDER 混色，不画实线）。

    title_key 为 None 时用 title_widget 当标题（如权限状态标签，文字由外部刷新）。
    """

    def __init__(self, title_key, desc_key, control, last=False, title_widget=None):
        super().__init__()
        self._title_key = title_key
        self._desc_key = desc_key
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        row = QHBoxLayout()
        row.setContentsMargins(0, 9, 0, 9)
        row.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(2)
        if title_widget is not None:
            self.title = title_widget
        else:
            self.title = QLabel(_(title_key))
            self.title.setObjectName("SettingRowTitle")
        self.title.setWordWrap(True)
        left.addWidget(self.title)
        self.desc = None
        if desc_key:
            self.desc = QLabel(_(desc_key))
            self.desc.setObjectName("HintText")
            self.desc.setWordWrap(True)
            left.addWidget(self.desc)
        row.addLayout(left, 1)
        self.control = control
        row.addWidget(control, 0, Qt.AlignVCenter)
        outer.addLayout(row)

        if not last:
            line = QFrame()
            line.setObjectName("CardRule")
            line.setFixedHeight(1)
            line.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            outer.addWidget(line)

    def retranslate(self):
        if self._title_key:
            self.title.setText(_(self._title_key))
        if self.desc is not None and self._desc_key:
            self.desc.setText(_(self._desc_key))


class SettingsPage(QWidget):
    def __init__(self):
        super().__init__()
        self._build_ui()
        self._load_config()
        # ★ 订阅语言切换：用户在全球设置里改语言后，本页立即重翻
        register_listener(self._on_language_changed)

    def _build_ui(self):
        shell = PageShell(self)
        shell.add_header(_("settings.title"), _("settings.subtitle"))
        layout = shell.layout
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        def _card(kind, title_key, desc_key, with_row=True):
            """统一卡片骨架（第 205 轮：左右内边距统一 20/18/20/16，内容不再缩进）。

            返回 (card, body 布局, 标题引用, 说明引用)。with_row=True 时 body 是
            QVBoxLayout，供逐行追加 _SettingRow；False 时返回 None（主题卡自建内容）。
            标题/说明建卡时就灌初始文字——_retranslate 只负责切语言后的重翻。
            """
            card = CardFrame()
            card.setObjectName("Card")
            v = QVBoxLayout(card)
            v.setContentsMargins(20, 18, 20, 16)
            v.setSpacing(8)

            top = QHBoxLayout()
            top.setSpacing(12)
            tcol = QVBoxLayout()
            tcol.setSpacing(3)
            lbl_t = QLabel(_(title_key))
            lbl_t.setObjectName("CardTitle")
            lbl_d = QLabel(_(desc_key))
            lbl_d.setObjectName("HintText")
            lbl_d.setWordWrap(True)
            tcol.addWidget(lbl_t)
            tcol.addWidget(lbl_d)
            top.addWidget(_Badge(kind), 0, Qt.AlignVCenter)
            top.addLayout(tcol, 1)
            v.addLayout(top)

            body = None
            if with_row:
                body = QVBoxLayout()
                body.setContentsMargins(0, 2, 0, 0)
                body.setSpacing(0)
                v.addLayout(body)
            return card, body, lbl_t, lbl_d

        # ── 卡 1：主题外观 + 玻璃效果强度（第 206 轮：置顶为第一张卡） ──
        # 参考偏好设置：六张主题卡 2×3 + 下方「玻璃效果」分段三档。
        theme_card, _unused_row, self._lbl_theme, self._lbl_theme_desc = _card(
            "palette", "settings.theme", "settings.theme.hint", with_row=False)
        vtheme = theme_card.layout()
        self._theme_cards = {}
        saved_theme = str(Config.get("theme", theme_mod.DEFAULT_THEME) or theme_mod.DEFAULT_THEME)
        if saved_theme not in theme_mod.THEMES:
            saved_theme = theme_mod.DEFAULT_THEME

        def _make_theme_card(tid):
            spec = theme_mod.THEMES[tid]
            ambient = (spec["AMBIENT_START"], spec["AMBIENT_MID"], spec["AMBIENT_END"])
            card = _ThemeCard(tid, spec["name_zh"], spec["ACCENT"], ambient,
                              tid == saved_theme, self._on_theme_picked)
            self._theme_cards[tid] = card
            return card

        for tid in theme_mod.THEME_ORDER:
            _make_theme_card(tid)
        # 左列：默认浅色 / 默认深色竖排；竖线；右侧六套（窄窗自动 2 列）
        grid_host = _ThemeGrid(self._theme_cards)
        vtheme.addWidget(grid_host)

        # 玻璃效果强度：分段三档按钮（关 / 标准 / 强）
        vtheme.addSpacing(4)
        glass_title = QLabel(_("settings.glass"))
        glass_title.setObjectName("CardSubHeading")
        glass_title.setContentsMargins(0, 0, 0, 0)
        self._lbl_glass = glass_title
        vtheme.addWidget(glass_title)

        # 第 204 轮：玻璃强度改 PureTune 风格胶囊分段控件（整体轨道 + 选中药丸）
        glass_host = QWidget()
        glass_host.setObjectName("GlassRow")
        glass_row = QHBoxLayout(glass_host)
        glass_row.setContentsMargins(0, 0, 0, 0)
        glass_row.setSpacing(8)
        self._glass_btns = {}
        saved_glass = str(Config.get("glass_level", glass.DEFAULT_LEVEL) or glass.DEFAULT_LEVEL)
        if saved_glass not in glass.LEVELS:
            saved_glass = glass.DEFAULT_LEVEL
        self._glass_seg = PillSegmented(
            [(lv, _("settings.glass." + lv)) for lv in glass.LEVELS],
            selected=saved_glass,
        )
        for level in glass.LEVELS:
            btn = self._glass_seg.button(level)
            btn.setObjectName("GlassSeg")
            btn.clicked.connect(lambda _c=False, lv=level: self._on_glass_picked(lv))
            self._glass_btns[level] = btn
        glass_row.addWidget(self._glass_seg)
        glass_row.addStretch(1)
        vtheme.addWidget(glass_host)

        self._lbl_glass_hint = QLabel(_("settings.glass.hint"))
        self._lbl_glass_hint.setObjectName("HintText")
        self._lbl_glass_hint.setContentsMargins(0, 0, 0, 0)
        self._lbl_glass_hint.setWordWrap(True)
        vtheme.addWidget(self._lbl_glass_hint)

        layout.addWidget(theme_card)

        # ── 卡 2：通知设置（第 205 轮：每项一行，左标题右开关，行间极淡分隔线） ──
        card1, body1, self._lbl_notify, self._lbl_notify_desc = _card(
            "bell", "settings.notifications", "settings.notifications.hint")
        self.cb_each = ToggleSwitch(_("settings.notify_each"))
        self.cb_each.set_compact(True)
        self.cb_each.setToolTip(_("settings.notifications.hint"))
        self.cb_complete = ToggleSwitch(_("settings.notify_complete"))
        self.cb_complete.set_compact(True)
        self.cb_complete.setToolTip(_("settings.notifications.hint"))
        self._row_notify_each = _SettingRow(
            "settings.notify_each", None, self.cb_each)
        self._row_notify_complete = _SettingRow(
            "settings.notify_complete", None, self.cb_complete, last=True)
        body1.addWidget(self._row_notify_each)
        body1.addWidget(self._row_notify_complete)
        self._setting_rows = [self._row_notify_each, self._row_notify_complete]
        layout.addWidget(card1)

        # ── 卡 3：启动（第 205 轮：四行设置行） ──
        # ★ 第 76 轮：这两个是「勾了就该走」的开关，勾选立即生效，
        #   不等保存按钮 —— 否则用户勾了自启但没点保存，会以为设置生效了。
        card2, body2, self._lbl_boot, self._lbl_boot_desc = _card(
            "power", "settings.boot", "settings.boot.hint")
        self.cb_autostart = ToggleSwitch(_("settings.autostart"))
        self.cb_autostart.set_compact(True)
        self.cb_autostart.setToolTip(_("settings.autostart_tip"))
        self.cb_autostart.toggled.connect(self._on_autostart_toggled)
        self.cb_auto_monitor = ToggleSwitch(_("settings.auto_monitor"))
        self.cb_auto_monitor.set_compact(True)
        self.cb_auto_monitor.setToolTip(_("settings.auto_monitor_tip"))
        self.cb_auto_monitor.toggled.connect(self._on_auto_monitor_toggled)
        self.cb_always_admin = ToggleSwitch(_("settings.always_admin"))
        self.cb_always_admin.set_compact(True)
        self.cb_always_admin.setToolTip(_("settings.always_admin_tip"))
        self.cb_always_admin.toggled.connect(self._on_always_admin_toggled)

        # 当前权限 + 一键提权重启：用户「明明以管理员启动却没权限」时，
        # 至少能在界面上看到真实状态，而不是靠猜
        self._lbl_priv = QLabel()
        self._lbl_priv.setObjectName("HintText")
        self._btn_elevate = QPushButton(_("settings.relaunch_admin"))
        self._btn_elevate.setMinimumWidth(120)
        self._btn_elevate.setCursor(Qt.PointingHandCursor)
        self._btn_elevate.setToolTip(_("settings.relaunch_admin_tip"))
        self._btn_elevate.clicked.connect(self._on_relaunch_admin)
        self._row_autostart = _SettingRow(
            "settings.autostart", "settings.autostart_desc", self.cb_autostart)
        self._row_auto_monitor = _SettingRow(
            "settings.auto_monitor", "settings.auto_monitor_desc", self.cb_auto_monitor)
        self._row_always_admin = _SettingRow(
            "settings.always_admin", "settings.always_admin_desc", self.cb_always_admin)
        # 权限行：左侧标题就是 _lbl_priv（文字由 _refresh_privilege 刷新），
        # 右侧「以管理员重启」按钮；管理员身份下按钮隐藏，行仍在。
        self._row_privilege = _SettingRow(
            None, None, self._btn_elevate, last=True, title_widget=self._lbl_priv)
        for r in (self._row_autostart, self._row_auto_monitor,
                  self._row_always_admin, self._row_privilege):
            body2.addWidget(r)
            self._setting_rows.append(r)
        layout.addWidget(card2)

        # ── 卡 4：界面语言 ──
        # ★ 语言是全局偏好：下拉即切即存（见 _on_language_picked）；
        #   「保存设置」只负责通知/监控开关那组需要显式保存的项。
        card3, row3, self._lbl_lang, self._lbl_lang_desc = _card(
            "globe", "settings.language", "settings.language.hint", with_row=False)
        lang_host = QWidget()
        lang_row = QHBoxLayout(lang_host)
        lang_row.setContentsMargins(0, 6, 0, 0)
        lang_row.setSpacing(10)
        self.lang_combo = QComboBox()
        self.lang_combo.setMinimumWidth(200)
        for code, name in available_languages().items():
            self.lang_combo.addItem(f"{name} ({code})", code)
        idx = self.lang_combo.findData(current_language())
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)
        self.lang_combo.currentIndexChanged.connect(self._on_language_picked)
        self.lang_combo.setToolTip(_("settings.language.hint"))
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch(1)
        btn_save = QPushButton(_("settings.save"))
        btn_save.setObjectName("PrimaryButton")
        btn_save.setMinimumWidth(140)
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.clicked.connect(self._on_save)
        self._btn_save = btn_save
        lang_row.addWidget(btn_save)
        card3.layout().addWidget(lang_host)
        layout.addWidget(card3)

        # ── 卡 4：系统恢复 ──
        # ★ 用户嫌「每次开软件都弹恢复提示」碍眼：开关放这里，
        #   勾掉后启动不再弹；「立即检查」给一个手动入口，快照不会丢。
        card4, body4, self._lbl_recovery, self._lbl_recovery_desc = _card(
            "shield", "settings.recovery", "settings.recovery.hint")
        self.cb_restore_prompt = ToggleSwitch(_("settings.restore_prompt"))
        self.cb_restore_prompt.set_compact(True)
        self.cb_restore_prompt.setToolTip(_("settings.restore_prompt_tip"))
        self.cb_restore_prompt.toggled.connect(self._on_restore_prompt_toggled)
        self._btn_check_restore = QPushButton(_("settings.check_now"))
        self._btn_check_restore.setMinimumWidth(120)
        self._btn_check_restore.setCursor(Qt.PointingHandCursor)
        self._btn_check_restore.clicked.connect(self._on_check_restore)
        restore_host = QWidget()
        restore_row = QHBoxLayout(restore_host)
        restore_row.setContentsMargins(0, 0, 0, 0)
        restore_row.setSpacing(10)
        restore_row.addWidget(self.cb_restore_prompt)
        restore_row.addWidget(self._btn_check_restore)
        self._row_restore = _SettingRow(
            "settings.restore_prompt", "settings.restore_prompt_desc",
            restore_host, last=True)
        body4.addWidget(self._row_restore)
        self._setting_rows.append(self._row_restore)
        layout.addWidget(card4)

        # 内容三张卡，紧跟页头（剩余空间全部留底部，卡片不上不下飘着）
        layout.addSpacing(4)
        layout.addStretch(1)

    def _load_config(self):
        # 自启动状态以注册表为准（用户可能在任务管理器里关过）
        self.cb_autostart.blockSignals(True)
        self.cb_autostart.setChecked(autostart.is_enabled())
        self.cb_autostart.blockSignals(False)
        self.cb_auto_monitor.blockSignals(True)
        self.cb_auto_monitor.setChecked(bool(Config.get("auto_start_monitor", False)))
        self.cb_auto_monitor.blockSignals(False)
        self.cb_always_admin.blockSignals(True)
        self.cb_always_admin.setChecked(bool(Config.get("always_admin", True)))
        self.cb_always_admin.blockSignals(False)

        self.cb_each.setChecked(Config.get("notify_each_action", True))
        self.cb_complete.setChecked(Config.get("notify_on_complete", True))
        self.cb_restore_prompt.blockSignals(True)
        self.cb_restore_prompt.setChecked(bool(Config.get("restore_prompt", True)))
        self.cb_restore_prompt.blockSignals(False)
        self._refresh_privilege()
        # 启动时同步一次下拉框到已保存语言（main 已在启动早期 set_language）
        idx = self.lang_combo.findData(current_language())
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)

    def _on_always_admin_toggled(self, checked):
        """下次启动是否自动申请管理员（计划任务自启不受此开关影响）。"""
        Config.set("always_admin", bool(checked))
        Config.save()
        Logger.info(f"总是以管理员启动：{'开' if checked else '关'}（下次启动生效）")

    def _on_autostart_toggled(self, checked):
        """开机自启动：立即写/删 HKCU 启动项，失败就把勾选回滚。"""
        ok, msg = autostart.sync(checked)
        if not ok:
            self.cb_autostart.blockSignals(True)
            self.cb_autostart.setChecked(not checked)
            self.cb_autostart.blockSignals(False)
            Logger.error(f"开机自启动设置失败：{msg}")
            notify_warn(_("settings.autostart_fail"), msg)
            return
        Config.set("autostart", bool(checked))
        Config.save()
        Logger.info(f"开机自启动：{'开启' if checked else '关闭'}（{msg}）")
        notify_info(_("settings.boot"),
                    _("settings.autostart_on") if checked
                    else _("settings.autostart_off"))

    def _on_auto_monitor_toggled(self, checked):
        """启动后自动启用监控：只存配置，程序下次启动时生效。"""
        Config.set("auto_start_monitor", bool(checked))
        Config.save()
        Logger.info(f"启动后自动启用监控：{'开启' if checked else '关闭'}")

    def _refresh_privilege(self):
        """刷新「当前权限」显示：管理员就不显示提权按钮。"""
        admin = elevate.is_admin()
        self._lbl_priv.setText(
            _("settings.privilege_admin") if admin else _("settings.privilege_user")
        )
        self._btn_elevate.setVisible(not admin)

    def _on_relaunch_admin(self):
        """以管理员身份重启：UAC 通过就退出当前进程，取消就如实提示。"""
        if elevate.relaunch_as_admin():
            Logger.info("用户请求以管理员身份重启")
            QApplication.quit()
        else:
            notify_warn(_("settings.relaunch_admin"),
                        _("settings.relaunch_admin_failed"))

    def _on_restore_prompt_toggled(self, checked):
        """启动恢复提示开关：只存配置，下次启动生效（与恢复对话框里的勾选同键）。"""
        Config.set("restore_prompt", bool(checked))
        Config.save()
        Logger.info(f"启动恢复提示：{'开启' if checked else '关闭'}")

    def _on_check_restore(self):
        """手动检查待恢复项：有就打开恢复对话框，没有就提示一句。"""
        from core.snapshot import SnapshotStore
        if not SnapshotStore.has_pending():
            notify_info(_("settings.recovery"), _("settings.recovery_none"))
            return
        from ui.dialogs.recovery_dialog import RecoveryDialog
        dlg = RecoveryDialog(self.window())
        dlg.exec()
        fails = [msg for _name, ok, msg in (dlg.results or []) if not ok]
        if fails:
            notify_warn(_("settings.recovery"), "\n".join(fails))

    # ── 第 202 轮：主题/玻璃切换加载遮罩 ──
    def resizeEvent(self, event):
        super().resizeEvent(event)
        ov = getattr(self, "_busy_overlay", None)
        if ov is not None and ov.isVisible():
            ov._fit()

    def _ensure_busy_overlay(self):
        """懒建覆盖在设置页上的加载遮罩（半透明主题底 + spinner + 文字）。"""
        ov = getattr(self, "_busy_overlay", None)
        if ov is None:
            from ui.spinner import BusyOverlay
            ov = BusyOverlay(self, _("theme.switching"))
            self._busy_overlay = ov
            self._busy_tid = None
            self._busy_level = None
        return ov

    def _begin_switch(self, kind, value):
        """先画遮罩、禁用卡片/档位按钮，30ms 后执行真正的切换（让 spinner 先上屏）。"""
        ov = self._ensure_busy_overlay()
        ov._fit()
        ov.start()
        self._set_switch_enabled(False)
        if kind == "theme":
            self._busy_tid = value
            QTimer.singleShot(30, self._finish_theme_switch)
        else:
            self._busy_level = value
            QTimer.singleShot(30, self._finish_glass_switch)

    def _set_switch_enabled(self, enabled):
        for card in getattr(self, "_theme_cards", {}).values():
            card.setEnabled(enabled)
        for btn in getattr(self, "_glass_btns", {}).values():
            btn.setEnabled(enabled)

    def _end_switch(self):
        ov = getattr(self, "_busy_overlay", None)
        if ov is not None:
            ov.stop()
        self._set_switch_enabled(True)
        self._busy_tid = None
        self._busy_level = None

    def _finish_theme_switch(self):
        tid = getattr(self, "_busy_tid", None)
        try:
            if tid in theme_mod.THEMES:
                theme_mod.apply_theme_to_app(tid)  # 全站 QSS + 令牌 + 动态样式 + 重绘
                Config.set("theme", tid)
                # 主题自带强调色：清掉侧栏色板写入的旧 accent，避免下次启动用旧色盖住主题
                Config.set("accent", "")
                QTimer.singleShot(0, self._save_theme_deferred)
                for c_id, c in self._theme_cards.items():
                    c.set_selected(c_id == tid)
                Logger.info("主题切换: %s" % tid)
        finally:
            self._end_switch()

    def _finish_glass_switch(self):
        level = getattr(self, "_busy_level", None)
        try:
            if level in glass.LEVELS:
                Config.set("glass_level", level)
                QTimer.singleShot(0, self._save_theme_deferred)
                for lv, btn in self._glass_btns.items():
                    btn.setChecked(lv == level)
                theme_mod.apply_glass_to_app(level)
                Logger.info("玻璃档位切换: %s" % level)
        finally:
            self._end_switch()

    def _on_theme_picked(self, tid):
        """点主题卡：先上加载遮罩（防连点），30ms 后整体切换。"""
        if tid not in theme_mod.THEMES:
            return
        if getattr(self, "_busy_overlay", None) is not None and self._busy_overlay.isVisible():
            return  # 切换中，忽略连点
        self._begin_switch("theme", tid)

    def _save_theme_deferred(self):
        try:
            # ★ 落盘失败必须让用户看见：之前只在日志里记一笔，用户看着主题换了、
            #   重启却又变回去，完全不知道是没存上（别人机器上最容易踩的分类）。
            if not Config.save():
                notify_warn(_("settings.save_fail.title"), _("settings.save_fail"))
        except Exception as exc:  # noqa: BLE001
            Logger.warn("主题配置落盘失败: %s" % exc)
            notify_warn(_("settings.save_fail.title"), _("settings.save_fail"))

    def _on_glass_picked(self, level):
        """点玻璃档位：先上加载遮罩（防连点），30ms 后落 Config + 重推 QSS + 重绘。"""
        if level not in glass.LEVELS:
            return
        if getattr(self, "_busy_overlay", None) is not None and self._busy_overlay.isVisible():
            return
        self._begin_switch("glass", level)

    def _on_language_picked(self, index):
        code = self.lang_combo.itemData(index)
        if not code:
            return
        # ★ 语言是全局偏好：切换即持久化，不要求用户点「保存设置」
        if set_language(code):
            Config.set("language", code)
            Config.save()

    def _on_language_changed(self, code=None):
        # 下拉框同步到新语言（避免与用户操作互搏）
        idx = self.lang_combo.findData(current_language())
        if idx >= 0:
            self.lang_combo.blockSignals(True)
            self.lang_combo.setCurrentIndex(idx)
            self.lang_combo.blockSignals(False)
        self._retranslate()

    def _retranslate(self):
        """语言切换后刷新本页所有静态文字（已打开页面即时更新）。"""
        if self._title_label is not None:
            self._title_label.setText(_("settings.title"))
        if self._subtitle_label is not None:
            self._subtitle_label.setText(_("settings.subtitle"))
        self._lbl_notify.setText(_("settings.notifications"))
        self._lbl_notify_desc.setText(_("settings.notifications.hint"))
        self._lbl_boot.setText(_("settings.boot"))
        self._lbl_boot_desc.setText(_("settings.boot.hint"))
        self._lbl_theme.setText(_("settings.theme"))
        self._lbl_theme_desc.setText(_("settings.theme.hint"))
        self._lbl_glass.setText(_("settings.glass"))
        self._lbl_glass_hint.setText(_("settings.glass.hint"))
        for level in glass.LEVELS:
            self._glass_btns[level].setText(_("settings.glass." + level))
        self._glass_seg.refresh_layout()
        for tid, card in self._theme_cards.items():
            card.retranslate()
        ov = getattr(self, "_busy_overlay", None)
        if ov is not None:
            ov.setText(_("theme.switching"))
        self._lbl_lang.setText(_("settings.language"))
        self._lbl_lang_desc.setText(_("settings.language.hint"))
        self._lbl_recovery.setText(_("settings.recovery"))
        self._lbl_recovery_desc.setText(_("settings.recovery.hint"))
        self.cb_restore_prompt.setText(_("settings.restore_prompt"))
        self.cb_restore_prompt.setToolTip(_("settings.restore_prompt_tip"))
        self._btn_check_restore.setText(_("settings.check_now"))
        self.cb_each.setText(_("settings.notify_each"))
        self.cb_each.setToolTip(_("settings.notifications.hint"))
        self.cb_complete.setText(_("settings.notify_complete"))
        self.cb_complete.setToolTip(_("settings.notifications.hint"))
        self.cb_autostart.setText(_("settings.autostart"))
        self.cb_autostart.setToolTip(_("settings.autostart_tip"))
        self.cb_auto_monitor.setText(_("settings.auto_monitor"))
        self.cb_auto_monitor.setToolTip(_("settings.auto_monitor_tip"))
        self.cb_always_admin.setText(_("settings.always_admin"))
        self.cb_always_admin.setToolTip(_("settings.always_admin_tip"))
        self._btn_elevate.setText(_("settings.relaunch_admin"))
        self._btn_elevate.setToolTip(_("settings.relaunch_admin_tip"))
        for r in getattr(self, "_setting_rows", []):
            r.retranslate()
        self._refresh_privilege()
        self.lang_combo.setToolTip(_("settings.language.hint"))
        self._btn_save.setText(_("settings.save"))

    def _on_save(self):
        Config.set("notify_each_action", self.cb_each.isChecked())
        Config.set("notify_on_complete", self.cb_complete.isChecked())
        Config.set("language", current_language())
        Config.save()

        Logger.info("全局设置已保存")
        notify_info(_("settings.title"), _("settings.saved"))
