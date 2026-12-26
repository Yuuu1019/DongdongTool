"""程序内轻提示（toast）。

两种定位模式：
  - 默认（corner=False）：锚定到「当前板块页面」正中心（MainWindow.content
    .currentWidget() 的屏幕几何），找不到页面再退回主窗口、再退回屏幕可用区。
    带缩放弹出动效，用于用户在页面上点按钮产生的即时反馈（删除成功等）。
    同一时刻只保留一条（新提示替换旧提示），绝不向上堆叠成一列。
  - 右下角（corner=True）：固定在屏幕右下角堆叠，简单淡入淡出，不依赖主窗口
    是否可见。用于所有「不在当前页面上发生」的后台事件——关闭窗口 /
    最小化到托盘、监控检测到程序启动、动作执行汇总、每个动作完成提醒。
    core.notifier.Notifier 默认就是这一档。主窗口可能被 hide()，若还去锚定
    主窗口会定位失败（历史 bug：跑到左上角）。

视觉（Apple HIG / Material 3 / Fluent 思路）：
  - 不透明深色圆角卡片 + 细高光描边 + 柔和投影。刻意不用窗口级亚克力：
    亚克力填满整个窗口矩形，圆角外侧四个角会在亮背景上发白。
  - 矢量图标：QPainter 预渲染到 QPixmap（对勾/叉/感叹/信息），跨平台一致。
  - 字体层次；带轻微缩放的弹出淡入 / 收缩淡出。

窗口机制沿用旧版已验证可渲染的 Qt.Tool + Frameless + WA_TranslucentBackground +
子 QFrame 样式表，不碰真机渲染不出来的自定义顶层 paintEvent。
接口：Toast(title, message, duration=5000, icon="✓", corner=False)，构造期自动 show()。
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QGraphicsDropShadowEffect, QApplication,
)
from PySide6.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve, QPointF, QLineF, QRect,
    QRectF, Signal,
)
from PySide6.QtGui import (
    QColor, QPainter, QPen, QPixmap,
)
from ui import theme


# 语义配色：icon 字符 -> (主题语义 token 名, 矢量类型)
# 颜色在 Toast 构造时按当前主题现取：徽章低透明彩色底 + 可读的符号色。
_ICON_TOKENS = {
    "✓": ("OK", "check"),
    "⚠": ("WARN", "warn"),
    "✕": ("DANGER", "cross"),
    "ℹ": ("ACCENT", "info"),
}
_DEFAULT_TOKEN = ("ACCENT", "info")


# 右下角堆叠参数
CORNER_GAP = 10          # 相邻两张「可见卡片」之间的空隙（px）
CORNER_MARGIN = 20       # 卡片距屏幕右下角
CORNER_SHADOW_PAD = 18   # 窗口四周留给投影的透明区，与 _build_ui 的 outer margin 一致
CORNER_MAX = 5           # 同屏最多几条，超出的关掉最老的，避免堆到屏幕顶上


class _CloseButton(QWidget):
    """自绘的 ×，不依赖字体。

    ★ 实测：用 QPushButton("✕") 在部分机器上找不到该字形，渲染成一坨灰圆角块
      （用户截图就是这个）。这里用 QPainter 画两条线，任何字体环境都一样。
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(20, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self._hover = False

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def click(self):
        """测试用：等价于点一下。"""
        self.clicked.emit()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.rgba(theme.TEXT, 34)))
            p.drawEllipse(QRectF(0.5, 0.5, 19, 19))

        color = QColor(theme.TEXT if self._hover else theme.TEXT_MUTED)
        pen = QPen(color)
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(6.5, 6.5), QPointF(13.5, 13.5))
        p.drawLine(QPointF(13.5, 6.5), QPointF(6.5, 13.5))
        p.end()


