"""
启动 / 异常退出后的「选择性恢复」对话框

- 列出本次快照包含的全部待恢复设置项（分辨率 / ICC / 电源计划 / 等）
- 用户勾选要恢复的具体项，未勾选项跳过（保留待下次处理）
- 「恢复选中项」前二次确认，避免误改系统设置
- 也保留「全部恢复 / 放弃恢复 / 稍后处理」入口，兼容旧行为

所有真实系统写入都经由 core.snapshot 的 _apply，仅在用户点击确认后发生；
自动化测试须对 _apply 做 mock，绝不真实改动显示器 / ICC / 电源等。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QVBoxLayout, QHBoxLayout, QPushButton,
)

from core.snapshot import SnapshotStore
from core.config import Config
from core.logger import Logger
from core.i18n import _, tr, register_listener
from ui.dialog_frame import FramelessDialog, ConfirmDialog
from ui.notify import notify_warn


class RecoveryDialog(FramelessDialog):
    """恢复系统设置对话框：支持「只恢复勾选的项」。

    返回码（exec() 的返回值）：
        RESTORE_SELECTED / RESTORE_ALL / DISCARD 均为 Accepted 派生码；
        LATER 或关闭窗口返回 Rejected。
    无论哪种恢复路径，恢复结果都会写入 self.results（(名称, 是否成功, 说明) 列表）。
    """

    RESTORE_SELECTED = QDialog.Accepted + 10
    RESTORE_ALL = QDialog.Accepted + 11
    DISCARD = QDialog.Accepted + 12
    LATER = QDialog.Rejected

    def __init__(self, parent=None):
        super().__init__(parent, _("recovery.title"))
        self.results = None
        # 标题栏挂应用名，内容区大标题才是「恢复系统设置」
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(520, 420)
        # 窗口高度跟着待恢复条数走：只有 2 项时不该空出半屏灰框
        self.resize(600, 480)
        self.fit_to_content(600, 640, 400)
        self._build_ui()
        self._populate()

        # 复选框状态跟全局配置同步（关过提示的用户再手动打开时保持一致）
        self.cb_no_prompt.blockSignals(True)
        self.cb_no_prompt.setChecked(not bool(Config.get("restore_prompt", True)))
        self.cb_no_prompt.blockSignals(False)

        # 订阅语言切换：全局设置改语言后本对话框立即重翻
        register_listener(self._on_language_changed)

    # ── UI 构建 ──
    def _build_ui(self):
        content = self.content_layout
        self.set_heading(_("recovery.title"), _("recovery.info"))
        self._title_label = self.head_title
        self._info = self.head_subtitle

        self.list = QListWidget(self)
        self.list.setObjectName("RecoveryList")
        # 高度由 _populate 按条数算，这里只给下限，别让布局拉伸
        self.list.setMinimumHeight(96)
        content.addWidget(self.list)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.select_all = QPushButton(_("recovery.select_all"))
        self.select_none = QPushButton(_("recovery.select_none"))
        for btn in (self.select_all, self.select_none):
            btn.setObjectName("SecondaryButton")
            btn.setMinimumWidth(88)
        top.addWidget(self.select_all)
        top.addWidget(self.select_none)
        top.addStretch(1)
        content.addLayout(top)
        self.select_all.clicked.connect(lambda: self._set_all(True))
        self.select_none.clicked.connect(lambda: self._set_all(False))

        # ★ 第 82 轮：直接在这里给「别再弹了」的开关 —— 用户嫌它碍眼时
        #   不用先跑去全局设置找。勾上立即写配置（不管后面点哪个按钮）。
        self.cb_no_prompt = QCheckBox(_("recovery.no_prompt"))
        self.cb_no_prompt.setToolTip(_("recovery.no_prompt_tip"))
        self.cb_no_prompt.toggled.connect(self._on_no_prompt_toggled)
        content.addWidget(self.cb_no_prompt)

        # ── 底部按钮：左侧「先不动」，右侧两个恢复入口 ──
        self.b_later = QPushButton(_("recovery.later"))
        self.b_later.setMinimumWidth(90)
        self.b_later.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.b_later)

        self.b_discard = QPushButton(_("recovery.discard"))
        self.b_discard.setObjectName("DangerButton")
        self.b_discard.setMinimumWidth(96)
        self.b_discard.clicked.connect(self._on_discard)
        self.footer_layout.addWidget(self.b_discard)

        self.footer_layout.addStretch(1)

        self.b_all = QPushButton(_("recovery.restore_all"))
        self.b_all.setMinimumWidth(96)
        self.b_all.clicked.connect(self._on_restore_all)
        self.footer_layout.addWidget(self.b_all)

        self.b_sel = QPushButton(_("recovery.restore_selected"))
        self.b_sel.setObjectName("PrimaryButton")
        self.b_sel.setMinimumWidth(104)
        self.b_sel.setDefault(True)
        self.b_sel.clicked.connect(self._on_restore_selected)
        self.footer_layout.addWidget(self.b_sel)

    def _on_language_changed(self, code=None):
        self._retranslate()

    def _on_no_prompt_toggled(self, checked):
        """勾上「以后不再弹出」立即落配置：与全局设置页共用同一个键。"""
        Config.set("restore_prompt", not checked)
        Config.save()
        Logger.info(f"启动恢复提示：{'关闭' if checked else '开启'}")

    def _retranslate(self):
        self.setWindowTitle(_("recovery.title"))
        self.title_bar.set_title(_("app.title"))
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("recovery.title"))
        if getattr(self, "_info", None) is not None:
            self._info.setText(_("recovery.info"))
        self.select_all.setText(_("recovery.select_all"))
        self.select_none.setText(_("recovery.select_none"))
        self.b_sel.setText(_("recovery.restore_selected"))
        self.b_all.setText(_("recovery.restore_all"))
        self.b_discard.setText(_("recovery.discard"))
        self.b_later.setText(_("recovery.later"))
        self.cb_no_prompt.setText(_("recovery.no_prompt"))
        self.cb_no_prompt.setToolTip(_("recovery.no_prompt_tip"))
        self._populate()

    def _populate(self):
        """从 SnapshotStore 读取待恢复项，渲染为复选行（默认全选）。"""
        self.list.clear()
        for item in SnapshotStore.pending_items():
            row = QListWidgetItem()
            cb = QCheckBox(tr(
                "recovery.item_fmt",
                kind=item["kind_name"], name=item["name"], desc=item["desc"],
            ))
            cb.setChecked(True)
            self.list.addItem(row)
            self.list.setItemWidget(row, cb)
            row.setSizeHint(cb.sizeHint())
            row.setData(Qt.UserRole, item)

        # 列表高度贴住条数（单行约 26px）：条目少不留空洞，
        # 超过 8 行封顶，多出来的交给列表自己的滚动条
        visible = min(max(self.list.count(), 1), 8)
        self.list.setFixedHeight(visible * 26 + 12)

    def _set_all(self, checked):
        for i in range(self.list.count()):
            self.list.itemWidget(self.list.item(i)).setChecked(checked)

    def _checked_items(self):
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            cb = self.list.itemWidget(it)
            if cb.isChecked():
                out.append(it.data(Qt.UserRole))
        return out

    # ── 动作 ──
    def _on_restore_selected(self):
        items = self._checked_items()
        if not items:
            notify_warn(
                _("recovery.no_selection_title"),
                _("recovery.no_selection_body"))
            return
        names = "\n".join(
            tr("recovery.item_name_fmt",
               kind=it["kind_name"], name=it["name"]) for it in items
        )
        if not ConfirmDialog.ask(
            self, _("recovery.confirm_title"),
            tr("recovery.confirm_body", n=len(items), names=names),
            ok_text=_("recovery.restore_selected"),
            cancel_text=_("common.cancel"),
        ):
            return
        self.results = SnapshotStore.restore_selected(items)
        self.done(self.RESTORE_SELECTED)

    def _on_restore_all(self):
        if not ConfirmDialog.ask(
            self, _("recovery.confirm_all_title"),
            _("recovery.confirm_all_body"),
            ok_text=_("recovery.restore_all"),
            cancel_text=_("common.cancel"),
        ):
            return
        self.results = SnapshotStore.restore_all()
        self.done(self.RESTORE_ALL)

    def _on_discard(self):
        if not ConfirmDialog.ask(
            self, _("recovery.confirm_discard_title"),
            _("recovery.confirm_discard_body"),
            ok_text=_("recovery.discard"),
            cancel_text=_("common.cancel"),
            danger=True,
        ):
            return
        SnapshotStore.clear()
        self.results = None
        self.done(self.DISCARD)


def _ensure_app():
    """测试 / 非 GUI 上下文里确保有一个 QApplication 实例。"""
    return QApplication.instance() or QApplication([])
