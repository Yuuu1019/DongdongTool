"""
日志查看页面
"""

import os
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QTextEdit, QCheckBox, QMessageBox,
    QApplication
)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont

from ui.frost import CardFrame
from core.logger import Logger
from core.i18n import _, tr, register_listener
from ui.page_shell import PageShell, centered_row
from ui.dialog_frame import ConfirmDialog


class LogPage(QWidget):
    def __init__(self):
        super().__init__()
        self._last_content = ""
        self._build_ui()
        self._refresh()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._auto_refresh)
        self._timer.start(2000)

        # 进入页面后滚到底的子定时器：挂在 self 上，页面销毁自动停，
        # 不用静态 QTimer.singleShot（页面先销毁时回调会打到已删对象上）。
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.timeout.connect(self._scroll_to_bottom)
        # ★ 订阅语言切换：切英文后本页即时重翻（全界面中英文切换，第 41 轮）
        register_listener(self._on_language_changed)

    def _build_ui(self):
        # 日志页需要正文占满剩余高度，所以不要滚动区（scrollable=False）
        shell = PageShell(self, scrollable=False)
        shell.add_header(_("log.title"), _("log.subtitle"))
        layout = shell.layout
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        # 工具条：状态一行居中，按钮一行居中
        toolbar = CardFrame()
        toolbar.setObjectName("Card")
        tb_layout = QVBoxLayout(toolbar)
        tb_layout.setContentsMargins(16, 12, 16, 12)
        tb_layout.setSpacing(10)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("HintText")
        self.lbl_status.setAlignment(Qt.AlignCenter)
        tb_layout.addWidget(self.lbl_status)

        self.cb_auto = QCheckBox(_("log.auto_refresh"))
        self.cb_auto.setChecked(True)

        self.btn_refresh = QPushButton(_("log.refresh"))
        self.btn_refresh.clicked.connect(self._refresh)

        self.btn_open = QPushButton(_("log.open_folder"))
        self.btn_open.clicked.connect(lambda: Logger.open_folder())

        self.btn_copy = QPushButton(_("log.copy_all"))
        self.btn_copy.clicked.connect(self._copy_all)

        self.btn_clear = QPushButton(_("log.clear_today"))
        self.btn_clear.setObjectName("DangerButton")
        self.btn_clear.clicked.connect(self._clear_today)

        tb_layout.addLayout(centered_row(
            self.cb_auto, self.btn_refresh, self.btn_open, self.btn_copy, self.btn_clear
        ))

        layout.addWidget(toolbar)

        # 日志显示（撑满剩余高度）
        self.text_edit = QTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setFont(QFont("Consolas", 10))
        self.text_edit.setMinimumHeight(320)
        layout.addWidget(self.text_edit, 1)

    def showEvent(self, event):
        """进入日志页：先刷新一次，再把视图定位到最底部的最新日志。

        必须延后到事件循环下一拍：页面首次显示前布局未完成，
        滚动条 maximum 还是 0，当场 setValue 滚不动，会停在顶部。
        """
        super().showEvent(event)
        self._refresh()
        self._scroll_timer.start(0)

    def _scroll_to_bottom(self):
        sb = self.text_edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _auto_refresh(self):
        if self.cb_auto.isChecked():
            self._refresh()

    def _refresh(self):
        content = Logger.read_today()
        if content == self._last_content:
            self._update_status()
            return
        self._last_content = content

        scrollbar = self.text_edit.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 10

        self.text_edit.setPlainText(content)

        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())

        self._update_status()

    def _update_status(self):
        content = self._last_content
        lines = content.count("\n") + (1 if content else 0)
        self.lbl_status.setText(
            tr("log.lines", n=lines, file=Logger.current_file)
        )

    def _copy_all(self):
        QApplication.clipboard().setText(self.text_edit.toPlainText())
        self.lbl_status.setText(_("log.copied"))

    def _clear_today(self):
        if not ConfirmDialog.ask(
            self,
            _("log.confirm_clear_title"),
            _("log.confirm_clear_body"),
            ok_text=_("common.clear"),
            cancel_text=_("common.cancel"),
            danger=True,
        ):
            return
        path = Logger.current_file
        if not path:
            # 日志未初始化（没有今日文件）时如实告知，不假装成功
            self.lbl_status.setText(_("log.clear_no_file"))
            return
        try:
            os.remove(path)
        except FileNotFoundError:
            # 文件已不在（如被手动删除）——如实报告，不静默
            self.lbl_status.setText(_("log.clear_missing"))
            return
        except OSError as e:
            # 删除失败必须让用户看到，绝不做静默的假清空；
            # 原始细节进内部日志，界面只留小白可懂的一句话
            Logger.error(f"清空今日日志失败：{e!r}")
            self.lbl_status.setText(_("log.clear_failed"))
            return
        self._last_content = ""
        Logger.info("（日志已被用户清空）")
        self._refresh()

    # ══════ 语言切换：即时重翻本页静态文案 ══════
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """语言切换后刷新本页所有静态文字（已打开页面即时更新）。"""
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("log.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("log.subtitle"))
        self.cb_auto.setText(_("log.auto_refresh"))
        self.btn_refresh.setText(_("log.refresh"))
        self.btn_open.setText(_("log.open_folder"))
        self.btn_copy.setText(_("log.copy_all"))
        self.btn_clear.setText(_("log.clear_today"))
        # 状态栏：若显示的是「共 N 行」这类静态文案则重翻；
        # 运行时的复制/清空结果提示不重翻（瞬态）。
        self._update_status()