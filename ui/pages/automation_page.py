"""
自动化页面
"""

import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QListWidgetItem, QDialog,
    QMessageBox, QFileDialog
)
from ui import theme
from PySide6.QtCore import Qt, QSize, Signal

from core import automation_export
from core import runner_export
from core.profile import (
    ProfileManager, get_action_name, get_action_display_param,
    resolve_action_list,
)
from core.detector import ProcessDetector
from core.executor import ActionExecutor
from core.notifier import Notifier
from core.config import Config, CONFIG_VERSION
from core.logger import Logger
from core.snapshot import SnapshotStore
from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
from ui.dialogs.action_dialog import ActionDialog, validate_action_list
from ui.dialogs.export_script_dialog import ExportScriptDialog
from ui.dialogs.import_preview_dialog import ImportPreviewDialog
from ui.page_shell import PageShell, SectionCard, FormGrid, centered_row
from ui.widgets import NoWheelComboBox, InnerScrollList
from ui.dialog_frame import ChoiceDialog, InputDialog, ConfirmDialog, ConfirmGlyph
from ui.notify import notify_info, notify_warn, notify_error
from core.i18n import _, tr, register_listener


# ★ 只保留 4 个选项，"推荐"挪到 3 秒
INTERVAL_OPTIONS = [
    ("automation.interval_1", 1),
    ("automation.interval_3", 3),
    ("automation.interval_5", 5),
    ("automation.interval_10", 10),
]

DEFAULT_INTERVAL = 3