class Toast(QWidget):
    _active = []  # 活跃 toast（居中模式保持单例；右下角模式可多条）

    def __init__(self, title, message, duration=5000, icon="✓", corner=False):
        super().__init__(None)

        # ★ Qt.Tool：不显示在任务栏、不阻塞主进程退出；配合 Frameless + StayOnTop
        # 构成程序内浮层。这套标志组合是旧版右下角浮窗实测可正常渲染的，
        # 不能用 Qt.Window 类型 + 自定义 paintEvent（真机 Windows 渲染不出来）。
        self.setWindowFlags(
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)

        self._duration = duration
        self._corner = corner
        token, kind = _ICON_TOKENS.get(icon, _DEFAULT_TOKEN)
        fg = getattr(theme, token)
        badge_bg = theme.rgba(fg, 46)
        glyph_color = QColor(theme.pick_on_color(fg))
        self._build_ui(title, message, badge_bg, kind, glyph_color)

        # 居中模式单例：同一时刻只保留一条板块内提示，新提示替换旧的，
        # 避免多条同时触发时向上堆叠成一列（视觉很脏）。右下角模式不参与单例。
        if not corner:
            for old in list(Toast._active):
                if old is self or getattr(old, "_corner", False):
                    continue
                try:
                    if old.isVisible():
                        old._close_immediate()
                except RuntimeError:
                    pass  # 已销毁的残留，跳过

        # ★ 先 adjustSize 再定位，最后 show（不在构造期调用 processEvents，
        # 否则嵌套事件循环会吞掉应用退出标志，导致 quit() 失效）。
        self.setWindowOpacity(0.0)  # 入场前透明，避免闪现
        self.adjustSize()
        if corner:
            self._place_corner()
        else:
            self._place_center()
        self.show()

        # 入场动画延迟到窗口已 realize 后启动（singleShot(0)），否则 opacity 动画
        # 在 showEvent 内启动会卡在 0.0（Windows 下 = 完全透明看不见）。
        if corner:
            QTimer.singleShot(0, self._fade_in_corner)
        else:
            QTimer.singleShot(0, self._fade_in)

        # 自动关闭（淡出后隐藏并销毁）
        QTimer.singleShot(self._duration, self._close)

    # ------------------------------------------------------------------ UI
    def _build_ui(self, title, message, badge_bg, kind, glyph_color):
        outer = QVBoxLayout(self)
        # 留出投影空间：窗口比卡片大一圈，柔和阴影才不会被窗口边缘裁掉。
        outer.setContentsMargins(18, 18, 18, 18)

        # 卡片：不透明深色圆角（不用整窗亚克力——亚克力会填满窗口矩形，
        # 圆角外侧四个角在亮背景上会发白）。深灰底 + 细高光描边 + 圆角，
        # 文字始终清晰，卡片圆角之外是真正的透明，四个角干净。
        card = QFrame()
        card.setObjectName("ToastCard")
        card.setStyleSheet(
            "QFrame#ToastCard {"
            f"  background-color: {theme.rgba(theme.BG_CARD, 249)};"
            f"  border: 1px solid {theme.rgba(theme.BORDER, 170)};"
            "  border-radius: 16px;"
            "}"
        )
        # 柔和投影（模拟 elevation），挂在卡片上、落在窗口透明区，形成悬浮感。
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 110))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)
        # 堆叠只按「卡片可见高度」算，窗口四周的透明投影区允许互相重叠，
        # 否则按整个窗口高度错开会让两张卡片之间凭空多出 2*18px 空白
        self._card = card

        row = QHBoxLayout(card)
        row.setContentsMargins(18, 16, 18, 16)
        row.setSpacing(14)

        # 矢量图标徽章：彩色胶囊底 + 白色预渲染矢量符号
        badge = QFrame()
        badge.setObjectName("ToastBadge")
        badge.setFixedSize(38, 38)
        badge.setStyleSheet(
            "QFrame#ToastBadge {"
            f"  background-color: {badge_bg};"
            "  border-radius: 19px;"
            "}"
        )
        badge_layout = QVBoxLayout(badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        glyph = QLabel()
        glyph.setPixmap(self._make_glyph(kind, 38, glyph_color))
        glyph.setAlignment(Qt.AlignCenter)
        badge_layout.addWidget(glyph)
        row.addWidget(badge)

        # 文字区：标题（加粗白）+ 正文（半透明白），左对齐利于阅读长文本
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)

        # 单行最多可见宽度：徽章 38 + 间距 14 之外留给文字的实际宽度。
        # 关键修复：必须给标题/正文 QLabel 一个明确的 wrap 宽度（maximumWidth），
        # 否则 wordWrap 的 sizeHint 按「不换行时的整行宽度」算，adjustSize 之后
        # 窗口高度只有一行高，长文本被压进窗口里发生裁切（历史 bug：
        # 多行汇总 toast 底部一行被切掉）。设上限后 sizeHint 高度按换行正确计算。
        text_w = 332

        title_lbl = QLabel(title)
        title_lbl.setObjectName("ToastTitle")
        title_lbl.setWordWrap(True)
        title_lbl.setMaximumWidth(text_w)
        title_lbl.setStyleSheet(
            "QLabel#ToastTitle {"
            f"  color: {theme.TEXT};"
            "  font-size: 14px;"
            "  font-weight: 700;"
            "  background: transparent;"
            "}"
        )
        text_col.addWidget(title_lbl)

        if message:
            msg_lbl = QLabel(message)
            msg_lbl.setObjectName("ToastMsg")
            msg_lbl.setWordWrap(True)
            msg_lbl.setMaximumWidth(text_w)
            msg_lbl.setStyleSheet(
                "QLabel#ToastMsg {"
                f"  color: {theme.TEXT_MUTED};"
                "  font-size: 12.5px;"
                "  background: transparent;"
                "}"
            )
            text_col.addWidget(msg_lbl)

        # 顶部对齐：徽章（彩色圆）与标题首行对齐，长正文时不会悬在卡片正中压住文字
        row.setAlignment(Qt.AlignTop)
        row.addLayout(text_col, 1)

        # ★ 关闭按钮：右下角浮窗会盖住那块屏幕区域，没有叉用户只能干等它自己消失。
        #   放在右上角、跟着卡片走，点一下就淡出。
        self.btn_close = _CloseButton(card)
        self.btn_close.clicked.connect(self._close)
        row.addWidget(self.btn_close, 0, Qt.AlignTop)

        # 限制宽度，避免超长文本把卡片撑得过宽（数值含左右各 18px 投影留白）
        self.setMinimumWidth(316)
        self.setMaximumWidth(460)

    @staticmethod
    def _make_glyph(kind, size, color):
        """预渲染矢量图标到透明 QPixmap。线宽/圆角统一，跨平台一致。"""
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        lw = max(2.0, size * 0.085)
        pen = QPen(color, lw, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        c = size / 2.0
        r = size * 0.27
        if kind == "check":
            # 对勾：两段折线
            p.drawLine(QLineF(c - r, c, c - r * 0.15, c + r * 0.85))
            p.drawLine(QLineF(c - r * 0.15, c + r * 0.85, c + r, c - r * 0.7))
        elif kind == "cross":
            d = r * 0.9
            p.drawLine(QLineF(c - d, c - d, c + d, c + d))
            p.drawLine(QLineF(c + d, c - d, c - d, c + d))
        elif kind == "warn":
            # 感叹号：竖线 + 底部圆点
            p.drawLine(QLineF(c, c - r, c, c + r * 0.35))
            p.setBrush(color)
            p.drawEllipse(QPointF(c, c + r * 0.72), lw * 0.9, lw * 0.9)
        elif kind == "info":
            # 信息：竖线 + 底部圆点（竖线更长更细）
            p.drawLine(QLineF(c, c - r * 0.9, c, c + r * 0.2))
            p.setBrush(color)
            p.drawEllipse(QPointF(c, c + r * 0.62), lw * 0.9, lw * 0.9)
        p.end()
        return pm

    # ------------------------------------------------------------------ 锚点
    def _find_main_window(self):
        """返回可见的顶层主窗口（Qt.Window 类型，自动避开自身这个 Qt.Tool），
        找不到退回 activeWindow。多个候选取面积最大者（主程序窗口通常最大）。"""
        app = QApplication.instance()
        if app is None:
            return None
        candidates = []
        for w in app.topLevelWidgets():
            if w is self:
                continue
            if not w.isVisible():
                continue
            if w.windowType() != Qt.Window:
                continue
            candidates.append(w)
        if not candidates:
            return app.activeWindow()
        candidates.sort(key=lambda w: w.width() * w.height(), reverse=True)
        return candidates[0]

    @staticmethod
    def _global_rect(w):
        """把 widget 的局部几何转成屏幕全局 QRect（用于跨层级定位）。"""
        tl = w.mapToGlobal(w.rect().topLeft())
        return QRect(tl, w.rect().size())

    def _anchor_rect(self):
        """居中锚点矩形（屏幕坐标）。

        优先级：① 当前板块页面（MainWindow.content.currentWidget()，用户所在页）
                ② 主窗口自身  ③ 屏幕可用区。任何一步都要求尺寸有效，
                确保永远不会退化成 (0,0) 导致 toast 贴边到左上角。
        """
        main = self._find_main_window()
        if main is not None and hasattr(main, "content"):
            cw = main.content.currentWidget()
            if (cw is not None and cw.isVisible()
                    and cw.width() > 0 and cw.height() > 0):
                return self._global_rect(cw)
        if main is not None and main.isVisible() and main.width() > 0 and main.height() > 0:
            return self._global_rect(main)
        screen = QApplication.primaryScreen()
        if screen is not None:
            return screen.availableGeometry()
        return QRect(100, 100, 800, 600)  # 极端兜底，保证不崩、不在 (0,0)

    def _place_center(self):
        """定位到「当前板块页面」正中心（程序内浮层）。找不到页面退回主窗口 /
        屏幕。

        居中模式是单例（新提示创建时会关掉旧的），所以这里不需要堆叠计算。
        可重复调用：调用前先把自己从 _active 移除，避免重复入栈。
        """
        if getattr(self, "_dead", False):
            return
        if self in Toast._active:
            Toast._active.remove(self)

        rect = self._anchor_rect()
        x = rect.x() + (rect.width() - self.width()) // 2
        y = rect.y() + (rect.height() - self.height()) // 2
        self.move(x, y)

        Toast._active.append(self)

    def _visible_h(self):
        """卡片（不含窗口四周透明投影区）的高度。"""
        card = getattr(self, "_card", None)
        if card is None:
            return max(self.height() - 2 * CORNER_SHADOW_PAD, 40)
        return max(card.height(), 40)

    @classmethod
    def _corner_toasts(cls):
        """当前仍占位的右下角 toast，按创建顺序（旧 → 新）。"""
        live = []
        for t in list(cls._active):
            try:
                if getattr(t, "_dead", False):
                    continue
                if not getattr(t, "_corner", False):
                    continue
                live.append(t)
            except RuntimeError:
                continue  # 已 deleteLater 的残留
        return live

    @classmethod
    def _relayout_corner(cls):
        """从屏幕底部往上紧密重排全部右下角卡片。

        任何一条创建或消失都要调一次：旧的写法只在「新建」时按当时的
        _active 算一次位置，某条淡出后剩下的不会补位，会留下一整条的空洞。

        错开量是「卡片可见高度 + CORNER_GAP」，不是窗口高度——窗口四周
        18px 是透明投影区，让相邻窗口重叠这部分，卡片之间才是 10px。
        """
        live = cls._corner_toasts()
        while len(live) > CORNER_MAX:
            oldest = live.pop(0)
            try:
                oldest._close_immediate(relayout=False)
            except RuntimeError:
                pass

        screen = QApplication.primaryScreen()
        sg = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)

        # cursor = 下一条卡片允许到达的「底边」（屏幕坐标）
        cursor = sg.y() + sg.height() - CORNER_MARGIN - CORNER_SHADOW_PAD
        # reversed：_active 里越靠后越新，最新的贴屏幕底，老的往上推
        for t in reversed(live):
            h = t._visible_h()
            card_top = cursor - h
            y = card_top - CORNER_SHADOW_PAD
            x = sg.x() + sg.width() - t.width() - CORNER_MARGIN
            target = QRect(x, y, t.width(), t.height())
            if t.isVisible() and t.geometry() != target:
                # 补位时平滑下移，避免剩下的卡片硬跳一格
                anim = QPropertyAnimation(t, b"geometry")
                anim.setDuration(180)
                anim.setEasingCurve(QEasingCurve.OutCubic)
                anim.setStartValue(t.geometry())
                anim.setEndValue(target)
                t._move_anim = anim  # 保活，否则局部变量被 GC 会中断动画
                anim.start()
            else:
                t.move(x, y)  # 构造期还没 show()，直接定位
            cursor = card_top - CORNER_GAP

    def _place_corner(self):
        """右下角堆叠（后台事件）。不依赖主窗口是否可见，规避关闭窗口时
        主窗口被 hide() 导致定位失败（历史 bug：跑到左上角）。

        幂等：先把自己重新挂到 _active 末尾，再统一重排全部卡片。
        """
        if getattr(self, "_dead", False):
            return
        if self in Toast._active:
            Toast._active.remove(self)
        Toast._active.append(self)
        Toast._relayout_corner()

    # ------------------------------------------------------------------ 动效
    def _fade_in(self):
        # 已被新提示替换并销毁：singleShot(0) 的回调仍会触发，必须挡掉，
        # 否则 _place_center 会把已删除对象重新塞回 _active（堆叠残留）。
        if getattr(self, "_dead", False):
            return
        # ★ 窗口已 realize（singleShot(0) 后），用稳定几何重新定位一次：
        #   构造期页面/主窗口布局可能尚未完成，那时定位会偏；这里用最终几何
        #   精确定位到板块中心，彻底规避「构造期尺寸未定 → 偏移/左上角」的隐患。
        self._place_center()
        # 终点 = 重新定位后的中心位置，起点 = 以中心为锚缩小 ~8% 并下移 18px，
        # 做出大厂常用的「缩放弹出 + 淡入」。opacity 动画负责可见性；geometry 平行
        # 附加做位移/缩放。两者都存实例属性，避免局部变量被 GC 回收而中断。
        end = self.geometry()
        ew, eh = end.width(), end.height()
        sw, sh = int(ew * 0.92), int(eh * 0.92)
        start = end.adjusted((ew - sw) // 2, (eh - sh) // 2 + 18,
                             -(ew - sw) // 2, -(eh - sh) // 2 - 18)
        self.setGeometry(start)
        self.setWindowOpacity(0.0)

        op = QPropertyAnimation(self, b"windowOpacity")
        op.setDuration(300)
        op.setEasingCurve(QEasingCurve.OutCubic)
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        self._in_op = op
        op.start()

        geo = QPropertyAnimation(self, b"geometry")
        geo.setDuration(300)
        geo.setEasingCurve(QEasingCurve.OutCubic)
        geo.setStartValue(start)
        geo.setEndValue(end)
        self._in_geo = geo
        geo.start()

    def _fade_in_corner(self):
        if getattr(self, "_dead", False):
            return  # 已被替换/销毁，别再定位与启动动画
        # 右下角模式：窗口 realize 后用稳定屏幕几何重排一次，再做简单淡入
        # （不做缩放位移，保持旧风格）。
        Toast._relayout_corner()
        self.setWindowOpacity(0.0)
        op = QPropertyAnimation(self, b"windowOpacity")
        op.setDuration(220)
        op.setEasingCurve(QEasingCurve.OutCubic)
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        self._in_op = op
        op.start()

    def _close_immediate(self, relayout=True):
        """立即关闭（不淡出）：被新提示替换 / 超过堆叠上限时调用。"""
        if getattr(self, "_dead", False):
            return
        self._dead = True
        if self in Toast._active:
            Toast._active.remove(self)
        anim = getattr(self, "_move_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
        try:
            self.hide()
            self.deleteLater()
        except RuntimeError:
            pass  # C++ 对象可能已销毁
        if relayout and self._corner:
            Toast._relayout_corner()

    def _close(self):
        # 防重入：可能已被 _close_immediate 关闭（新提示替换），或已 deleteLater，
        # 定时器回调仍会触发，这里直接挡掉，避免访问已销毁对象。
        if getattr(self, "_dead", False):
            return
        self._dead = True
        if self in Toast._active:
            Toast._active.remove(self)

        if self._corner:
            # 右下角模式：简单淡出后销毁（不依赖主窗口几何，规避关闭窗口时 bug）。
            op = QPropertyAnimation(self, b"windowOpacity")
            op.setDuration(200)
            op.setEasingCurve(QEasingCurve.InCubic)
            op.setStartValue(1.0)
            op.setEndValue(0.0)
            self._out_op = op

            def _after_close():
                try:
                    self.hide()
                    self.deleteLater()
                except RuntimeError:
                    pass
                # 自己已从 _active 移除，剩下的卡片自动补上这个空位
                Toast._relayout_corner()

            op.finished.connect(_after_close)
            op.start()
            return

        # 居中模式：渐隐 + 轻微收缩下沉：opacity 1->0 触发 finished 销毁（主销毁路径），
        # geometry 收缩下移平行附加。用 opacity 单动画负责 finished，避免并行组
        # 中任一子动画异常不结束导致窗口永不销毁。
        cur = self.geometry()
        cw, ch = cur.width(), cur.height()
        sw, sh = int(cw * 0.92), int(ch * 0.92)
        end = cur.adjusted((cw - sw) // 2, (ch - sh) // 2 + 18,
                           -(cw - sw) // 2, -(ch - sh) // 2 - 18)

        op = QPropertyAnimation(self, b"windowOpacity")
        op.setDuration(220)
        op.setEasingCurve(QEasingCurve.InCubic)
        op.setStartValue(1.0)
        op.setEndValue(0.0)
        self._out_op = op
        op.finished.connect(lambda: (self.hide(), self.deleteLater()))
        op.start()

        geo = QPropertyAnimation(self, b"geometry")
        geo.setDuration(220)
        geo.setEasingCurve(QEasingCurve.InCubic)
        geo.setStartValue(cur)
        geo.setEndValue(end)
        self._out_geo = geo
        geo.start()
