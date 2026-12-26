"""
游戏优化页面

- 定位：Windows 游戏体验与性能相关设置
- 分区：仅游戏优化（参与「应用所选优化」）；原「显示设置」下的 ICC 已迁入独立「ICC滤镜」页（T27），实用工具已迁移到独立「实用工具」页面
- 每行只展示：名称 · 一句简短作用说明 · 当前状态 · 是否可恢复；
  完整适用条件与风险只在「说明」弹窗或确认应用时出现
- 扫描：只读检测，不修改任何设置
- 应用：逐项修改前先记录原值（写入失败就不修改），逐项记录结果
- 恢复：只恢复本软件记录过的原值，与自动化共用同一套快照引擎
"""

import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QListWidget, QListWidgetItem, QCheckBox, QMessageBox,
    QFileDialog, QScrollArea, QComboBox,
)
from ui import theme
from PySide6.QtCore import Qt, QSize

# ★ 未展开时不吃滚轮事件，避免滚动页面时误改下拉选项（见 ui/widgets.py）
from ui.frost import CardFrame
from ui.widgets import ElidedLabel, InnerScrollList
from ui.page_shell import PageShell, centered_row
from ui.dialog_frame import ConfirmDialog, ConfirmGlyph
from ui.notify import notify_info, notify_warn

# ── 界面度量常量 ──
# 统一按钮高度与卡片内边距，避免各处随手写死导致同类控件尺寸不一致。
CARD_MARGINS = (20, 16, 20, 16)   # 卡片内容区统一内边距
BTN_H_PRIMARY = 36                # 主要操作：扫描 / 一键优化 / 恢复
BTN_H_SECONDARY = 34              # 次要操作：GPU 偏好 / 电源计划分区
BTN_H_SMALL = 28                  # 行内小按钮：说明 / 应用 / 恢复

from core.optimize import (
    ITEMS, ScanResult, OptimizeWorker, summarize,
    short_risk, preview_item, get_item,
    STATE_UNCHECKED, STATE_OPTIMIZED, STATE_RECOMMEND,
    STATE_UNSUPPORTED, STATE_NEED_ACTION, STATE_ERROR,
    RESULT_OK, RESULT_FAIL, RESULT_SKIP, RESULT_TEXT,
    STATE_ENABLED, STATE_DISABLED,
    CATEGORY_GAME,
    RESTART_NOTE,
)
from core import win_settings
from core.logger import Logger
from core.i18n import _, tr, register_listener
from ui.dialogs.vbs_control_dialog import VBSControlDialog
from ui.dialogs.vbs_choice_dialog import (
    VBSChoiceDialog, CHOICE_ON, CHOICE_OFF,
)
from ui.dialogs.optimize_info_dialog import OptimizeInfoDialog


STATE_COLORS = {
    STATE_UNCHECKED: "dim",
    STATE_OPTIMIZED: "ok",
    STATE_RECOMMEND: "warn",
    STATE_UNSUPPORTED: "dim",
    STATE_NEED_ACTION: "dim",
    STATE_ERROR: "danger",
    # 安全开关（内存完整性）：开启=受保护（绿）；关闭=用户选择（中性灰，
    # 不渲染成错误红、也不渲染成「已优化」绿，避免误导）
    STATE_ENABLED: "ok",
    STATE_DISABLED: "dim",
}


def _restore_text(res):
    if res.restore_supported:
        return _("optimize.restore_yes") if res.restore_ready else _("optimize.restore_none")
    if res.state == STATE_UNSUPPORTED:
        return _("optimize.restore_unsupported")
    if res.state == STATE_NEED_ACTION:
        return _("optimize.restore_na")
    return "无需恢复"


