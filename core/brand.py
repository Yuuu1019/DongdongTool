"""咚咚游戏助手品牌标记：浅底 + 近黑 D + 斜切缺口（Q1 方案）。

同一份绘制代码供三处使用：
1. `build_icon()`      —— 窗口 / 任务栏 / exe 图标（浅底黑 D）
2. `build_tray_icon()` —— 托盘专用（深底白 D）：Windows 任务栏多为浅色，
   浅底图标在托盘区几乎看不见，所以托盘单独用深色版本。
3. 侧栏 `LogoTile`     —— 直接调 `paint_brand_mark()`

设计说明
--------
* 底：圆角 23.5% 的方圆，浅色竖向渐变 + 1px 极淡描边。
* 字形：一条闭合路径描边成 D，再沿 -32° 斜切一刀，缺口露出底色。
  切缝随尺寸等比缩放；16~24px 时会自然收窄，属于预期。
"""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPainterPathStroker,
    QPen, QPixmap, QTransform,
)

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
#: 缺口：角度 -32°，缝宽占边长比例，中心位置
CUT_ANGLE = -32
CUT_WIDTH = 0.062
CUT_CENTER = (0.485, 0.500)


def _body(size):
    s = float(size)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0.5, 0.5, s - 1, s - 1), s * 0.235, s * 0.235)
    return path


def _glyph(size):
    """描边成型的 D，再减去斜切带。"""
    s = float(size)
    line = QPainterPath()
    line.moveTo(s * 0.33, s * 0.28)
    line.lineTo(s * 0.45, s * 0.28)
    line.arcTo(QRectF(s * 0.22, s * 0.28, s * 0.46, s * 0.44), 90, -180)
    line.lineTo(s * 0.33, s * 0.72)
    line.closeSubpath()

    stroker = QPainterPathStroker()
    stroker.setWidth(s * 0.115)
    stroker.setCapStyle(Qt.RoundCap)
    stroker.setJoinStyle(Qt.RoundJoin)
    glyph = stroker.createStroke(line)

    cut = QPainterPath()
    cut.addRect(QRectF(-s * 0.7, -s * CUT_WIDTH / 2, s * 1.4, s * CUT_WIDTH))
    tr = QTransform()
    tr.translate(s * CUT_CENTER[0], s * CUT_CENTER[1])
    tr.rotate(CUT_ANGLE)
    return glyph.subtracted(tr.map(cut))


def paint_brand_mark(painter, size):
    """浅底黑 D（窗口 / exe / 侧栏用）。"""
    s = float(size)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)

    body = _body(size)
    bg = QLinearGradient(0, 0, 0, s)
    bg.setColorAt(0.0, QColor("#FCFCFE"))
    bg.setColorAt(1.0, QColor("#E7EBF2"))
    painter.fillPath(body, bg)

    # 浅色底在深色界面上需要一条边界，否则边缘发虚
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(10, 16, 26, 22), max(1.0, s * 0.004)))
    painter.drawPath(body)

    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#10141B"))
    painter.drawPath(_glyph(size))
    painter.restore()


def paint_tray_mark(painter, size):
    """深底白 D（托盘专用）：浅色任务栏上也能看清。"""
    s = float(size)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)

    body = _body(size)
    bg = QLinearGradient(0, 0, 0, s)
    bg.setColorAt(0.0, QColor("#23262E"))
    bg.setColorAt(1.0, QColor("#0A0C10"))
    painter.fillPath(body, bg)

    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(255, 255, 255, 55), max(1.0, s * 0.012)))
    painter.drawPath(body)

    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawPath(_glyph(size))
    painter.restore()


def render_pixmap(size, painter_fn=paint_brand_mark):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter_fn(painter, size)
    painter.end()
    return pix


def build_icon():
    """多分辨率 QIcon（16~256），浅底黑 D。"""
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(render_pixmap(size))
    return icon


def build_tray_icon():
    """多分辨率 QIcon，深底白 D（托盘）。"""
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(render_pixmap(size, paint_tray_mark))
    return icon
