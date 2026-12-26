"""添加剪贴板文本：主题一致的多行输入框。

为什么不用 QInputDialog.getMultiLineText
----------------------------------------
它内部是原生 QPlainTextEdit，深色主题下背景是白的、字也是浅色，粘进去
几乎看不见（用户实测截图）。这里用项目自己的无边框对话框 + 深色输入框，
并提供「名称」字段，避免列表里出现一长串英文当标题。
"""

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
)
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtCore import Qt

from ui.dialog_frame import FramelessDialog
from core.i18n import _, tr, register_listener


class ClipboardTextDialog(FramelessDialog):
    def __init__(self, parent=None, name="", text=""):
        super().__init__(parent, _("clip.text_title"))
        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(520)
        self.resize(560, 420)
        self.fit_to_content(560, 560, 360)

        layout = self.content_layout
        self.set_heading(_("clip.text_title"), _("clip.text_subtitle"))
        self._title_label = self.head_title
        self._sub_label = self.head_subtitle

        self.lbl_name = QLabel(_("clip.name_label"))
        self.lbl_name.setObjectName("FieldLabel")
        layout.addWidget(self.lbl_name)
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText(_("clip.name_ph"))
        layout.addWidget(self.name_edit)

        self.lbl_content = QLabel(_("clip.content_label"))
        self.lbl_content.setObjectName("FieldLabel")
        layout.addWidget(self.lbl_content)

        self.editor = QPlainTextEdit()
        self.editor.setPlainText(text)
        self.editor.setPlaceholderText(_("clip.content_ph"))
        self.editor.setMinimumHeight(180)
        self.editor.textChanged.connect(self._update_count)
        layout.addWidget(self.editor, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("HintText")
        self.count_label.setAlignment(Qt.AlignRight)
        layout.addWidget(self.count_label)

        self.footer_layout.addStretch(1)
        self.btn_cancel = QPushButton(_("clip.cancel"))
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("clip.ok"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(90)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.footer_layout.addWidget(self.btn_ok)

        # Ctrl+Enter 直接确定，符合「粘完就走」的习惯
        self._shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._shortcut.activated.connect(self._on_ok)

        self._update_count()
        register_listener(self._on_language_changed)

    def _update_count(self):
        self.count_label.setText(tr("clip.char_count", n=len(self.editor.toPlainText())))

    def _on_ok(self):
        if not self.editor.toPlainText().strip():
            from ui.notify import notify_warn
            notify_warn(_("clip.text_title"), _("clip.empty_content"))
            self.editor.setFocus()
            return
        self.accept()

    def values(self):
        """返回 (名称, 内容)；名称为空时由调用方按首行取。"""
        return self.name_edit.text().strip(), self.editor.toPlainText()

    def _on_language_changed(self, code=None):
        self.setWindowTitle(_("clip.text_title"))
        self.title_bar.set_title(_("app.title"))
        self._title_label.setText(_("clip.text_title"))
        self._sub_label.setText(_("clip.text_subtitle"))
        self.lbl_name.setText(_("clip.name_label"))
        self.name_edit.setPlaceholderText(_("clip.name_ph"))
        self.lbl_content.setText(_("clip.content_label"))
        self.editor.setPlaceholderText(_("clip.content_ph"))
        self.btn_cancel.setText(_("clip.cancel"))
        self.btn_ok.setText(_("clip.ok"))
        self._update_count()