class OptimizePage(QWidget):
    def __init__(self):
        super().__init__()
        self._scan = []        # [ScanResult]
        self._row_checks = []  # [(ScanResult, QCheckBox)]（仅游戏优化分区）
        self._workers = []     # 运行中的后台线程：不能提前释放引用
        self._busy = False

        self._power_schemes = []    # [(guid, name)] 本机全部计划
        self.power_active_guid = "" # 当前活动的计划 GUID（小写）

        self._build_ui()
        self._load_placeholder()

        # 订阅语言切换：用户在全局设置改语言后，本页立即重翻
        register_listener(self._on_language_changed)

    # ══════ 界面 ══════
    def _build_ui(self):
        shell = PageShell(self)
        shell.add_header(
            _("optimize.title"),
            _("optimize.subtitle"),
        )
        layout = shell.layout

        # 留存引用，供语言切换时重翻
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        # ── 操作区 ──
        bar_card = CardFrame()
        bar_card.setObjectName("Card")
        bar_layout = QVBoxLayout(bar_card)
        bar_layout.setContentsMargins(*CARD_MARGINS)
        bar_layout.setSpacing(10)

        self.btn_scan = QPushButton(_("optimize.scan"))
        # 第 202 轮：悬浮侧栏后内容区变窄，按钮不再写死宽度（高度仍锁 BTN_H_PRIMARY），
        # 由文字自适应但保留最小宽度，760 宽窗口不横向溢出
        self.btn_scan.setFixedHeight(BTN_H_PRIMARY)
        self.btn_scan.setMinimumWidth(96)
        self.btn_scan.setCursor(Qt.PointingHandCursor)
        self.btn_scan.clicked.connect(self._on_scan)

        self.btn_optimize = QPushButton(_("optimize.apply_selected"))
        self.btn_optimize.setObjectName("PrimaryButton")
        self.btn_optimize.setFixedHeight(BTN_H_PRIMARY)
        self.btn_optimize.setMinimumWidth(126)
        self.btn_optimize.setCursor(Qt.PointingHandCursor)
        self.btn_optimize.clicked.connect(self._on_optimize_selected)

        self.btn_restore = QPushButton(_("optimize.restore_selected"))
        self.btn_restore.setFixedHeight(BTN_H_PRIMARY)
        self.btn_restore.setMinimumWidth(116)
        self.btn_restore.setCursor(Qt.PointingHandCursor)
        self.btn_restore.clicked.connect(self._on_restore_selected)

        bar_layout.addLayout(centered_row(
            self.btn_scan, self.btn_optimize, self.btn_restore
        ))

        self.status_label = QLabel(_("optimize.status_not_detected"))
        self.status_label.setAlignment(Qt.AlignHCenter)
        theme.tone(self.status_label, "muted", 13)
        bar_layout.addWidget(self.status_label)

        layout.addWidget(bar_card)

        # ── 游戏优化（参与「应用所选优化」） ──
        layout.addWidget(self._build_game_card())

        layout.addStretch()

    def _new_list(self):
        lw = InnerScrollList()
        lw.setSelectionMode(QListWidget.NoSelection)
        # ★ 行内已按固定列宽排好，横向不该出现滚动条（否则底部多一条灰杠）
        lw.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lw.setWordWrap(True)
        lw.setSpacing(2)
        return lw

    def _build_game_card(self):
        card = CardFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(*CARD_MARGINS)
        cl.setSpacing(10)

        self._head_title = QLabel(_("optimize.title"))
        self._head_title.setObjectName("CardTitle")
        self._head_title.setAlignment(Qt.AlignHCenter)
        cl.addWidget(self._head_title)

        self.game_list = self._new_list()
        self.game_list.setMinimumHeight(260)
        cl.addWidget(self.game_list)

        self._hint_label = QLabel(
            _("optimize.game_hint")
        )
        self._hint_label.setObjectName("HintText")
        self._hint_label.setAlignment(Qt.AlignHCenter)
        self._hint_label.setWordWrap(True)
        cl.addWidget(self._hint_label)
        return card

    # ══════ 项目行 ══════
    def _make_row(self, list_widget, res, with_checkbox):
        show_detail = res.state != STATE_UNCHECKED and bool(res.detail)
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 92 if show_detail else 72))
        list_widget.addItem(item)

        row = QWidget()
        row.setStyleSheet("background: transparent;")
        h = QHBoxLayout(row)
        h.setContentsMargins(4, 6, 4, 6)
        h.setSpacing(10)

        if with_checkbox:
            cb = QCheckBox()
            # auto_select 与 can_apply 刻意分开：按配置自行决定的项目
            # （内核隔离 / 游戏模式）扫描后不自动勾上，但用户手动勾了仍然
            # 能正常应用 / 恢复。can_apply 只表示「这项可执行」。
            cb.setChecked(res.auto_select)
            # 只有能实际应用或恢复的项目才可勾选，减少无效勾选
            cb.setEnabled(res.can_apply or res.restore_ready)
            cb.toggled.connect(self._update_optimize_button)
            # 顶部对齐：勾选框与第一行标题同一基线，不随行高上下漂
            h.addWidget(cb, 0, Qt.AlignTop)
            self._row_checks.append((res, cb))

        text = QVBoxLayout()
        text.setSpacing(2)

        # ★ 用 ElidedLabel：长说明只能被省略，不能把右侧按钮挤出可视区。
        #   旧实现用普通 QLabel，其最小宽度 = 整段文字宽度，行内因此出现
        #   「说明一长，应用/恢复按钮被裁掉半截」。
        name = ElidedLabel(res.name)
        theme.tone(name, "text", 13, bold=True, extra="background: transparent;")
        text.addWidget(name)

        desc = ElidedLabel(res.desc_short)
        theme.tone(desc, "muted", 12, extra="background: transparent;")
        text.addWidget(desc)

        if show_detail:
            detail = ElidedLabel(res.detail)
            theme.tone(detail, "muted", 12, extra="background: transparent;")
            text.addWidget(detail)
        h.addLayout(text, 1)

        # 按配置自行决定的项目不显示「建议优化 / 已优化」这类结论，
        # 统一显示「自行决定」；当前实际开 / 关仍写在下方 detail 里。
        is_decide = (res.user_decide
                     and res.state in (STATE_RECOMMEND, STATE_OPTIMIZED))
        state_text = _("optimize.state_decide") if is_decide else res.state_text
        state_tone = ("accent" if is_decide
                      else STATE_COLORS.get(res.state, "muted"))
        state = QLabel(state_text)
        state.setFixedWidth(64)
        state.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        theme.tone(state, state_tone, 12, bold=True, extra="background: transparent;")
        h.addWidget(state)

        restore = QLabel(_restore_text(res))
        restore.setFixedWidth(96)
        restore.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        theme.tone(restore, "muted", 12, extra="background: transparent;")
        h.addWidget(restore)

        # 「需重启生效」标签：仅在该优化项确实需要系统重启时显示，
        # 数据来自 ScanResult.requires_restart（统一事实来源，避免各页面手写）。
        if res.requires_restart:
            note = QLabel(RESTART_NOTE)
            note.setFixedWidth(80)
            note.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            theme.tone(note, "warn", 11, bold=True, extra="background: transparent;")
            h.addWidget(note)

        btn_info = QPushButton(_("optimize.row_info"))
        btn_info.setObjectName("RowAction")
        btn_info.setFixedSize(54, BTN_H_SMALL)
        btn_info.setCursor(Qt.PointingHandCursor)
        btn_info.clicked.connect(
            lambda _=False, r=res: self._show_item_info(r)
        )
        h.addWidget(btn_info)

        if res.toggle:
            # 安全开关项（内存完整性）：不提供批量「应用 / 恢复」，
            # 只提供明确的「开关」入口（开启 / 关闭二选一，均有确认与警告）。
            btn_toggle = QPushButton(_("optimize.row_toggle"))
            btn_toggle.setObjectName("RowAction")
            btn_toggle.setFixedSize(54, BTN_H_SMALL)
            btn_toggle.setCursor(Qt.PointingHandCursor)
            btn_toggle.clicked.connect(
                lambda _=False, i=res.item_id: self._on_toggle(i)
            )
            h.addWidget(btn_toggle)
        else:
            btn_apply = QPushButton(_("optimize.row_apply"))
            btn_apply.setObjectName("RowAction")
            btn_apply.setFixedSize(54, BTN_H_SMALL)
            btn_apply.setCursor(Qt.PointingHandCursor)
            btn_apply.setEnabled(res.can_apply)
            btn_apply.clicked.connect(
                lambda _=False, i=res.item_id: self._on_apply_one(i)
            )
            h.addWidget(btn_apply)

            btn_restore = QPushButton(_("optimize.row_restore"))
            btn_restore.setObjectName("RowAction")
            btn_restore.setFixedSize(54, BTN_H_SMALL)
            btn_restore.setCursor(Qt.PointingHandCursor)
            btn_restore.setEnabled(res.restore_ready)
            btn_restore.clicked.connect(
                lambda _=False, i=res.item_id: self._on_restore_one(i)
            )
            h.addWidget(btn_restore)

        list_widget.setItemWidget(item, row)

    def _show_item_info(self, res):
        """完整说明用可停留的详情对话框展示。

        原来走 notify_info（Toast 4 秒消失、宽 460）：配置化的开 / 关
        建议有十几条，装不下也来不及读。改走 OptimizeInfoDialog，
        分区滚动展示，只读不改任何设置。
        """
        dlg = OptimizeInfoDialog(self, res, _restore_text(res))
        dlg.exec()

    def _render(self):
        self.game_list.clear()
        self._row_checks = []
        for res in self._scan:
            if res.category == CATEGORY_GAME:
                self._make_row(self.game_list, res, with_checkbox=True)
        self._fit_list_height(self.game_list)
        self._update_optimize_button()

    @staticmethod
    def _fit_list_height(lw, max_h=1600):
        """让列表高度贴合内容，避免「页面滚动区里再套一条列表滚动条」。

        两层嵌套滚动条是最容易被察觉的"乱"来源之一：外层页面能滚，
        列表内部又能滚，用户不知道滚哪个。这里按行高算出总高度直接定死，
        页面统一由外层滚动。
        """
        n = lw.count()
        if n <= 0:
            lw.setFixedHeight(140)
            return
        spacing = lw.spacing()
        # 边框 + QSS 的 padding + 一点余量，宁可多 20px 也绝不出现内层滚动条
        total = 2 * lw.frameWidth() + 22
        for i in range(n):
            total += lw.sizeHintForRow(i) + spacing
        lw.setFixedHeight(min(max(total, 140), max_h))

    def _side_lists(self):
        # 显示设置分区已迁入独立「ICC滤镜」页（T27）；实用工具已迁移 tools_page，
        # 一键优化页不再有侧栏列表。
        return ()

    def _load_placeholder(self):
        """未检测时的占位：只显示项目名称，不假装已经检测过"""
        self._scan = [
            ScanResult(
                it.id, it.name, it.desc, it.risk, STATE_UNCHECKED,
                "尚未检测", "",
                it.snapshot_kind is not None, False,
                category=it.category, applies=it.applies,
                desc_short=it.desc_short,
                toggle=it.toggle,
            )
            for it in ITEMS
        ]
        self._render()
        self._set_status(_("optimize.status_not_detected"), "muted")

    def _set_status(self, text, tone_kind="muted"):
        """设置底部状态行：tone_kind 为语义色名（muted/accent/ok/warn/danger），
        走 theme.tone 动态样式，换主题自动跟随。"""
        self.status_label.setText(text)
        theme.tone(self.status_label, tone_kind, 13)

    def _update_optimize_button(self):
        count = len(self._checked_ids())
        self.btn_optimize.setText(
            tr("optimize.apply_selected_n", count=count) if count else _("optimize.apply_selected")
        )

    def _checked_ids(self):
        return [res.item_id for res, cb in self._row_checks if cb.isChecked()]

    # ══════ 后台任务 ══════
    def _start_worker(self, mode, item_ids=None):
        if self._busy:
            return
        self._busy = True
        self._set_busy(True)

        worker = OptimizeWorker(mode, item_ids)
        self._workers.append(worker)
        worker.progress.connect(self._on_progress)
        worker.scan_finished.connect(self._on_scan_finished)
        worker.work_finished.connect(self._on_work_finished)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _release_worker(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)

    def _set_busy(self, busy):
        self.btn_scan.setEnabled(not busy)
        self.btn_optimize.setEnabled(not busy)
        self.btn_restore.setEnabled(not busy)
        # 行内按钮是列表的子控件：禁用列表即可一并冻结
        self.game_list.setEnabled(not busy)
        for lw in self._side_lists():
            lw.setEnabled(not busy)

    def _on_progress(self, msg):
        self._set_status(f"● {msg}", "accent")

    def _on_scan_finished(self, results):
        self._finish_busy()
        if not results:
            self._scan = []
            self._render()
            self._set_status(_("optimize.status_scan_error"), "danger")
            return

        self._scan = results
        self._render()
        # 与实际默认勾选保持一致：按配置自行决定的项目不计入「建议优化」数
        rec = sum(1 for res in results if res.auto_select)
        if rec:
            self._set_status(tr("optimize.status_done_recommend", rec=rec), "warn")
        else:
            self._set_status(_("optimize.status_done_ok"), "ok")

    def _on_work_finished(self, mode, results):
        self._finish_busy()
        if not results:
            self._set_status(_("optimize.status_exec_error"), "danger")
            return

        # 逐项如实记入日志：一键优化的应用 / 恢复是用户最核心的真实操作，
        # 以前只有弹窗摘要、日志里什么都看不到（用户第 39 轮反馈）
        kind = "优化" if mode == OptimizeWorker.MODE_APPLY else "恢复"
        ok_n = sum(1 for r in results if r.status == RESULT_OK)
        fail_n = sum(1 for r in results if r.status == RESULT_FAIL)
        for r in results:
            if r.status == RESULT_OK:
                Logger.info(f"一键优化·{kind}成功：{r.name}——{r.msg}")
            elif r.status == RESULT_FAIL:
                Logger.error(f"一键优化·{kind}失败：{r.name}——{r.msg}")
            else:
                Logger.info(
                    f"一键优化·{kind}未执行：{r.name}"
                    f"（{RESULT_TEXT.get(r.status, r.status)}）——{r.msg}"
                )
        Logger.info(
            f"一键优化：{kind}完成，成功 {ok_n} 项 / 失败 {fail_n} 项 / "
            f"其他 {len(results) - ok_n - fail_n} 项"
        )

        title, body = summarize(results)
        # ★ 优化/恢复完成是结果反馈，用 toast 渐隐（非危险操作，无需点确定）
        summary_title = (
            "优化完成" if mode == OptimizeWorker.MODE_APPLY else "恢复完成"
        )
        if any(r.status == RESULT_FAIL for r in results):
            notify_warn(summary_title, f"{title}\n{body}")
        else:
            notify_info(summary_title, f"{title}\n{body}")
        self._set_status(f"● {title}", "muted")

        # 状态和「可恢复」标记都可能已变化，重新只读检测一次
        self._start_worker(OptimizeWorker.MODE_SCAN)

    def _finish_busy(self):
        self._busy = False
        self._set_busy(False)

    # ══════ 扫描 ══════
    def _on_scan(self):
        self._start_worker(OptimizeWorker.MODE_SCAN)

    # ══════ 应用 ══════
    def _on_apply_one(self, item_id):
        self._start_apply([item_id])

    # ══════ 安全开关（内存完整性，T29） ══════
    def _on_toggle(self, item_id):
        """行内「开关」入口：先让用户明确选择开启 / 关闭，再进确认对话框。

        安全默认：取消 = 什么都不做。两个方向都必经 VBSControlDialog 的
        警告与确认，并由 core.vbs_control 统一执行（权限 / 组策略检查）。
        """
        item = get_item(item_id)
        name = item.name if item is not None else "该安全功能"
        # 用自绘无边框选择器，不再用 QMessageBox：原生标题栏在深色主题下
        # 是白的，边框也对不上应用配色（用户截图反馈的「白框」）。
        dlg = VBSChoiceDialog(self, name)
        dlg.exec()
        choice = dlg.choice()
        if choice == CHOICE_ON:
            self._open_memory_integrity_toggle(True)
        elif choice == CHOICE_OFF:
            self._open_memory_integrity_toggle(False)

    def _open_memory_integrity_toggle(self, target):
        """打开 VBSControlDialog（target=True 开启 / False 关闭）并执行。

        对话框内部：展示当前状态与警告 → 用户确认 → 调用
        core.vbs_control.apply_memory_integrity（生产走真实后端，
        含管理员权限与组策略检查，写后重测）。执行后状态可能变化，
        重新只读检测一次。
        """
        dlg = VBSControlDialog(self, target=target)
        dlg.exec()
        if not self._busy:
            self._on_scan()

    def _on_optimize_selected(self):
        ids = self._checked_ids()
        if not ids:
            notify_info( _("optimize.hint_title"), _("optimize.pick_optimize_items"))
            return
        self._start_apply(ids)

    def _start_apply(self, item_ids):
        by_id = {res.item_id: res for res in self._scan}
        todo = [by_id[i] for i in item_ids if i in by_id and by_id[i].can_apply]
        skipped = [by_id[i] for i in item_ids if i in by_id and not by_id[i].can_apply]

        if not todo:
            notify_info(
                 _("optimize.no_optimizable_title"),
                _("optimize.no_optimizable_body")
            )
            return

        lines = []
        for r in todo:
            pv = preview_item(r)
            sup = "可恢复" if pv["restore_supported"] else "不可恢复"
            lines.append(
                f"· {r.name}\n"
                f"   当前：{pv['current']} → 目标：{pv['target']}\n"
                f"   说明：{r.desc_short}\n"
                f"   风险：{short_risk(r.risk)} · 恢复：{sup}"
            )
        text = "将修改以下项目：\n\n" + "\n".join(lines)
        if skipped:
            text += "\n\n将跳过（本次不修改）：\n" + "\n".join(
                f"· {r.name}（{r.state_text}）" for r in skipped
            )
        # 统一提醒：所涉及项目里若有需要系统重启才生效的，一次性列出
        restart_items = [r for r in todo if r.requires_restart]
        if restart_items:
            text += (
                f"\n\n⚠️ 以下项目需重启系统后才生效（{RESTART_NOTE}）：\n"
                + "\n".join(f"· {r.name}" for r in restart_items)
            )
        if not self._confirm(_("optimize.confirm_optimize_title"), text, _("optimize.confirm_optimize")):
            return
        self._start_worker(OptimizeWorker.MODE_APPLY, [r.item_id for r in todo])

    # ══════ 恢复 ══════
    def _on_restore_one(self, item_id):
        self._start_restore([item_id])

    def _on_restore_selected(self):
        ids = self._checked_ids()
        if not ids:
            notify_info( _("optimize.hint_title"), _("optimize.pick_restore_items"))
            return
        self._start_restore(ids)

    def _start_restore(self, item_ids):
        by_id = {res.item_id: res for res in self._scan}
        todo = [by_id[i] for i in item_ids if i in by_id and by_id[i].restore_ready]
        cannot = [by_id[i] for i in item_ids if i in by_id and not by_id[i].restore_ready]

        if not todo:
            notify_info(
                 _("optimize.no_restore_title"),
                _("optimize.no_restore_body")
            )
            return

        text = "将恢复为优化前记录的原值：\n\n" + "\n".join(
            f"· {r.name}" for r in todo
        )
        if cannot:
            text += "\n\n无法恢复：\n" + "\n".join(
                f"· {r.name}（{r.state_text}）" for r in cannot
            )
        if not self._confirm(_("optimize.confirm_restore_title"), text, _("optimize.confirm_restore")):
            return
        self._start_worker(OptimizeWorker.MODE_RESTORE, [r.item_id for r in todo])

    # ══════ 确认弹窗 ══════
    def _confirm(self, title, text, ok_text):
        """统一确认框（自绘深色外壳）。返回 True = 用户点了确认。"""
        return ConfirmDialog.ask(
            self, title, text,
            ok_text=ok_text,
            cancel_text=_("optimize.cancel"),
            informative=_("optimize.confirm_info"),
            kind=ConfirmGlyph.KIND_WARNING,
        )

    # ══════ 语言切换重翻 ══════
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """语言切换后刷新本页所有静态文字（已打开页面即时更新）。"""
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("optimize.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("optimize.subtitle"))
        if getattr(self, "_head_title", None) is not None:
            self._head_title.setText(_("optimize.title"))
        if getattr(self, "_hint_label", None) is not None:
            self._hint_label.setText(_("optimize.game_hint"))
        self.btn_scan.setText(_("optimize.scan"))
        self._update_optimize_button()
        self.btn_restore.setText(_("optimize.restore_selected"))
        if getattr(self, "status_label", None) is not None:
            if self.status_label.text() in (
                _("optimize.status_not_detected"), "● 尚未检测"
            ):
                self.status_label.setText(_("optimize.status_not_detected"))
        # 行内按钮与恢复标签随行重建（_make_row 已用 _() 包裹）
        if getattr(self, "_scan", None):
            self._render()

    # ══════ 退出收尾 ══════
    def shutdown(self):
        """退出前等待后台任务结束，避免线程被销毁导致进程残留/崩溃。

        不用 terminate()：线程可能正在写系统设置，强行掐断更危险。
        """
        for worker in list(self._workers):
            if not worker.wait(5000):
                Logger.warn("一键优化后台任务未在 5 秒内结束")
