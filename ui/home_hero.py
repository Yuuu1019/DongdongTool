# -*- coding: utf-8 -*-
"""Home hero banner — the editorial centerpiece of the Lumina home page.

Borrows the rhythm of a music player's "daily mix" card: a small eyebrow pill,
one confident sentence, a date watermark and two tilted colour tiles. Painted
by hand so it stays crisp, theme-aware, and never widens the 760px layout.
"""
from datetime import datetime

from PySide6.QtCore import Qt, QRectF, QPointF, QSize
from PySide6.QtGui import (
    QColor, QPainter, QLinearGradient, QRadialGradient, QFont, QFontMetricsF, QPen,
)
from PySide6.QtWidgets import QWidget, QSizePolicy

from core.i18n import _, current_language
from ui import theme, frost


def _mix(a, b, t):
    ca, cb = QColor(a), QColor(b)
    return QColor(
        round(ca.red() * (1 - t) + cb.red() * t),
        round(ca.green() * (1 - t) + cb.green() * t),
        round(ca.blue() * (1 - t) + cb.blue() * t),
    )


def _font(px, bold=False, spacing=0.0):
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(px)
    f.setBold(bold)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


class HomeHero(QWidget):
    """Static editorial hero with date, profile and two colour tiles (no CTA)."""

    HEIGHT = 132

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HomeHero")
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._profile = ""

    def set_profile(self, name):
        name = str(name or "").strip()
        if name != self._profile:
            self._profile = name
            self.update()

    def retranslate(self):
        self.update()

    def sizeHint(self):
        return QSize(720, self.HEIGHT)

    def _date_text(self):
        now = datetime.now()
        if current_language() == "en":
            return now.strftime("%b %d · %A")
        weeks = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
        return "%d月%d日 %s" % (now.month, now.day, weeks[now.weekday()])

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.TextAntialiasing, True)
            w, h = float(self.width()), float(self.height())
            rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            path = frost.rounded_path(rect, 24.0)
            p.setClipPath(path)

            dark = theme.is_dark()
            card = QColor(theme.BG_CARD)
            bg0 = _mix(card, theme.ACCENT, 0.015 if dark else 0.0)
            bg1 = _mix(card, theme.ACCENT, 0.10 if dark else 0.07)
            bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
            bg.setColorAt(0.0, bg0)
            bg.setColorAt(0.58, _mix(bg0, bg1, 0.5))
            bg.setColorAt(1.0, bg1)
            p.fillRect(rect, bg)

            orb = QRadialGradient(QPointF(w * 0.76, h * 0.02), 230.0)
            oc = QColor(theme.ACCENT)
            oc.setAlpha(56 if dark else 30)
            orb.setColorAt(0.0, oc)
            oc2 = QColor(theme.ACCENT)
            oc2.setAlpha(0)
            orb.setColorAt(1.0, oc2)
            p.fillRect(rect, orb)

            date_text = self._date_text()
            short = date_text.split(" ")[0].replace("月", "/").replace("日", "")
            wm = QColor(theme.TEXT)
            wm.setAlpha(17 if dark else 14)
            p.setFont(_font(110 if w >= 620 else 84, True, -3.0))
            p.setPen(wm)
            p.drawText(QPointF(w * (0.45 if w >= 620 else 0.38), h * 0.93), short)

            x, y = 26.0, 20.0
            eyebrow = "%s · %s" % (_("home.hero.eyebrow"), date_text)
            ef = _font(10, True, 0.2)
            p.setFont(ef)
            fm = QFontMetricsF(ef)
            ew = fm.horizontalAdvance(eyebrow) + 18.0
            pill = QRectF(x, y, ew, 20.0)
            p.setPen(Qt.NoPen)
            p.setBrush(_mix(theme.BG_CARD, theme.ACCENT, 0.18 if dark else 0.10))
            p.drawRoundedRect(pill, 10.0, 10.0)
            p.setPen(QColor(theme.ACCENT_TEXT))
            p.drawText(pill, Qt.AlignCenter, eyebrow)

            art_w = 128.0 if w >= 640 else 0.0
            text_w = max(160.0, w - 2 * x - art_w - 12.0)

            hf = _font(25 if w >= 620 else 21, True, 0.15)
            p.setFont(hf)
            p.setPen(QColor(theme.TEXT))
            title = _("home.hero.title")
            hfm = QFontMetricsF(hf)
            p.drawText(QRectF(x, 51.0, text_w, 34.0), Qt.AlignLeft | Qt.AlignVCenter,
                       hfm.elidedText(title, Qt.ElideRight, text_w))

            sf = _font(12)
            p.setFont(sf)
            p.setPen(QColor(theme.TEXT_MUTED))
            sub = _("home.hero.subtitle")
            if self._profile:
                sub = "%s  ·  %s %s" % (sub, _("home.hero.profile"), self._profile)
            sfm = QFontMetricsF(sf)
            p.drawText(QRectF(x, 88.0, text_w, 20.0), Qt.AlignLeft | Qt.AlignVCenter,
                       sfm.elidedText(sub, Qt.ElideRight, text_w))

            if art_w:
                self._paint_art(p, w, h)

            p.setClipping(False)
            pen = QPen(QColor(theme.BORDER))
            pen.setWidthF(1.0)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            hl = QColor(255, 255, 255, 34 if dark else 90)
            pen2 = QPen(hl)
            pen2.setWidthF(1.0)
            p.setPen(pen2)
            p.drawLine(QPointF(26.0, 1.5), QPointF(w - 26.0, 1.5))
        finally:
            p.end()

    def _paint_art(self, p, w, h):
        from ui.nav_bar import paint_nav_icon
        rx = w - 26.0

        p.save()
        p.translate(rx - 96.0, h * 0.54)
        p.rotate(-9.0)
        back = QRectF(-31.0, -31.0, 62.0, 62.0)
        bg = QLinearGradient(back.topLeft(), back.bottomRight())
        bg.setColorAt(0.0, QColor(theme.ACCENT_HOVER))
        bg.setColorAt(1.0, _mix(theme.ACCENT, "#401426", 0.35))
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(back, 14.0, 14.0)
        paint_nav_icon(p, "activity", QRectF(-16.0, -16.0, 32.0, 32.0),
                       QColor(255, 255, 255, 224))
        p.restore()

        p.save()
        p.translate(rx - 44.0, h * 0.48)
        front = QRectF(-38.0, -38.0, 76.0, 76.0)
        fg = QLinearGradient(front.topLeft(), front.bottomRight())
        fg.setColorAt(0.0, QColor("#95C8EE"))
        fg.setColorAt(0.55, QColor("#5C91C7"))
        fg.setColorAt(1.0, QColor("#2F4F79"))
        p.setPen(Qt.NoPen)
        p.setBrush(fg)
        p.drawRoundedRect(front, 17.0, 17.0)
        gloss = QLinearGradient(0, -38, 0, 6)
        gloss.setColorAt(0.0, QColor(255, 255, 255, 60))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(gloss)
        p.drawRoundedRect(front, 17.0, 17.0)
        paint_nav_icon(p, "bolt", QRectF(-19.0, -19.0, 38.0, 38.0),
                       QColor(255, 255, 255, 236))
        p.restore()
