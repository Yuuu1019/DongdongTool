"""
导入配置预览对话框

职责：
- 把解析出来的规则摊开给用户看（名称 / 监控目标 / 动作 / 触发时机）
- 让用户明确选择重名策略（跳过 / 自动重命名 / 覆盖），**不静默覆盖**
- 展示校验错误与警告；有错误时只允许取消

本对话框不做任何写入，也不执行任何动作；真正落盘由调用方在确认后进行。
"""

from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from core import automation_export as export
from ui import theme
from ui.frost import CardFrame
from core.i18n import _, tr, register_listener
from ui.dialog_frame import FramelessDialog, ConfirmDialog


class ImportPreviewDialog(FramelessDialog):
    def __init__(self, parsed, existing_profiles, parent=None):
        super().__init__(parent, _("imp.title"))
        self.parsed = parsed
        self.existing = list(existing_profiles or [])
        self.policy = export.POLICY_RENAME
        self.plan = None

        # 标题栏挂应用名，内容区大标题才是「导入自动化配置」
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(600, 420)
        # 规则条数不定：内容少时不要留半屏空白，多时最多到 900 再滚
        self.resize(700, 520)
        self.fit_to_content(700, 900, 420)

        self._build_ui()
        self._recompute()

        # 订阅语言切换：全局设置改语言后已打开的预览框立即重翻
        register_listener(self._on_language_changed)

    # ────────────────────────── UI ──────────────────────────
    def _build_ui(self):
        content = self.content_layout

        meta = self.parsed.get("meta", {})
        subtitle_text = tr(
            "imp.subtitle",
            ver=meta.get("format_version", "?"),
            time=meta.get("exported_at") or _("imp.unknown"),
            count=meta.get("rule_count", 0),
        )
        self.set_heading(_("imp.title"), subtitle_text)
        # 测试与切语言都按这两个属性名取标签，不另起新名
        self._title_label = self.head_title
        self._subtitle_label = self.head_subtitle

        # ── 重名策略：下拉放右，标签留左，整行单独一张卡 ──
        policy_card = CardFrame()
        policy_card.setObjectName("Card")
        policy_box = QVBoxLayout(policy_card)
        policy_box.setContentsMargins(18, 12, 18, 14)
        policy_box.setSpacing(10)

        policy_row = QHBoxLayout()
        policy_row.setSpacing(12)
        self._policy_label = QLabel(_("imp.policy_label"))
        self._policy_label.setObjectName("FieldLabel")
        self._policy_label.setProperty("role", "inline")
        policy_row.addWidget(self._policy_label)

        self.combo_policy = QComboBox()
        self._fill_policy_items()
        self.combo_policy.setFixedWidth(200)
        self.combo_policy.currentIndexChanged.connect(self._on_policy_changed)
        policy_row.addWidget(self.combo_policy)
        policy_row.addStretch(1)
        policy_box.addLayout(policy_row)
        content.addWidget(policy_card)

        # ── 规则卡片列表：滚动交给外层 DialogScroll，这里不再嵌滚动区 ──
        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(8)
        content.addWidget(self.list_container)

        # 问题提示
        self.label_issues = QLabel("")
        self.label_issues.setWordWrap(True)
        theme.tone(self.label_issues, "danger", 12)
        self.label_issues.hide()
        content.addWidget(self.label_issues)

        self.label_warnings = QLabel("")
        self.label_warnings.setWordWrap(True)
        theme.tone(self.label_warnings, "warn", 12)
        self.label_warnings.hide()
        content.addWidget(self.label_warnings)

        self.label_summary = QLabel("")
        self.label_summary.setObjectName("HintText")
        self.label_summary.setWordWrap(True)
        content.addWidget(self.label_summary)
        content.addStretch(1)

        # ── 底部按钮（固定在滚动区外） ──
        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("imp.cancel"))
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_import = QPushButton(_("imp.import"))
        self.btn_import.setObjectName("PrimaryButton")
        self.btn_import.setMinimumWidth(110)
        self.btn_import.setDefault(True)
        self.btn_import.clicked.connect(self._on_import)
        self.footer_layout.addWidget(self.btn_import)

    # ────────────────────────── 语言切换 ──────────────────────────
    def _fill_policy_items(self):
        """（重新）填重名策略下拉，尽量保留当前选择。"""
        current = self.combo_policy.currentData() if self.combo_policy.count() else None
        if current is None:
            current = self.policy
        self.combo_policy.blockSignals(True)
        self.combo_policy.clear()
        self.combo_policy.addItem(_("imp.policy_rename"), export.POLICY_RENAME)
        self.combo_policy.addItem(_("imp.policy_skip"), export.POLICY_SKIP)
        self.combo_policy.addItem(_("imp.policy_overwrite"), export.POLICY_OVERWRITE)
        idx = self.combo_policy.findData(current)
        if idx >= 0:
            self.combo_policy.setCurrentIndex(idx)
            self.policy = current
        self.combo_policy.blockSignals(False)

    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """重翻本对话框的静态文案并重绘规则卡片（只改文字，不落盘）。"""
        self.setWindowTitle(_("imp.title"))
        self.title_bar.set_title(_("app.title"))
        self._title_label.setText(_("imp.title"))
        meta = self.parsed.get("meta", {})
        self._subtitle_label.setText(
            tr(
                "imp.subtitle",
                ver=meta.get("format_version", "?"),
                time=meta.get("exported_at") or _("imp.unknown"),
                count=meta.get("rule_count", 0),
            )
        )
        self._policy_label.setText(_("imp.policy_label"))
        self._fill_policy_items()
        self.btn_cancel.setText(_("imp.cancel"))
        self.btn_import.setText(_("imp.import"))
        # 卡片文案在 _recompute 里生成，重跑一遍即可全部换语言
        self._recompute()

    # ────────────────────────── 计划 ──────────────────────────
    def _on_policy_changed(self, index):
        self.policy = self.combo_policy.itemData(index) or export.POLICY_RENAME
        self._recompute()

    def _recompute(self):
        rules = self.parsed.get("rules", [])
        self.plan = export.plan_import(
            rules, self.existing, policy=self.policy, next_profile_id=1
        )

        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        for entry in self.plan["items"]:
            self.list_layout.addWidget(self._card(entry))
        self.list_layout.addStretch()

        counts = self.plan["counts"]
        self.label_summary.setText(
            tr(
                "imp.summary",
                new=counts["new"],
                rename=counts["rename"],
                overwrite=counts["overwrite"],
                skip=counts["skip"],
            )
        )

        errors = list(self.parsed.get("errors") or [])
        actionable = (counts["new"] + counts["rename"] + counts["overwrite"])
        if errors:
            self.label_issues.setText("· " + "\n· ".join(errors))
            self.label_issues.show()
        else:
            self.label_issues.hide()

        warnings = list(self.parsed.get("warnings") or [])
        if warnings:
            self.label_warnings.setText("· " + "\n· ".join(warnings[:6]))
            self.label_warnings.show()
        else:
            self.label_warnings.hide()

        self.btn_import.setEnabled(not errors and actionable > 0)
        if not errors and actionable == 0:
            self.label_issues.setText(_("imp.nothing_importable"))
            self.label_issues.show()

    def _card(self, entry):
        rule = entry["rule"]
        status = entry["status"]
        color = {
            "new": "ok",
            "rename": "accent",
            "overwrite": "warn",
            "skip": "muted",
            "invalid": "danger",
        }.get(status, "muted")
        status_text = {
            "new": _("imp.status_new"),
            "rename": _("imp.status_rename"),
            "overwrite": _("imp.status_overwrite"),
            "skip": _("imp.status_skip"),
            "invalid": _("imp.status_invalid"),
        }.get(status, status)

        card = CardFrame()
        card.setObjectName("Card")
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(4)

        head = QHBoxLayout()
        name = QLabel(entry["name"] or rule.get("name", _("imp.unnamed")))
        name.setObjectName("CardTitle")
        head.addWidget(name)
        head.addStretch()
        tag = QLabel(status_text)
        theme.tone(tag, color, 12, bold=True)
        head.addWidget(tag)
        box.addLayout(head)

        targets = [rule.get("launcher_process", ""), rule.get("game_process", "")]
        for extra in (rule.get("extra_processes") or "").split(";"):
            targets.append(extra.strip())
        targets = [t for t in targets if t]
        condition = _("imp.cond_start") if rule.get("trigger_mode") == "start" else (
            _("imp.cond_close") if rule.get("trigger_mode") == "close"
            else _("imp.cond_manual")
        )
        detail = QLabel(
            tr(
                "imp.targets",
                targets=_("imp.target_sep").join(targets)
                or _("imp.targets_none"),
                condition=condition,
            )
        )
        detail.setObjectName("AdviceText")
        detail.setWordWrap(True)
        box.addWidget(detail)

        actions = rule.get("actions") or []
        if actions:
            from core.profile import get_action_display_param, get_action_name
            names = ", ".join(
                f"{get_action_name(a.get('type', ''))}"
                f"({get_action_display_param(a)})"
                for a in actions
            )
            action_label = QLabel(tr("imp.actions", names=names))
            action_label.setObjectName("AdviceText")
            action_label.setWordWrap(True)
            box.addWidget(action_label)

        if status == "overwrite":
            tip = QLabel(_("imp.overwrite_tip"))
            theme.tone(tip, "warn", 11)
            box.addWidget(tip)
        return card

    # ────────────────────────── 确认 ──────────────────────────
    def _on_import(self):
        if not self.plan:
            return
        counts = self.plan["counts"]
        if counts["overwrite"]:
            if not ConfirmDialog.ask(
                self,
                _("imp.confirm_title"),
                tr("imp.confirm_body", n=counts["overwrite"]),
                ok_text=_("common.replace"),
                cancel_text=_("common.cancel"),
                danger=True,
            ):
                return
        self.accept()

    def selected_policy(self):
        return self.policy
