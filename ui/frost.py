# -*- coding: utf-8 -*-
"""玻璃/卡片面板统一自绘（第 202 轮）。

问题：QSS 的 border-radius 在 Windows 上是「硬切」的，圆角边缘出现锯齿和
1px 发虚的毛边；深色主题下尤其明显。这里给所有卡片一个抗锯齿自绘实现：

- paint_glass_panel(painter, rect, radius, fill)：QPainterPath 圆角裁切 +
  Antialiasing 填充 + 1px 内描极淡高光（alpha <= 16），不画实线边框；
- panel_brush(panel, hover)：按当前主题 + 玻璃档位算填充（与 core/glass.py
  的 glass_qss 同源：卡片纯色 tint、子卡 Material 四停点渐变、off 档实色）；
- CardFrame(QFrame)：卡片基类，objectName 仍是 Card / ToolCard / SubCard，
  布局与 QSS 里的字号/颜色规则照旧生效，只把背景绘制接管成自绘。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QGraphicsEffect

from ui import theme as theme_mod
from core import glass as _glass

#: 卡片圆角（第 202 轮统一 20；子卡 14）
CARD_RADIUS = 20.0
SUB_RADIUS = 14.0
#: 顶部内高光 alpha 上限（<=16，极淡，不构成边框）
HIGHLIGHT_ALPHA = 16

#: 第 206 轮：圆角外投影再减淡一档（比第 205 轮 4 层 8/6/4/2、2.2/3.0/4.2/6.0
#: 再降约 40%）：4 层 expand 7/5/3/1，浅色 alpha 1.2/1.8/2.6/3.8；
#: 深色用纯黑再乘 0.75（更轻不糊成黑圈）。侧栏与卡片共用同一 paint_shadow。
SHADOW_PAD = 10
SHADOW_LAYERS = ((7, 1.2), (5, 1.8), (3, 2.6), (1, 3.8))
SHADOW_LIGHT_RGB = (60, 44, 40)
SHADOW_DARK_SCALE = 0.75


def paint_shadow(painter, rect, radius, layers=None, dark=None):
    """圆角外投影：多层低 alpha 圆角逐层外扩叠出柔边（不做高斯模糊）。

    rect 是面板本体矩形；每层向外扩 expand px，并整体下偏 1~2px 形成「上轻下重」。
    浅色用暖深灰 (60,44,40)，深色用纯黑（alpha 再降 15%），不糊成黑圈。
    """
    if layers is None:
        layers = SHADOW_LAYERS
    if dark is None:
        dark = theme_mod.is_dark()
    base = QColor(0, 0, 0) if dark else QColor(*SHADOW_LIGHT_RGB)
    scale = SHADOW_DARK_SCALE if dark else 1.0
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    card = QRectF(rect)
    for expand, alpha in layers:
        c = QColor(base)
        c.setAlpha(max(0, min(255, int(round(alpha * scale)))))
        r = card.adjusted(-expand, -expand + 1.0, expand, expand + 2.0)
        rad = float(radius) + expand * 0.55
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        painter.fillPath(path, c)
    painter.restore()


class SoftShadowEffect(QGraphicsEffect):
    """页面级 CardFrame 的柔和外投影效果器（第 205 轮）。

    为什么用 QGraphicsEffect 而不是在 CardFrame.paintEvent 里画：
    CardFrame 的 rect 就是卡片本体，没有预留余量，paintEvent 里向外画会被
    控件边界裁掉；改布局留 8~10px 会连带改掉各页卡片间距与 760 窄窗适配。
    QGraphicsEffect 的 boundingRectFor 可以把重绘区外扩 SHADOW_PAD，draw 里
    先画投影再贴回卡片原图，布局/QSS/子控件一个都不动。
    颜色与强度在 draw 时实时读主题，切主题自动跟随，无需重装。
    """

    def __init__(self, radius=CARD_RADIUS, parent=None):
        super().__init__(parent)
        self._radius = float(radius)

    def boundingRectFor(self, rect):
        r = QRectF(rect)
        return r.adjusted(-SHADOW_PAD, -SHADOW_PAD, SHADOW_PAD, SHADOW_PAD)

    def draw(self, painter):
        src = self.sourcePixmap(Qt.LogicalCoordinates)
        if src.isNull():
            return
        # 实测：sourcePixmap 含外扩边距，逻辑坐标原点在 boundingRect 左上角，
        # 直接贴 (0,0) 时卡片本体正好落回控件 rect（y 再 -1 对齐下偏的重心）。
        # 坐标以控件本体左上角为原点（实测），投影矩形就是控件 rect
        card = QRectF(0, 0, src.width() - 2 * SHADOW_PAD,
                      src.height() - 2 * SHADOW_PAD)
        painter.save()
        paint_shadow(painter, card, self._radius)
        painter.restore()
        painter.drawPixmap(QPointF(-SHADOW_PAD, -SHADOW_PAD), src)


def _level():
    try:
        from core.config import Config
        lv = str(Config.get("glass_level", _glass.DEFAULT_LEVEL) or _glass.DEFAULT_LEVEL)
        return lv if lv in _glass.LEVELS else _glass.DEFAULT_LEVEL
    except Exception:
        return _glass.DEFAULT_LEVEL


def _current_tokens():
    dark = theme_mod.is_dark()
    kind = theme_mod.current_glass_kind()
    return {"_DARK": dark, "_GLASS_KIND": kind}


def panel_brush(panel="card", hover=False):
    """按当前主题/玻璃档位返回面板填充 QBrush。

    panel: "card" | "tool" | "sub" | "dialog" | "sidebar"
    """
    tk = _current_tokens()
    kind = _glass.profile_kind(tk)
    prof = _glass._GLASS_PROFILES[kind]
    dark = bool(prof["dark"])
    lv = _level()
    base = prof["base_off"] if lv == "off" else prof["base"]

    if panel == "sub":
        a = prof["alpha"][lv]["sub"]
        if lv == "off" or hover:
            col = QColor(*base)
            col.setAlpha(a if lv == "off" else min(255, a + 14))
            return QBrush(col)
        grad = QLinearGradient(0, 0, 0, 1)
        grad.setCoordinateMode(QLinearGradient.ObjectBoundingMode)
        for pos, alpha, rgb in _glass._material_stops(base, a, dark):
            grad.setColorAt(pos, QColor(rgb[0], rgb[1], rgb[2], alpha))
        return QBrush(grad)

    if panel == "sidebar":
        # 第 204 轮：浅色主题侧栏底向米白提亮一档（比内容区背景浅、比纯白柔），
        # 配合外侧投影把悬浮侧栏从同色背景里「浮」出来；深色维持原基色不变。
        if not dark:
            base = tuple(int(round(c + (255 - c) * 0.42)) for c in base)
        a = prof["alpha"][lv]["sidebar"]
        if lv == "off":
            col = QColor(*base)
            col.setAlpha(a)
            return QBrush(col)
        grad = QLinearGradient(0, 0, 0, 1)
        grad.setCoordinateMode(QLinearGradient.ObjectBoundingMode)
        for pos, alpha, rgb in _glass._material_stops(base, a, dark):
            grad.setColorAt(pos, QColor(rgb[0], rgb[1], rgb[2], alpha))
        return QBrush(grad)

    # card / tool
    a = prof["alpha"][lv]["card"]
    if hover:
        a = min(255, a + 16)
    col = QColor(*base)
    col.setAlpha(a)
    return QBrush(col)


def rounded_path(rect, radius):
    """抗锯齿圆角路径（内缩 0.5px 避免边缘发虚）。"""
    path = QPainterPath()
    r = QRectF(rect)
    path.addRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    return path


def paint_highlight(painter, path, highlight_alpha=HIGHLIGHT_ALPHA):
    """1px 内高光描边（alpha <= 16，不是实线边框）。"""
    hi = QColor(255, 255, 255, max(0, min(HIGHLIGHT_ALPHA, int(highlight_alpha))))
    pen = QPen(hi, 1.0)
    pen.setCosmetic(True)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)
    painter.restore()


#: 第 205 轮：玻璃面板内侧柔光带 / 底部暗边参数
TOP_BAND_RATIO = 0.42      # 顶部柔光带高度占面板高度比例（第 206 轮 0.35 -> 0.42）
TOP_BAND_ALPHA = {"light": 30, "dark": 22}    # 顶部白柔光带峰值 alpha（第 206 轮 18/12 -> 30/22）
BOTTOM_BAND_RATIO = 0.20   # 底部暗边渐变高度比例（第 206 轮 0.14 -> 0.20）
BOTTOM_BAND_ALPHA = {"light": 14, "dark": 16}  # 底部暗边峰值 alpha（第 206 轮 8/10 -> 14/16）
#: 第 206 轮：off 档（不透明实色）band 减半，避免纯色卡显得脏；standard/strong 全量
BAND_OFF_SCALE = 0.5
#: 第 207 轮后用户反馈：按高度衰减会让矮卡顶部比高卡暗（第二张高卡更亮）。
#: 改为所有卡片统一用同一强度：矮卡不再整卡「上浅下深」重复，高卡也不更亮。
CARD_BAND_SCALE = 0.55


def paint_glass_panel(painter, rect, radius, brush, highlight_alpha=HIGHLIGHT_ALPHA,
                      top_lift=None, band_scale=1.0):
    """抗锯齿圆角面板：裁圆角 → 填充 → 顶部内侧柔光带 → 底部极淡暗边 → 1px 内高光。

    第 206 轮：band 幅度放大一档（顶部白柔光带浅 30 / 深 22、高度占 42%；
    底部暗边浅 14 / 深 16、高度占 20%），off 档（不透明实色）band 乘
    BAND_OFF_SCALE=0.5 避免实色卡发脏；顶部起点内缩 1px 保持 1px 高光极淡。
    top_lift: 旧参数兼容保留，现统一走柔光带，不再叠加。
    band_scale: 顶/底柔光带强度系数（CardFrame 统一传 CARD_BAND_SCALE）。
    """
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    r = QRectF(rect)
    path = rounded_path(r, radius)
    painter.setPen(Qt.NoPen)
    painter.fillPath(path, brush)
    dark = theme_mod.is_dark()
    h = max(1.0, r.height())
    # off 档实色面板 band 减半；standard/strong 全量
    try:
        lv = _level()
    except Exception:
        lv = "standard"
    k = BAND_OFF_SCALE if lv == "off" else 1.0
    k *= max(0.0, min(1.0, float(band_scale)))
    # 顶部内侧柔光带：白 alpha 30(浅)/22(深) → 0，覆盖顶部 42% 高度；
    # 起止点内缩 1px、最顶 0 → 峰值 1px 内升起，避开最外沿 1px 高光描边
    band_h = h * TOP_BAND_RATIO
    band_top = r.top() + 1.0
    g = QLinearGradient(QPointF(r.left(), band_top),
                        QPointF(r.left(), band_top + band_h))
    peak = int(round(TOP_BAND_ALPHA["dark" if dark else "light"] * k))
    g.setColorAt(0.0, QColor(255, 255, 255, 0))
    g.setColorAt(min(0.12, 2.0 / max(1.0, band_h)), QColor(255, 255, 255, peak))
    g.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.fillPath(path, QBrush(g))
    # 底部暗边：自下而上由 alpha 渐入到 0（浅色暖深灰 / 深色黑，第 206 轮 14/16）
    bot_h = max(2.0, h * BOTTOM_BAND_RATIO)
    bc = QColor(0, 0, 0) if dark else QColor(*SHADOW_LIGHT_RGB)
    bc.setAlpha(int(round(BOTTOM_BAND_ALPHA["dark" if dark else "light"] * k)))
    g2 = QLinearGradient(QPointF(r.left(), r.bottom() - bot_h),
                         QPointF(r.left(), r.bottom()))
    g2.setColorAt(0.0, QColor(bc.red(), bc.green(), bc.blue(), 0))
    g2.setColorAt(1.0, bc)
    painter.fillPath(path, QBrush(g2))
    painter.restore()
    paint_highlight(painter, path, highlight_alpha)


class CardFrame(QFrame):
    """自绘圆角卡片基类（objectName 仍为 Card / ToolCard / SubCard）。

    只接管背景绘制：圆角抗锯齿 + 极淡内高光，无实线边框。
    hover 时（ToolCard）换更实的底色。
    """

    panel_kind = "card"
    radius = CARD_RADIUS

    def __init__(self, parent=None, panel_kind="card"):
        super().__init__(parent)
        self.panel_kind = panel_kind
        self.radius = SUB_RADIUS if panel_kind == "sub" else CARD_RADIUS
        self._hover = False
        self.setAttribute(Qt.WA_Hover, True)
        # 第 205 轮：页面级卡片（card/tool）挂柔和外投影，与侧栏投影同一函数；
        # 子卡（sub）不挂，避免嵌套阴影叠脏。卡内布局内边距不变（效果器外扩重绘区）。
        if panel_kind in ("card", "tool"):
            self.setGraphicsEffect(SoftShadowEffect(self.radius, self))

    def enterEvent(self, event):
        if self.panel_kind == "tool":
            self._hover = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.panel_kind == "tool" and self._hover:
            self._hover = False
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            brush = panel_brush(self.panel_kind, hover=self._hover)
            lift = None
            if self.panel_kind in ("card", "tool") and not self._hover:
                # 顶部极淡提亮：只对不透明/半透明纯色底叠，渐变底（子卡）不叠
                if brush.style() == Qt.SolidPattern:
                    c = QColor(255, 255, 255, 14 if not theme_mod.is_dark() else 10)
                    lift = c
            paint_glass_panel(p, self.rect(), self.radius, brush, top_lift=lift,
                              band_scale=CARD_BAND_SCALE)
            if self.panel_kind == "tool" and self._hover:
                # 悬浮时给工具卡一圈极细的强调色边，提示“可进入”
                edge = QColor(theme_mod.ACCENT)
                edge.setAlpha(165)
                pen = QPen(edge)
                pen.setWidthF(1.2)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawPath(rounded_path(self.rect(), self.radius))
        finally:
            p.end()
