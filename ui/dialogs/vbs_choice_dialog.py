"""内存完整性开关的「三选一」选择器（无边框深色外壳）。

替代 optimize_page._on_toggle 里原来的 QMessageBox：原生消息框的标题栏
跟随 Windows 主题绘制，深色界面上顶着一条白色标题栏 + 白色边框，
而且按钮样式、圆角、配色都跟应用对不上。这里全部自绘，跟
FramelessDialog 外壳共用同一套 token。

安全默认：取消 = 什么都不做。本类只返回用户的选择，绝不写任何系统设置；
真正的写入发生在下游 VBSControlDialog 用户再次确认之后。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from core.i18n import _, register_listener
from ui.dialog_frame import FramelessDialog
from ui import theme

CHOICE_ON = "on"
CHOICE_OFF = "off"


class WarningGlyph(QWidget):
    """26×26 手绘黄三角警告标。不引图标字体，避免缺字变方框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 26)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.WARN))
        p.drawPolygon(QPolygonF([
            QPointF(13, 2), QPointF(25, 23), QPointF(1, 23),
        ]))
        p.setPen(QColor(theme.WARN_ON))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(14)
        p.setFont(font)
        p.drawText(QRectF(0, 7, 26, 15), Qt.AlignCenter, "!")
        p.end()


class VBSChoiceDialog(FramelessDialog):
    """开启 / 关闭 / 取消。`choice()` 返回 'on' / 'off' / None。"""

    def __init__(self, parent=None, item_name=""):
        super().__init__(parent, _("vbs.choice.title"))
        self._choice = None
        self._item_name = item_name
        # 标题栏挂应用名，内容区大标题才说明这个框在做什么
        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(520)
        self.resize(560, 260)
        self.fit_to_content(560, 380, 230)
        self._build_ui()
        self._retranslate()
        register_listener(self._on_language_changed)

    def _build_ui(self):
        root = self.content_layout
        self.set_heading("", "")

        # 警告卡：图标与文字顶端对齐，长文案换行时不压字
        card = QFrame()
        card.setObjectName("WarningCard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(12)
        lay.setAlignment(Qt.AlignTop)
        glyph = WarningGlyph()
        lay.addWidget(glyph, 0, Qt.AlignTop)

        self.lbl_body = QLabel()
        self.lbl_body.setObjectName("HintText")
        self.lbl_body.setWordWrap(True)
        self.lbl_body.setMinimumWidth(360)
        lay.addWidget(self.lbl_body, 1)
        root.addWidget(card)
        root.addStretch(1)

        foot = self.footer_layout
        foot.addStretch(1)

        self.btn_on = QPushButton()
        self.btn_on.setCursor(Qt.PointingHandCursor)
        self.btn_on.setMinimumWidth(122)
        self.btn_on.clicked.connect(self._choose_on)
        foot.addWidget(self.btn_on)

        self.btn_off = QPushButton()
        self.btn_off.setObjectName("DangerButton")
        self.btn_off.setCursor(Qt.PointingHandCursor)
        self.btn_off.setMinimumWidth(122)
        self.btn_off.clicked.connect(self._choose_off)
        foot.addWidget(self.btn_off)

        self.btn_cancel = QPushButton()
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setMinimumWidth(96)
        self.btn_cancel.setDefault(True)
        self.btn_cancel.clicked.connect(self.reject)
        foot.addWidget(self.btn_cancel)

    def _choose_on(self):
        self._choice = CHOICE_ON
        self.accept()

    def _choose_off(self):
        self._choice = CHOICE_OFF
        self.accept()

    def choice(self):
        return self._choice

    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(_("vbs.choice.title"))
        self.title_bar.set_title(_("app.title"))
        self.set_heading(_("vbs.choice.heading"), "")
        # 只放一段：toggle_intro 已含「自动申请管理员权限 + 重启生效」，
        # 再拼一句说明会出现两遍 UAC / 重启，视觉上是重复文案。
        self.lbl_body.setText(_("optimize.toggle_intro"))
        self.btn_on.setText(_("optimize.toggle_on"))
        self.btn_off.setText(_("optimize.toggle_off"))
        self.btn_cancel.setText(_("optimize.cancel"))