class AutomationPage(QWidget):
    # ★ 监控启停广播给外壳（侧栏状态灯 / 档案卡要用）。
    #   页面只管自己的按钮状态，外壳想知道"现在在不在监控"只能靠信号，
    #   让外壳去读 self._monitoring 属于跨层偷状态。
    monitor_state_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self._monitoring = False
        self._detector = None
        self._executor = None
        self._editing_list = "enter"   # "enter" / "exit"
        self._pending = []   # 执行器忙时排队的触发：(pid, actions, reason, is_entry)
        # ★ 所有执行器的存活引用：QThread 的 run() 在 finished_all 信号之后
        #   还会继续收尾，若此时 Python 引用归零会销毁运行中的线程导致崩溃
        self._all_executors = []
        self._fail_boxes = []   # 正打开的「动作失败」弹窗（中止时需关闭）

        self._build_ui()
        self.refresh_profiles()
        # ★ 订阅语言切换：切英文后本页即时重翻（全界面中英文切换，第 41 轮）
        register_listener(self._on_language_changed)

    def _spawn_executor(self, actions, silent, profile_name,
                        exit_after_complete, done_handler,
                        profile_id=None, auto_restore=False):
        """创建执行器并管理生命周期；返回执行器"""
        ex = ActionExecutor(
            actions, silent=silent, profile_name=profile_name,
            exit_after_complete=exit_after_complete,
            profile_id=profile_id, auto_restore=auto_restore,
        )
        self._executor = ex
        self._all_executors.append(ex)
        ex.finished.connect(lambda: self._release_executor(ex))
        ex.progress.connect(self._on_exec_progress)
        ex.finished_one.connect(self._on_exec_one)
        ex.finished_all.connect(done_handler)
        ex.summary_ready.connect(self._on_summary_ready)
        ex.request_exit.connect(self._on_executor_request_exit)
        ex.decision_required.connect(
            lambda name, msg, e=ex: self._on_decision_required(e, name, msg)
        )
        return ex

    def _release_executor(self, ex):
        """线程真正结束后才释放引用"""
        if ex in self._all_executors:
            self._all_executors.remove(ex)

    def _build_ui(self):
        shell = PageShell(self)
        shell.add_header(_("automation.title"), _("automation.subtitle"))
        layout = shell.layout
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        # ══════ 档案区 ══════
        profile_card = SectionCard(
            _("automation.profile_card"), _("automation.profile_card_hint")
        )
        self._card_profile = profile_card
        pc_layout = profile_card.body
        pc_layout.setSpacing(10)

        self.profile_combo = NoWheelComboBox()
        # 允许被压缩：窄窗口下固定 300 会把「删除」按钮挤出可视区
        self.profile_combo.setMinimumWidth(120)
        self.profile_combo.setMaximumWidth(300)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)

        self.btn_new = QPushButton(_("automation.new_profile"))
        self.btn_new.clicked.connect(self._on_new_profile)

        self.btn_settings = QPushButton(_("automation.profile_settings"))
        self.btn_settings.clicked.connect(self._on_profile_settings)

        self.btn_rename = QPushButton(_("automation.rename"))
        self.btn_rename.clicked.connect(self._on_rename_profile)

        self.btn_del_profile = QPushButton(_("automation.delete_profile"))
        self.btn_del_profile.setObjectName("DangerButton")
        self.btn_del_profile.clicked.connect(self._on_delete_profile)

        # ★ 拆成两行：标签+下拉一行，四个操作按钮一行。
        #   原来六个控件挤一行，卡片最小宽度 636px，窗口必须 980 才不出现横向
        #   滚动条 —— 125% 笔记本上等于逼着用户开大窗。拆行后最小宽度降到
        #   三百多，小屏也能完整显示。
        self.lbl_profile = QLabel(_("automation.profile"))
        self.lbl_profile.setObjectName("FormLabel")
        pc_layout.addLayout(centered_row(self.lbl_profile, self.profile_combo))
        pc_layout.addLayout(centered_row(
            self.btn_new, self.btn_settings, self.btn_rename, self.btn_del_profile,
        ))

        layout.addWidget(profile_card)

        # ══════ 动作列表 ══════
        action_card = SectionCard(
            _("automation.action_list"), _("automation.action_list_hint")
        )
        self._card_action = action_card

        # ★ 进入 / 退出动作切换
        self.btn_enter_list = QPushButton(_("automation.enter_actions"))
        self.btn_enter_list.setCheckable(True)
        self.btn_enter_list.setChecked(True)
        self.btn_enter_list.clicked.connect(
            lambda: self._switch_action_list("enter")
        )

        self.btn_exit_list = QPushButton(_("automation.exit_actions"))
        self.btn_exit_list.setCheckable(True)
        self.btn_exit_list.clicked.connect(
            lambda: self._switch_action_list("exit")
        )

        action_card.body.addLayout(
            centered_row(self.btn_enter_list, self.btn_exit_list)
        )

        # InnerScrollList：鼠标在列表里滚动时只滚列表，滚到底也不再带动整页
        self.action_list = InnerScrollList()
        self.action_list.setMinimumHeight(220)
        self.action_list.itemDoubleClicked.connect(lambda _: self._on_edit_action())
        action_card.body.addWidget(self.action_list)

        # 列表级友好提示（冲突 / 注意事项），默认隐藏
        self.warning_label = QLabel("")
        self.warning_label.setWordWrap(True)
        self.warning_label.setAlignment(Qt.AlignHCenter)
        theme.tone(self.warning_label, "warn", 12, extra="padding: 4px 2px;")
        self.warning_label.hide()
        action_card.body.addWidget(self.warning_label)

        self.btn_add_a = QPushButton(_("automation.add_action"))
        self.btn_add_a.setObjectName("PrimaryButton")
        self.btn_add_a.clicked.connect(self._on_add_action)

        self.btn_edit_a = QPushButton(_("automation.edit_action"))
        self.btn_edit_a.clicked.connect(self._on_edit_action)

        self.btn_up = QPushButton(_("automation.move_up"))
        self.btn_up.setToolTip(_("automation.move_up_tip"))
        self.btn_up.clicked.connect(self._on_move_up)

        self.btn_down = QPushButton(_("automation.move_down"))
        self.btn_down.setToolTip(_("automation.move_down_tip"))
        self.btn_down.clicked.connect(self._on_move_down)

        self.btn_del_action = QPushButton(_("automation.delete_action"))
        self.btn_del_action.setObjectName("DangerButton")
        self.btn_del_action.setToolTip(_("automation.delete_action_tip"))
        self.btn_del_action.clicked.connect(self._on_delete_selected)

        self.btn_test = QPushButton(_("automation.test_run"))
        self.btn_test.clicked.connect(self._on_test_run)

        self.btn_abort = QPushButton(_("automation.stop_exec"))
        self.btn_abort.setObjectName("DangerButton")
        self.btn_abort.setEnabled(False)
        self.btn_abort.clicked.connect(self._on_abort_exec)

        # ★ 七个按钮拆两行：原来一行排下来最小宽度 594px，整页在 760 宽的窗口里
        #   横向溢出（125% 笔记本上右侧按钮直接被裁）。编辑类一行、执行类一行。
        # ★ 第 202 轮：侧栏改悬浮岛后内容区窄了约 40px，五行按钮行拆成 3+2，
        #   否则 760 宽窗口自动化页会横向溢出。
        action_card.body.addLayout(centered_row(
            self.btn_add_a, self.btn_edit_a, self.btn_del_action,
        ))
        action_card.body.addLayout(centered_row(
            self.btn_up, self.btn_down,
        ))
        action_card.body.addLayout(centered_row(self.btn_test, self.btn_abort))

        layout.addWidget(action_card)

        # ══════ 执行控制 ══════
        exec_card = SectionCard()

        self.btn_start = QPushButton(_("automation.start_monitor"))
        self.btn_start.setObjectName("PrimaryButton")
        self.btn_start.setFixedSize(150, 38)
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self._on_start_monitor)

        self.btn_stop = QPushButton(_("automation.stop_monitor"))
        self.btn_stop.setFixedSize(130, 38)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop_monitor)

        exec_card.body.addLayout(centered_row(self.btn_start, self.btn_stop))

        # ★ 检测间隔下拉框（图六：未展开时滚轮不得误改选项）
        self.combo_interval = NoWheelComboBox()
        self.combo_interval.setFixedWidth(150)
        for key, value in INTERVAL_OPTIONS:
            self.combo_interval.addItem(_(key), value)

        # 读取保存的值；找不到就选 3 秒
        cur_interval = Config.get("check_interval", DEFAULT_INTERVAL)
        matched = False
        for i, (_k, v) in enumerate(INTERVAL_OPTIONS):
            if v == cur_interval:
                self.combo_interval.setCurrentIndex(i)
                matched = True
                break
        if not matched:
            for i, (_k, v) in enumerate(INTERVAL_OPTIONS):
                if v == DEFAULT_INTERVAL:
                    self.combo_interval.setCurrentIndex(i)
                    break
            # 同步到 config（把旧的 2 秒覆盖成 3）
            Config.set("check_interval", DEFAULT_INTERVAL)
            Config.save()

        self.combo_interval.currentIndexChanged.connect(self._on_interval_changed)

        self.lbl_interval = QLabel(_("automation.check_interval"))
        self.lbl_interval.setObjectName("FormLabel")
        exec_card.body.addLayout(centered_row(self.lbl_interval, self.combo_interval))

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
        theme.tone(self.status_label, "muted", 13)
        exec_card.body.addWidget(self.status_label)
        # 初始状态：监控未启动（用 key 记录，便于语言切换重翻）
        self._set_status("automation.status_idle", "muted", bold=False)

        layout.addWidget(exec_card)

        # ══════ 配置与脚本（导出 / 导入 / 导出独立脚本）══════
        io_card = SectionCard(
            _("automation.io_card"),
            _("automation.io_card_hint"),
        )
        self._card_io = io_card

        self.btn_export_script = QPushButton(_("automation.export_script"))
        self.btn_export_script.setObjectName("PrimaryButton")
        self.btn_export_script.setToolTip(
            _("automation.export_script_tip")
        )
        self.btn_export_script.clicked.connect(self._on_export_script)

        self.btn_export_config = QPushButton(_("automation.export_config"))
        self.btn_export_config.setToolTip(_("automation.export_config_tip"))
        self.btn_export_config.clicked.connect(self._on_export_config)

        self.btn_import_config = QPushButton(_("automation.import_config"))
        self.btn_import_config.setToolTip(_("automation.import_config_tip"))
        self.btn_import_config.clicked.connect(self._on_import_config)

        io_card.body.addLayout(centered_row(
            self.btn_export_script, self.btn_export_config, self.btn_import_config,
        ))

        # 暂不支持清单从能力矩阵动态生成（第 36 轮）：曾把 ICC 写死在
        # 「不支持」里，第 31 轮 icc 放行后文案过期=反向不诚实。
        self._export_unsupported = runner_export.export_unsupported_names()
        if self._export_unsupported:
            hint_text = tr(
                "automation.export_hint_unsupported",
                list="、".join(self._export_unsupported),
            )
        else:
            hint_text = _("automation.export_hint_all")
        self.label_export_hint = QLabel(hint_text)
        io_hint = self.label_export_hint
        io_hint.setObjectName("HintText")
        io_hint.setWordWrap(True)
        io_hint.setAlignment(Qt.AlignHCenter)
        io_card.body.addWidget(io_hint)

        layout.addWidget(io_card)
        layout.addStretch()

    # ══════ 语言切换：即时重翻本页静态文案 ══════
    def _set_status(self, key, color, bold=True):
        """用翻译 key 设置状态文案，并记录当前状态供语言切换重翻。"""
        self._status_key = key
        self._status_color = color
        self._status_bold = bold
        self._status_action = None
        self.status_label.setText(tr(key))
        theme.tone(self.status_label, color, 13, bold=bold)

    def _action_running_text(self, name, reason, is_entry):
        """把 detector 的中文事件名与进入/退出映射成当前语言的状态行。

        reason 仍是 core.detector 发出的中文协议数据（"已启动"/"已关闭"），
        只在显示层翻译；未知原因原样透出，绝不吐 key 名。
        """
        reason_key = {
            "已启动": "automation.reason_started",
            "已关闭": "automation.reason_closed",
        }.get(reason)
        reason_text = _(reason_key) if reason_key else reason
        kind_text = (
            _("automation.kind_entry") if is_entry else _("automation.kind_exit")
        )
        return tr(
            "automation.status_action_running",
            name=name, reason=reason_text, kind=kind_text,
        )

    def _set_status_action_running(self, name, reason, is_entry):
        """记语义参数（不是翻译结果），切语言时按新语言重新渲染。

        外观沿用上一个状态（与原 _set_status_raw 的视觉行为一致，不重置颜色/字重）。
        """
        self._status_key = "automation.status_action_running"
        self._status_action = (name, reason, is_entry)
        self.status_label.setText(
            self._action_running_text(name, reason, is_entry)
        )

    def _set_status_raw(self, text):
        """设置完全动态的运行时状态文案（不参与语言切换重翻）。"""
        self._status_key = None
        self._status_action = None
        self.status_label.setText(text)

    def _rebuild_interval_combo(self):
        """语言切换时重建检测间隔下拉项（保留当前选中的值）。"""
        self.combo_interval.blockSignals(True)
        cur = self.combo_interval.currentData()
        self.combo_interval.clear()
        for key, value in INTERVAL_OPTIONS:
            self.combo_interval.addItem(_(key), value)
        if cur is not None:
            idx = self.combo_interval.findData(cur)
            if idx >= 0:
                self.combo_interval.setCurrentIndex(idx)
        self.combo_interval.blockSignals(False)

    def _rebuild_export_hint(self):
        """语言切换时重建导出提示文案。"""
        if self._export_unsupported:
            self.label_export_hint.setText(
                tr("automation.export_hint_unsupported",
                   list="、".join(self._export_unsupported))
            )
        else:
            self.label_export_hint.setText(_("automation.export_hint_all"))

    def _on_language_changed(self, code=None):
        # 本页无语言下拉，直接重翻静态文案
        self._retranslate()

    def _retranslate(self):
        """语言切换后刷新本页所有静态文字（已打开页面即时更新）。"""
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("automation.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("automation.subtitle"))
        self._card_profile.title_label.setText(_("automation.profile_card"))
        self._card_profile.subtitle_label.setText(_("automation.profile_card_hint"))
        self._card_action.title_label.setText(_("automation.action_list"))
        self._card_action.subtitle_label.setText(_("automation.action_list_hint"))
        self._card_io.title_label.setText(_("automation.io_card"))
        self._card_io.subtitle_label.setText(_("automation.io_card_hint"))
        self.btn_new.setText(_("automation.new_profile"))
        self.btn_settings.setText(_("automation.profile_settings"))
        self.btn_rename.setText(_("automation.rename"))
        self.btn_del_profile.setText(_("automation.delete_profile"))
        self.lbl_profile.setText(_("automation.profile"))
        self.btn_enter_list.setText(_("automation.enter_actions"))
        self.btn_exit_list.setText(_("automation.exit_actions"))
        self.btn_add_a.setText(_("automation.add_action"))
        self.btn_edit_a.setText(_("automation.edit_action"))
        self.btn_up.setText(_("automation.move_up"))
        self.btn_up.setToolTip(_("automation.move_up_tip"))
        self.btn_down.setText(_("automation.move_down"))
        self.btn_down.setToolTip(_("automation.move_down_tip"))
        self.btn_del_action.setText(_("automation.delete_action"))
        self.btn_del_action.setToolTip(_("automation.delete_action_tip"))
        self.btn_test.setText(_("automation.test_run"))
        self.btn_abort.setText(_("automation.stop_exec"))
        self.btn_start.setText(_("automation.start_monitor"))
        self.btn_stop.setText(_("automation.stop_monitor"))
        self.lbl_interval.setText(_("automation.check_interval"))
        self.btn_export_script.setText(_("automation.export_script"))
        self.btn_export_script.setToolTip(_("automation.export_script_tip"))
        self.btn_export_config.setText(_("automation.export_config"))
        self.btn_export_config.setToolTip(_("automation.export_config_tip"))
        self.btn_import_config.setText(_("automation.import_config"))
        self.btn_import_config.setToolTip(_("automation.import_config_tip"))
        self._rebuild_interval_combo()
        self._rebuild_export_hint()
        # 动作行文字含类型名与参数摘要（均走 i18n），必须重建才换语言；
        # refresh_actions 只读内存中的档案数据，不查进程、不碰系统，可安全重跑。
        prev_row = self.action_list.currentRow()
        self.refresh_actions()
        if 0 <= prev_row < self.action_list.count():
            self.action_list.setCurrentRow(prev_row)
        # 状态栏：静态状态就地重翻；「动作执行中…」按记录的语义参数重新渲染
        if getattr(self, "_status_action", None):
            self._set_status_action_running(*self._status_action)
        elif getattr(self, "_status_key", None) is not None:
            self._set_status(
                self._status_key, self._status_color, bold=self._status_bold
            )

    # ══════ 检测间隔变更 ══════
    def _on_interval_changed(self, idx):
        if idx < 0:
            return
        value = self.combo_interval.itemData(idx)
        Config.set("check_interval", value)
        Config.save()

        if self._detector:
            self._detector.set_interval(value)

    # ══════ 档案操作 ══════
    def refresh_profiles(self):
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()

        profiles = ProfileManager.get_all()
        current = ProfileManager.get_current()

        for p in profiles:
            self.profile_combo.addItem(p.name, p.id)

        if current:
            idx = self.profile_combo.findData(current.id)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)

        self.profile_combo.blockSignals(False)
        self.refresh_actions()

    def refresh_actions(self):
        self.action_list.clear()
        profile = ProfileManager.get_current()
        if not profile:
            return

        actions = self._current_actions(profile)

        for idx, action in enumerate(actions):
            name = get_action_name(action.get("type", ""))
            param = get_action_display_param(action)

            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 42))
            self.action_list.addItem(item)

            row = QWidget()
            row.setStyleSheet("background: transparent;")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 0, 4, 0)
            row_layout.setSpacing(8)

            label = QLabel(f"{idx + 1}. {name}    {param}")
            theme.tone(label, "text", 13, extra="background: transparent;")
            label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            row_layout.addWidget(label)
            row_layout.addStretch()

            btn_del = QPushButton("×")
            btn_del.setFixedSize(26, 26)
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.setObjectName("RowDeleteBtn")
            btn_del.clicked.connect(lambda checked=False, i=idx: self._quick_delete_action(i))
            row_layout.addWidget(btn_del)

            self.action_list.setItemWidget(item, row)

        # 列表级冲突 / 注意事项提示（小白友好）
        self._refresh_warnings()

    # ══════ 进入 / 退出动作列表切换 ══════
    def _switch_action_list(self, which):
        self._editing_list = which
        self.btn_enter_list.setChecked(which == "enter")
        self.btn_exit_list.setChecked(which == "exit")
        self.refresh_actions()

    def _current_actions(self, profile=None):
        """返回当前编辑列表对应的动作 list"""
        profile = profile or ProfileManager.get_current()
        if not profile:
            return []
        if self._editing_list == "exit":
            return profile.exit_actions
        return profile.actions

    def _on_profile_changed(self, idx):
        if idx < 0:
            return
        pid = self.profile_combo.itemData(idx)
        if pid:
            ProfileManager.set_current(pid)
            self.refresh_actions()
            if self._monitoring:
                self._update_detector_profiles()

    def _on_new_profile(self):
        # 默认名 "新档案" 是写进配置的用户数据，不随界面语言变（见 i18n 边界）
        name, ok = InputDialog.get_text(
            self,
            _("automation.new_profile_title"),
            _("automation.new_profile_label"),
            text="新档案",
        )
        if ok and name.strip():
            p = ProfileManager.create(name.strip())
            ProfileManager.set_current(p.id)
            self.refresh_profiles()

    def _on_profile_settings(self):
        profile = ProfileManager.get_current()
        if not profile:
            return
        dlg = ProfileSettingsDialog(profile, self)
        if dlg.exec():
            ProfileManager.update(profile)
            self.refresh_profiles()
            if self._monitoring:
                self._update_detector_profiles()

    def _on_rename_profile(self):
        profile = ProfileManager.get_current()
        if not profile:
            return
        name, ok = InputDialog.get_text(
            self,
            _("automation.rename_title"),
            _("automation.rename_label"),
            text=profile.name,
        )
        if ok and name.strip():
            profile.name = name.strip()
            ProfileManager.update(profile)
            self.refresh_profiles()

    def _on_delete_profile(self):
        profile = ProfileManager.get_current()
        if not profile:
            return
        if not ConfirmDialog.ask(
            self,
            _("automation.title_confirm_delete"),
            tr("automation.confirm_delete_profile", name=profile.name),
            ok_text=_("common.delete"),
            cancel_text=_("common.cancel"),
            danger=True,
        ):
            return
        if not ProfileManager.delete(profile.id):
            notify_warn(

                _("automation.title_hint"),
                _("automation.keep_one_profile"),
            )
            return
        self.refresh_profiles()

    # ══════ 动作操作 ══════
    def _on_add_action(self):
        profile = ProfileManager.get_current()
        if not profile:
            return
        dlg = ActionDialog(None, self)
        if dlg.exec():
            action = dlg.get_action()
            self._current_actions(profile).append(action)
            ProfileManager.update(profile)
            self.refresh_actions()

    def _on_edit_action(self):
        row = self.action_list.currentRow()
        if row < 0:
            notify_info(
                _("automation.title_hint"),
                _("automation.select_row_first"),
            )
            return
        profile = ProfileManager.get_current()
        if not profile:
            return
        actions = self._current_actions(profile)
        if row >= len(actions):
            return
        old_action = actions[row]
        dlg = ActionDialog(old_action, self)
        if dlg.exec():
            new_action = dlg.get_action()
            actions[row] = new_action
            ProfileManager.update(profile)
            self.refresh_actions()

    def _quick_delete_action(self, idx):
        profile = ProfileManager.get_current()
        if not profile:
            return
        actions = self._current_actions(profile)
        if idx < 0 or idx >= len(actions):
            return
        del actions[idx]
        ProfileManager.update(profile)
        self.refresh_actions()

    # ══════ 动作排序 / 显式删除（易用性入口） ══════
    def _on_move_up(self):
        row = self.action_list.currentRow()
        if row < 0:
            notify_info(
                _("automation.title_hint"),
                _("automation.select_up_first"),
            )
            return
        profile = ProfileManager.get_current()
        actions = self._current_actions(profile)
        if row <= 0 or row >= len(actions):
            return
        actions[row - 1], actions[row] = actions[row], actions[row - 1]
        ProfileManager.update(profile)
        self.refresh_actions()
        self.action_list.setCurrentRow(row - 1)

    def _on_move_down(self):
        row = self.action_list.currentRow()
        if row < 0:
            notify_info(
                _("automation.title_hint"),
                _("automation.select_down_first"),
            )
            return
        profile = ProfileManager.get_current()
        actions = self._current_actions(profile)
        if row < 0 or row >= len(actions) - 1:
            return
        actions[row + 1], actions[row] = actions[row], actions[row + 1]
        ProfileManager.update(profile)
        self.refresh_actions()
        self.action_list.setCurrentRow(row + 1)

    def _on_delete_selected(self):
        row = self.action_list.currentRow()
        if row < 0:
            notify_info(
                _("automation.title_hint"),
                _("automation.select_delete_first"),
            )
            return
        if not ConfirmDialog.ask(
            self,
            _("automation.title_confirm_delete"),
            _("automation.confirm_delete_action"),
            ok_text=_("common.delete"),
            cancel_text=_("common.cancel"),
            danger=True,
        ):
            return
        profile = ProfileManager.get_current()
        actions = self._current_actions(profile)
        if 0 <= row < len(actions):
            del actions[row]
            ProfileManager.update(profile)
            self.refresh_actions()

    def _refresh_warnings(self):
        """根据当前动作列表显示小白友好的冲突提示（不阻塞保存）。"""
        profile = ProfileManager.get_current()
        if not profile:
            self.warning_label.hide()
            return
        actions = self._current_actions(profile)
        warnings = validate_action_list(actions)
        if warnings:
            self.warning_label.setText("⚠ " + "　".join(warnings))
            self.warning_label.show()
        else:
            self.warning_label.hide()

    # ══════ 汇总通知（主线程槽） ══════
    def _on_summary_ready(self, title, body, duration, icon):
        Notifier.notify(body, title=title, duration=duration, icon=icon)

    # ══════ 测试执行（静默，测试当前显示的列表） ══════
    def _on_test_run(self):
        profile = ProfileManager.get_current()
        actions = self._current_actions(profile)
        if not profile or not actions:
            notify_info(
                 _("automation.title_hint"), _("automation.no_actions")
            )
            return

        if self._executor and self._executor.isRunning():
            notify_info(
                 _("automation.title_hint"), _("automation.busy_running")
            )
            return

        self.btn_test.setEnabled(False)
        self.btn_abort.setEnabled(True)
        self._set_status("automation.status_testing", "accent")

        ex = self._spawn_executor(
            actions, silent=True, profile_name=profile.name,
            exit_after_complete=False, done_handler=self._on_exec_all,
            profile_id=profile.id, auto_restore=False,
        )
        ex.start()

    def _on_abort_exec(self):
        if self._executor and self._executor.isRunning():
            self._executor.stop()
            for box in list(self._fail_boxes):
                box.reject()
            self._set_status_raw(_("automation.status_stopping"))

    def _on_decision_required(self, ex, name, msg):
        """动作失败：让用户选择继续（跳过此项）还是停止；执行器正在工作线程等待"""
        if not ex.isRunning():
            ex.submit_decision("stop")
            return

        dlg = ConfirmDialog(
            self,
            _("automation.fail_title"),
            tr("automation.fail_text", name=name),
            ok_text=_("automation.fail_skip"),
            cancel_text=_("automation.fail_stop"),
            informative=tr("automation.fail_body", msg=msg),
            kind=ConfirmGlyph.KIND_WARNING,
            # 原来的默认按钮是「跳过此项」：保持，只是外壳换成自绘
            default_ok=True,
        )
        self._fail_boxes.append(dlg)
        try:
            decision = "skip" if dlg.exec() == QDialog.Accepted else "stop"
        finally:
            if dlg in self._fail_boxes:
                self._fail_boxes.remove(dlg)
        ex.submit_decision(decision)

    def _on_exec_progress(self, msg):
        self._set_status_raw(f"● {msg}")

    def _on_exec_one(self, name, ok, msg):
        icon = "✓" if ok else "✗"
        # ★ 走 Logger 而不是 print：GBK 控制台下 ✓/✗ 会导致
        #   UnicodeEncodeError 崩溃，打断后面的通知
        (Logger.info if ok else Logger.error)(f"  [{icon}] {name}：{msg}")
        # ★ 「每个动作完成后弹窗提醒」：仅监控触发时生效。
        #   小提示从固定 3 秒改为按内容自适应（默认 6 秒起），否则一眨眼就没了。
        if (self._executor and not self._executor.silent
                and Config.get("notify_each_action", True)):
            Notifier.notify(
                msg, title=f"{icon} {name}", icon=icon
            )

    def _on_exec_all(self):
        self.btn_test.setEnabled(True)
        self.btn_abort.setEnabled(False)
        self._set_status("automation.status_test_done", "ok")

    # ══════ 配置导出 / 导入 / 导出脚本 ══════
    @staticmethod
    def _default_export_dir():
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        return desktop if os.path.isdir(desktop) else os.path.expanduser("~")

    def _on_export_config(self):
        """导出自动化规则（JSON）。只写文件，不做任何执行。"""
        profiles = ProfileManager.get_all()
        if not profiles:
            notify_info(
                
                _("automation.no_export_rules_title"),
                _("automation.no_export_rules_body"),
            )
            return

        current = ProfileManager.get_current()
        all_label = tr("automation.export_scope_all", n=len(profiles))
        one_label = (
            tr("automation.export_scope_one", name=current.name)
            if current else _("automation.export_scope_one_plain")
        )
        choice, ok = ChoiceDialog.get_item(
            self,
            _("automation.export_range_title"),
            _("automation.export_range_label"),
            [all_label, one_label], 0, False
        )
        if not ok:
            return

        selected = None if choice == all_label else ([current.id] if current else [])
        payload = automation_export.build_export(
            profiles, selected_ids=selected, app_config_version=CONFIG_VERSION
        )
        if not payload["rules"]:
            notify_warn(
                
                _("automation.no_export_content_title"),
                _("automation.no_export_content_body"),
            )
            return

        suggested = os.path.join(self._default_export_dir(),
                                 automation_export.default_export_name())
        # ★ 变量名不能用 `_`：本函数后面还要调 _() 取文案，被遮蔽会 TypeError
        path, _selected_filter = QFileDialog.getSaveFileName(
            self, _("automation.export_config_title"), suggested,
            _("automation.file_filter_json"),
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"

        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(automation_export.to_json_text(payload))
        except Exception as e:  # noqa: BLE001
            Logger.error(f"导出配置失败：{e}")
            notify_error(
                 _("automation.export_failed_title"),
                tr("automation.export_write_failed", err=e),
            )
            return

        scope_text = (
            _("automation.scope_all") if payload["scope"] == "all"
            else _("automation.scope_current")
        )
        stripped = payload.get("stripped_fields") or []
        extra = (
            tr("automation.stripped_fields", fields="、".join(stripped))
            if stripped else ""
        )
        notify_info(
             _("automation.export_done_title"),
            tr("automation.export_done_body",
               n=payload["rule_count"], scope=scope_text, path=path, extra=extra),
        )
        Logger.info(f"导出自动化配置：{path}（{payload['rule_count']} 条）")

    def _on_import_config(self):
        """导入自动化规则：先预览，再按用户选择的重名策略落地。"""
        # ★ 同样不能用 `_` 接过滤串（后面要调 _()）
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, _("automation.import_config_title"), self._default_export_dir(),
            _("automation.file_filter_json"),
        )
        if not path:
            return

        parsed = automation_export.load_file(path)
        if not parsed["ok"]:
            notify_warn(
                 _("automation.import_invalid_title"),
                tr("automation.import_invalid_body",
                   errors="\n· ".join(parsed["errors"][:6])),
            )
            return

        existing = [p.to_dict() for p in ProfileManager.get_all()]
        dlg = ImportPreviewDialog(parsed, existing, self)
        if not dlg.exec():
            return

        plan = automation_export.plan_import(
            parsed["rules"], existing, policy=dlg.selected_policy(),
            next_profile_id=Config.get("next_profile_id", 1),
        )
        result = automation_export.import_into_config(Config, plan)

        if result["ok"]:
            self.refresh_profiles()
            backup = result.get("backup")
            backup_text = (
                tr("automation.import_backup", name=os.path.basename(backup))
                if backup else ""
            )
            notify_info(
                 _("automation.import_done_title"),
                tr("automation.import_done_body",
                   msg=result["message"], backup=backup_text),
            )
            Logger.info(f"导入自动化配置：{path} → {result['message']}")
        else:
            notify_error(
                 _("automation.import_failed_title"), result["message"]
            )

    def _on_export_script(self):
        """导出独立运行脚本（.bat + 轻量运行器 + 规则文件）。"""
        profile = ProfileManager.get_current()
        if not profile:
            notify_info(
                
                _("automation.no_export_profile_title"),
                _("automation.no_export_profile_body"),
            )
            return

        dlg = ExportScriptDialog(profile, self)
        if not dlg.exec() or not dlg.exported:
            return
        result = dlg.exported
        Logger.info(f"导出独立监控脚本：{result['dir']}")

    # ══════ 监控控制 ══════
    def start_monitoring(self):
        """对外入口：启动后自动启用监控用。已经在跑就返回 False。"""
        if self._monitoring:
            return False
        self._on_start_monitor()
        return True

    def _on_start_monitor(self):
        interval = self.combo_interval.currentData() or DEFAULT_INTERVAL

        self._detector = ProcessDetector(interval=interval)
        self._detector.triggered.connect(self._on_detector_triggered)
        self._update_detector_profiles()
        self._detector.start()

        self.combo_interval.setEnabled(False)

        self._monitoring = True
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._set_status("automation.status_running", "ok")
        self.monitor_state_changed.emit(True)

    def _on_stop_monitor(self):
        if self._detector:
            self._detector.stop()
            self._detector.wait(2000)
            self._detector = None

        self.combo_interval.setEnabled(True)

        self._monitoring = False
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._set_status("automation.status_idle", "muted", bold=False)
        self.monitor_state_changed.emit(False)

    def _update_detector_profiles(self):
        if not self._detector:
            return
        data = []
        for p in ProfileManager.get_all():
            procs = []
            if p.launcher_process:
                procs.append(p.launcher_process)
            if p.game_process:
                procs.append(p.game_process)
            if p.extra_processes:
                for name in p.extra_processes.split(";"):
                    name = name.strip()
                    if name:
                        procs.append(name)

            data.append({
                "id": p.id,
                "name": p.name,
                "procs": procs,
                "trigger_mode": p.trigger_mode,
            })
        self._detector.update_profiles(data)

    def _on_detector_triggered(self, profile_id, reason):
        profile = None
        for p in ProfileManager.get_all():
            if p.id == profile_id:
                profile = p
                break
        if not profile:
            return

        # ★ 从触发原因判断进入/退出（start 模式：启动=进入，关闭=退出；
        #   close 模式相反）
        if profile.trigger_mode == "start":
            is_entry = (reason == "已启动")
        else:
            is_entry = (reason == "已关闭")

        actions = resolve_action_list(profile, reason)

        # ★ 这里只记录「是否希望恢复」；有没有快照必须等真正执行时再查——
        #   退出触发可能发生在进入动作还在执行时（快照尚未记录），
        #   在触发时刻查询会把 auto_restore 锁成 False，导致漏掉恢复
        want_restore = (not is_entry) and profile.auto_restore
        if not actions and not want_restore:
            return

        if self._executor and self._executor.isRunning():
            # ★ 执行器忙：排队而不是丢弃（退出/恢复动作尤其不能丢）
            if any(pid == profile_id and ie == is_entry
                   for pid, _, _, ie, _ in self._pending):
                Logger.info(f"「{profile.name}」已在排队，跳过重复触发")
                return
            self._pending.append(
                (profile_id, actions, reason, is_entry, want_restore)
            )
            Logger.info(f"执行器忙，「{profile.name}」{reason} 已排队")
            return

        self._run_monitor_actions(
            profile, actions, reason, is_entry, want_restore
        )

    def _run_monitor_actions(self, profile, actions, reason, is_entry,
                             want_restore=False):
        # ★ 执行时刻确认待恢复快照（排队期间进入动作可能刚记录完快照）
        auto_restore = (
            want_restore and SnapshotStore.profile_has_pending(profile.id)
        )
        if not actions and not auto_restore:
            return

        exit_after_complete = (
            profile.exit_after_complete if is_entry else False
        )
        kind = "进入" if is_entry else "退出"
        Logger.info(f"==== 检测到「{profile.name}」{reason}，执行{kind}动作 ====")
        # ★ reason 是 core.detector 用中文事件名发出的协议数据（"已启动"/"已关闭"），
        #   上面 is_entry 判定依赖它，不能改；只在显示层映射成 i18n 键。
        self._set_status_action_running(profile.name, reason, is_entry)

        ex = self._spawn_executor(
            actions, silent=False, profile_name=profile.name,
            exit_after_complete=exit_after_complete,
            done_handler=self._on_detector_exec_done,
            profile_id=profile.id, auto_restore=auto_restore,
        )
        ex.start()

    def _on_detector_exec_done(self):
        if self._pending:
            pid, actions, reason, is_entry, auto_restore = self._pending.pop(0)
            profile = None
            for p in ProfileManager.get_all():
                if p.id == pid:
                    profile = p
                    break
            if profile:
                self._run_monitor_actions(
                    profile, actions, reason, is_entry, auto_restore
                )
                return
        if self._monitoring:
            self._set_status("automation.status_running", "ok")

    def _on_executor_request_exit(self):
        """序列正常完成且档案勾选了「完成后退出本软件」"""
        Logger.info(f"档案「{self._get_triggered_profile_name()}」完成，按设置退出软件")
        self._on_stop_monitor()
        from PySide6.QtWidgets import QApplication
        QApplication.quit()

    def _get_triggered_profile_name(self):
        if self._executor:
            return self._executor.profile_name
        return ""

    def shutdown(self):
        """退出前真正结束后台线程（监控线程 + 所有执行器），避免进程残留"""
        self._pending.clear()
        for box in list(self._fail_boxes):
            try:
                box.reject()
            except Exception:
                pass
        self._fail_boxes.clear()

        if self._monitoring or self._detector:
            self._on_stop_monitor()

        for ex in list(self._all_executors):
            ex.stop()
        for ex in list(self._all_executors):
            if not ex.wait(3000):
                Logger.warn("执行器未在 3 秒内结束")
        self._executor = None