"""剪贴板内容管理对话框。

用户在这里提前放好要粘贴的东西：
  · 文本（多行）
  · 图片（复制进库，原图挪走也不影响）
  · 文件 / 文件夹（写 CF_HDROP，粘到资源管理器等于复制这些文件）

动作只引用条目 id，所以这里改了内容，所有引用它的动作下次执行就用新内容。
"""

import os

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QFileDialog, QWidget,
)
from ui import theme
from PySide6.QtCore import Qt, QSize

from ui.dialog_frame import FramelessDialog, InputDialog
from ui.notify import notify_info, notify_warn
from core import clipboard_store
from core.i18n import _, tr, register_listener


class ClipboardManagerDialog(FramelessDialog):
    def __init__(self, parent=None):
        super().__init__(parent, _("clip.title"))
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(560, 420)
        self.fit_to_screen(620, 620)
        self._build_ui()
        self._reload()
        register_listener(self._on_language_changed)

    # ── UI ──
    def _build_ui(self):
        layout = self.content_layout
        self.set_heading(_("clip.title"), _("clip.subtitle"))
        self._title_label = self.head_title
        self._sub_label = self.head_subtitle

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_text = QPushButton(_("clip.add_text"))
        self.btn_text.clicked.connect(self._on_add_text)
        row.addWidget(self.btn_text)

        self.btn_image = QPushButton(_("clip.add_image"))
        self.btn_image.clicked.connect(self._on_add_image)
        row.addWidget(self.btn_image)

        self.btn_files = QPushButton(_("clip.add_files"))
        self.btn_files.clicked.connect(self._on_add_files)
        row.addWidget(self.btn_files)

        self.btn_test = QPushButton(_("clip.test"))
        self.btn_test.setToolTip(_("clip.test_tip"))
        self.btn_test.clicked.connect(self._on_test)
        row.addWidget(self.btn_test)

        row.addStretch(1)
        self.btn_delete = QPushButton(_("clip.delete"))
        self.btn_delete.setObjectName("DangerButton")
        self.btn_delete.clicked.connect(self._on_delete)
        row.addWidget(self.btn_delete)
        layout.addLayout(row)

        self.list = QListWidget()
        self.list.setObjectName("ScanList")
        self.list.setSpacing(4)
        self.list.setMinimumHeight(220)
        self.list.itemDoubleClicked.connect(self._on_edit_item)
        layout.addWidget(self.list, 1)

        self.tip = QLabel(_("clip.tip"))
        self.tip.setObjectName("HintText")
        self.tip.setWordWrap(True)
        layout.addWidget(self.tip)

        self.footer_layout.addStretch(1)
        self.btn_close = QPushButton(_("clip.close"))
        self.btn_close.setObjectName("PrimaryButton")
        self.btn_close.setMinimumWidth(90)
        self.btn_close.clicked.connect(self.accept)
        self.footer_layout.addWidget(self.btn_close)

    # ── 数据 ──
    def _reload(self):
        self.list.clear()
        items = clipboard_store.list_items()
        if not items:
            placeholder = QListWidgetItem(_("clip.empty"))
            placeholder.setFlags(Qt.NoItemFlags)
            self.list.addItem(placeholder)
            return
        for it in items:
            title = clipboard_store.describe(it)
            # ★ 第 95 轮：item 自身不能再带文本 —— 它和自定义 widget 会叠在一起
            #   （用户截图里两行字重影）。文本只由 widget 画。
            row = QListWidgetItem()
            row.setData(Qt.UserRole, it.get("id"))
            row.setData(Qt.UserRole + 1, title)
            row.setToolTip(title)
            row.setSizeHint(QSize(0, 58))
            self.list.addItem(row)
            self.list.setItemWidget(row, self._make_row(it))

    @staticmethod
    def _make_row(it):
        """两行式条目：名称 + 内容摘要/文件名，不再把类型词糊在标题里。"""
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        v = QVBoxLayout(row)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)
        name = QLabel(clipboard_store.describe(it))
        theme.tone(name, "text", 13, bold=True, extra="background: transparent;")
        name.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        v.addWidget(name)
        prev = QLabel(clipboard_store.preview(it))
        theme.tone(prev, "muted", 11, extra="background: transparent;")
        prev.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        v.addWidget(prev)
        return row

    def _selected_id(self):
        cur = self.list.currentItem()
        if cur is None:
            return ""
        return cur.data(Qt.UserRole) or ""

    # ── 操作 ──
    def _on_add_text(self):
        from ui.dialogs.clipboard_text_dialog import ClipboardTextDialog
        dlg = ClipboardTextDialog(self)
        if not dlg.exec():
            return
        name, text = dlg.values()
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        ok, msg, _item = clipboard_store.add_text(name or first[:24], text)
        if not ok:
            notify_warn(_("clip.title"), msg)
            return
        self._reload()
        notify_info(_("clip.title"), _("clip.added"))

    def _on_add_image(self):
        path, _f = QFileDialog.getOpenFileName(
            self, _("clip.add_image"), "",
            _("clip.image_filter"))
        if not path:
            return
        ok, msg, _item = clipboard_store.add_image(
            os.path.basename(path), path)
        if not ok:
            notify_warn(_("clip.title"), msg)
            return
        self._reload()
        notify_info(_("clip.title"), _("clip.added"))

    def _on_add_files(self):
        paths, _f = QFileDialog.getOpenFileNames(
            self, _("clip.add_files"), "", _("clip.file_filter"))
        if not paths:
            return
        name = (os.path.basename(paths[0]) if len(paths) == 1
                else tr("clip.files_name", n=len(paths)))
        ok, msg, _item = clipboard_store.add_files(name, paths)
        if not ok:
            notify_warn(_("clip.title"), msg)
            return
        self._reload()
        notify_info(_("clip.title"), _("clip.added"))

    def _on_edit_item(self, item):
        """双击条目：文本改名称+内容，图片/文件改名称。"""
        if item is None:
            return
        item_id = item.data(Qt.UserRole)
        data = clipboard_store.get_item(item_id)
        if not data:
            return
        if data.get("kind") == clipboard_store.KIND_TEXT:
            from ui.dialogs.clipboard_text_dialog import ClipboardTextDialog
            dlg = ClipboardTextDialog(
                self, name=data.get("name", ""), text=data.get("text", ""))
            if not dlg.exec():
                return
            name, text = dlg.values()
            ok, msg = clipboard_store.update_text(item_id, name, text)
        else:
            # 用项目自己的输入框：深色主题、按钮是「确定 / 取消」
            name, ok = InputDialog.get_text(
                self, _("clip.rename_title"), _("clip.rename_label"),
                text=data.get("name", ""))
            if not ok:
                return
            ok, msg = clipboard_store.rename_item(item_id, name)
        if not ok:
            notify_warn(_("clip.title"), msg)
            return
        self._reload()

    def _on_test(self):
        """把选中内容真的写进剪贴板，方便用户立刻去目标程序里 Ctrl+V 验证。"""
        item_id = self._selected_id()
        if not item_id:
            notify_warn(_("clip.title"), _("clip.need_select"))
            return
        ok, msg = clipboard_store.apply_item(item_id)
        (notify_info if ok else notify_warn)(_("clip.title"), msg)

    def _on_delete(self):
        item_id = self._selected_id()
        if not item_id:
            notify_warn(_("clip.title"), _("clip.need_select"))
            return
        ok, msg = clipboard_store.remove_item(item_id)
        if not ok:
            notify_warn(_("clip.title"), msg)
            return
        self._reload()

    # ── 语言切换 ──
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(_("clip.title"))
        self.title_bar.set_title(_("app.title"))
        self._title_label.setText(_("clip.title"))
        self._sub_label.setText(_("clip.subtitle"))
        self.btn_text.setText(_("clip.add_text"))
        self.btn_image.setText(_("clip.add_image"))
        self.btn_files.setText(_("clip.add_files"))
        self.btn_test.setText(_("clip.test"))
        self.btn_test.setToolTip(_("clip.test_tip"))
        self.btn_delete.setText(_("clip.delete"))
        self.tip.setText(_("clip.tip"))
        self.btn_close.setText(_("clip.close"))
        self._reload()
