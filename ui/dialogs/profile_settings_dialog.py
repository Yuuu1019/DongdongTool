"""
档案设置对话框：进程选择、路径浏览、运行状态查询

设计要点（面向电脑小白）：
- 「浏览」直接选程序文件，自动填出程序名，不用手敲 xxx.exe。
- 只把**程序名**写进检测字段，完整路径另存，避免拿路径比对进程名导致永远匹配不上。
- 状态区只说「正在运行 / 未运行 / 找不到文件」和一句建议，
  不显示 PID、进程句柄、EXE 完整路径等技术细节。

多语言（第 48 轮）：界面静态文案走 ``core.i18n`` 的 ``pset.*`` 键；
``core.proc_query`` 返回的状态/建议属 core 数据，不翻译（见 SESSION_HANDOFF）。

第 54 轮改版：外壳换成 ``ui.dialog_frame.FramelessDialog``（自绘深色标题栏、
圆角、内容区可滚、底部按钮栏固定），表单拆成「程序」「触发与行为」「运行状态」
三张卡，字段说明统一缩进到输入框下方。
"""

import os

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QFormLayout, QWidget,
    QLabel, QLineEdit, QComboBox, QCheckBox,
    QPushButton, QFrame, QFileDialog
)
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter

from ui.frost import CardFrame
from core.proc_query import (
    build_targets, normalize_proc_name, query_status, friendly_summary,
    validate_target, ST_NOT_FOUND, ST_RUNNING, ST_STOPPED,
    candidate_to_fields, split_proc_field,
)
from core.i18n import _, register_listener, tr
from ui import theme
from ui.dialog_frame import FramelessDialog
from ui.widgets import AutoHideLabel, InfoDot
from ui.dialogs.process_scan_dialog import ProcessScanDialog


# ────────────────────────── 纯函数校验（UI 与各测试共用，不依赖 Qt） ──────────────────────────
# 进程名不允许出现的字符（Windows 文件名非法字符集合）
_ILLEGAL_PROC_CHARS = set('<>"|?*')

# 表单标签列宽度：QFormLayout 的标签列本身会按最宽项自动对齐，
# 这里只是给中文短标签一个下限，避免整行被输入框挤到贴边。
FIELD_LABEL_MIN_W = 72


def is_valid_process_name(value):
    """
    判断一个进程名输入是否合法，返回 (ok: bool, message: str)。

    - 空串视为合法（字段可选）。
    - 路径会被归一成文件名；只有文件名本身含非法字符
      （通配符 / 路径符 / 控制符）才判为非法，并给出小白可懂的提示。
    - 不访问磁盘、不启动/结束任何进程，纯字符串校验。
    """
    raw = (value or "").strip()
    if not raw:
        return True, ""
    name = normalize_proc_name(raw)
    bad = sorted({c for c in name if c in _ILLEGAL_PROC_CHARS or ord(c) < 32})
    if bad:
        return False, tr("pset.v.bad_chars", name=name, chars="".join(bad))
    return True, ""


def validate_profile_inputs(launcher="", game="", extra="", trigger_mode="start"):
    """
    保存前轻量校验，返回友好错误提示列表（空列表表示可以保存）。

    只检查用户输入是否合法，绝不触碰任何系统设置：
    - 进程名（启动器/游戏/附加）不能含非法字符；
    - 触发时机必须选一个。
    """
    errors = []
    for label, text in ((_("pset.lbl.launcher_short"), launcher),
                        (_("pset.lbl.game_short"), game)):
        if text and text.strip():
            ok, msg = is_valid_process_name(text)
            if not ok:
                errors.append(tr("pset.v.prefixed", label=label, msg=msg))
    for name in split_proc_field(extra):
        ok, msg = is_valid_process_name(name)
        if not ok:
            errors.append(tr("pset.v.prefixed",
                             label=_("pset.lbl.extra"), msg=msg))
    if not trigger_mode:
        errors.append(_("pset.v.trigger_required"))
    return errors


class StatusDot(QWidget):
    """状态小圆点：运行中绿、未运行灰（8px，纯自绘，不依赖图标字体）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(9, 9)
        self._color = theme.TEXT_DIM

    def set_running(self, running):
        self._color = theme.OK if running else theme.TEXT_DIM
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawEllipse(QRectF(0.5, 0.5, 8, 8))
        painter.end()


class ProfileSettingsDialog(FramelessDialog):
    def __init__(self, profile, parent=None):
        self.profile = profile
        # 用户选择的完整路径（仅展示/校验，不进检测字段）
        self.launcher_path = getattr(profile, "launcher_path", "") or ""
        self.game_path = getattr(profile, "game_path", "") or ""
        self._last_results = []      # 最近一次状态查询结果（供重翻复用，不重查进程）
        self._pair_buttons = {}      # kind -> [扫描按钮, 浏览按钮]，供语言切换重翻

        super().__init__(parent, _("pset.title"))
        # 标题栏显示应用名、内容区才放大标题「档案设置」：
        # 两处都写"档案设置"等于把同一句话说两遍。窗口标题仍是 pset.title。
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(600, 560)
        # 笔记本 768 高的屏上也要能完整看到底部按钮，所以按屏幕比例收尺寸
        # 24 寸屏上 660x900 显得空荡，压到 620x780；窗口现在可以四边拖动改大小
        self.fit_to_screen(620, 780)

        self._info_dots = []          # [(i 图标, 文案来源标签)]
        self._field_labels = []       # 标签引用，用于按语言统一列宽
        self._path_indents = []       # 「已选文件」行的缩进，跟着列宽走
        self._build_ui()
        self._load_profile()

        # 订阅语言切换：全局设置改语言后已打开的对话框立即重翻
        register_listener(self._on_language_changed)

    # ────────────────────────── UI ──────────────────────────
    def _build_ui(self):
        content = self.content_layout

        # ── 页头：大标题 + 一句说明 ──
        head = QWidget()
        head_layout = QVBoxLayout(head)
        head_layout.setContentsMargins(2, 6, 2, 0)
        head_layout.setSpacing(5)

        self.title_label = QLabel(_("pset.title"))
        self.title_label.setObjectName("DialogTitle")
        head_layout.addWidget(self.title_label)

        self.subtitle_label = QLabel(_("pset.subtitle"))
        self.subtitle_label.setObjectName("DialogSubtitle")
        self.subtitle_label.setWordWrap(True)
        head_layout.addWidget(self.subtitle_label)
        content.addWidget(head)

        content.addWidget(self._build_program_card())
        content.addWidget(self._build_behavior_card())
        content.addWidget(self._build_status_card())

        self.hint_label = QLabel(_("pset.hint"))
        self.hint_label.setObjectName("HintText")
        self.hint_label.setWordWrap(True)
        content.addWidget(self.hint_label)
        content.addStretch(1)

        # ── 底部按钮（固定在滚动区外，内容再长也够得着） ──
        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("pset.cancel"))
        self.btn_cancel.setMinimumWidth(92)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("pset.ok"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(92)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.footer_layout.addWidget(self.btn_ok)

    # ── 卡片骨架 ──
    def _new_card(self):
        card = CardFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 12, 18, 14)
        layout.setSpacing(10)
        return card, layout

    def _card_title(self, key, layout):
        """卡片小标题 + 一条极淡的分隔线，让卡片内部有分段感。"""
        label = QLabel(_(key))
        label.setObjectName("CardHeading")
        layout.addWidget(label)

        rule = QFrame()
        rule.setObjectName("CardRule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        return label

    @staticmethod
    def _new_form():
        host = QWidget()
        form = QFormLayout(host)
        form.setContentsMargins(0, 4, 0, 0)
        # ★ 标签左对齐 + 顶部对齐：字段块现在是"输入行 + 说明"的多行结构，
        #   标签居中对齐会被第一行拉偏，看着像浮在中间。
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(14)
        return host, form

    @staticmethod
    def _field_label(text):
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        label.setMinimumWidth(FIELD_LABEL_MIN_W)
        return label

    def _label_box(self, label, tip_source):
        """固定宽的标签 + ⓘ，作为一个整体参与水平布局。"""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label.setMinimumWidth(FIELD_LABEL_MIN_W)
        row.addWidget(label, 0, Qt.AlignVCenter)
        self._field_labels.append(label)
        dot = InfoDot(tip_source.text())
        row.addWidget(dot, 0, Qt.AlignVCenter)
        row.addStretch(1)
        row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._info_dots.append((dot, tip_source))
        return box

    def _field_row(self, label, tip_source, line_edit, kind, path_label):
        """一行字段：左边标签+ⓘ，右边输入框+按钮；路径行缩进到输入框下面。

        ★ 不再用 QFormLayout：表单的标签列只能整体上对齐或整体居中，
          字段块里一旦有「已选文件」行，标签和 ⓘ 就会跟着漂。
          这里标签与输入行是同一个 HBox 的兄弟，中线永远对齐。
        """
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self._label_box(label, tip_source), 0)
        row.addLayout(self._wrap_with_browse(line_edit, kind), 1)
        col.addLayout(row)

        if path_label is not None:
            indent = QHBoxLayout()
            indent.setContentsMargins(FIELD_LABEL_MIN_W + 16, 0, 0, 0)
            indent.addWidget(path_label)
            col.addLayout(indent)
            self._path_indents.append(indent)
        return box

    def _align_label_width(self):
        """按当前语言统一标签列宽：中文字短、英文长，写死会被裁。

        取所有标签里最宽的那个，ⓘ 就能在所有行里对齐成一条竖线。
        """
        labels = [l for l in getattr(self, "_field_labels", ()) if l is not None]
        if not labels:
            return
        width = max(FIELD_LABEL_MIN_W, max(l.sizeHint().width() for l in labels))
        for label in labels:
            label.setFixedWidth(width)
        for indent in getattr(self, "_path_indents", ()):
            indent.setContentsMargins(width + 16, 0, 0, 0)

    def _label_row(self, label, tip_source):
        """标签 + 圆形 i：说明挂在 i 上，划过输入框不再弹字。

        ★ 标签列固定宽度、图标紧跟其后：四个字段的 i 才能竖着对齐成一列。
          只给 minimumWidth 的话，两个字和四个字的标签会把图标挤到不同位置。
        """
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        label.setFixedWidth(FIELD_LABEL_MIN_W)
        row.addWidget(label, 0, Qt.AlignVCenter)
        dot = InfoDot(tip_source.text())
        row.addWidget(dot, 0, Qt.AlignVCenter)
        row.addStretch(1)
        row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._info_dots.append((dot, tip_source))
        return box

    def _field_block(self, line_edit, kind, path_label, help_label):
        """输入框 + 扫描/浏览按钮，下面接路径行与字段说明（左对齐到输入框）。

        path_label 传 None 表示这个字段没有「已选文件」行（附加程序就没有），
        不要塞一个空 QWidget 占位——空控件照样吃一份布局间距。
        """
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        layout.addLayout(self._wrap_with_browse(line_edit, kind))
        if path_label is not None:
            layout.addWidget(path_label)
        # 说明不进输入框 tooltip（点输入框不该弹字），统一挂到标签旁的 i 图标上
        help_label.setVisible(False)
        return box

    @staticmethod
    @staticmethod
    def _checkbox_row(checkbox, dot):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(checkbox)
        row.addWidget(dot, 0, Qt.AlignVCenter)
        row.addStretch(1)
        return row

    def _indent(widget, left=24):
        """把说明文字缩进到复选框文字下方，保持左边缘对齐。"""
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(left, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(widget)
        return box

    def _build_program_card(self):
        card, card_layout = self._new_card()
        self._lbl_card_programs = self._card_title("pset.card.programs", card_layout)

        host = QWidget()
        form = QVBoxLayout(host)
        form.setContentsMargins(0, 4, 0, 0)
        form.setSpacing(14)

        # 启动器
        self._lbl_launcher = self._field_label(_("pset.lbl.launcher"))
        self.edit_launcher = QLineEdit()
        self.edit_launcher.setPlaceholderText(_("pset.ph.launcher"))
        self.edit_launcher.textChanged.connect(self._refresh_status)
        self.label_launcher_path = AutoHideLabel("")
        self.label_launcher_path.setObjectName("AdviceText")
        self.label_launcher_path.setWordWrap(True)
        self.launcher_help = QLabel(_("pset.help.launcher"))
        self.launcher_help.setObjectName("AdviceText")
        self.launcher_help.setProperty("role", "hint")
        self.launcher_help.setWordWrap(True)
        form.addWidget(self._field_row(
            self._lbl_launcher, self.launcher_help, self.edit_launcher,
            "launcher", self.label_launcher_path))

        # 游戏本体
        self._lbl_game = self._field_label(_("pset.lbl.game"))
        self.edit_game = QLineEdit()
        self.edit_game.setPlaceholderText(_("pset.ph.game"))
        self.edit_game.textChanged.connect(self._refresh_status)
        self.label_game_path = AutoHideLabel("")
        self.label_game_path.setObjectName("AdviceText")
        self.label_game_path.setWordWrap(True)
        self.game_help = QLabel(_("pset.help.game"))
        self.game_help.setObjectName("AdviceText")
        self.game_help.setProperty("role", "hint")
        self.game_help.setWordWrap(True)
        form.addWidget(self._field_row(
            self._lbl_game, self.game_help, self.edit_game,
            "game", self.label_game_path))

        # 附加进程
        self._lbl_extra = self._field_label(_("pset.lbl.extra"))
        self.edit_extra = QLineEdit()
        self.edit_extra.setPlaceholderText(_("pset.ph.extra"))
        self.edit_extra.textChanged.connect(self._refresh_status)
        self.extra_help = QLabel(_("pset.help.extra"))
        self.extra_help.setObjectName("AdviceText")
        self.extra_help.setProperty("role", "hint")
        self.extra_help.setWordWrap(True)
        form.addWidget(self._field_row(
            self._lbl_extra, self.extra_help, self.edit_extra, "extra", None))

        card_layout.addWidget(host)

        self.programs_hint = QLabel(_("pset.programs.hint"))
        self.programs_hint.setObjectName("AdviceText")
        self.programs_hint.setProperty("role", "hint")
        self.programs_hint.setWordWrap(True)
        card_layout.addWidget(self.programs_hint)
        return card

    def _build_behavior_card(self):
        card, card_layout = self._new_card()
        self._lbl_card_behavior = self._card_title("pset.card.behavior", card_layout)

        host = QWidget()
        form = QVBoxLayout(host)
        form.setContentsMargins(0, 4, 0, 0)
        form.setSpacing(14)

        self._lbl_trigger = self._field_label(_("pset.lbl.trigger"))

        self.combo_trigger = QComboBox()
        # ★ 「请选择触发时机（必选）」只是提示，不做成可选项：下拉里第一项
        #   就是真实选项，未选时由 placeholder 显示提示（index = -1）。
        self.combo_trigger.setPlaceholderText(_("pset.trig.ph"))
        self._fill_trigger_items()
        self.combo_trigger.currentIndexChanged.connect(self._update_trigger_help)

        # 触发说明同样收进 tooltip，界面上只留下拉框本身
        self.label_trigger_help = QLabel("")
        self.label_trigger_help.setObjectName("AdviceText")
        self.label_trigger_help.setProperty("role", "hint")
        self.label_trigger_help.setWordWrap(True)
        self.label_trigger_help.setVisible(False)


        trigger_row = QHBoxLayout()
        trigger_row.setSpacing(10)
        trigger_row.addWidget(self._label_box(self._lbl_trigger,
                                              self.label_trigger_help), 0)
        trigger_row.addWidget(self.combo_trigger, 1)
        form.addLayout(trigger_row)
        card_layout.addWidget(host)

        # 两个勾选项独占整行：它们不是"字段"，塞进表单列会被标签列挤窄
        self.cb_exit = QCheckBox(_("pset.cb_exit"))
        self.exit_hint = QLabel(_("pset.help.exit"))
        self.exit_hint.setObjectName("AdviceText")
        self.exit_hint.setProperty("role", "hint")
        self.exit_hint.setWordWrap(True)
        self.exit_hint.setVisible(False)
        self.cb_exit_dot = InfoDot(self.exit_hint.text())
        self._info_dots.append((self.cb_exit_dot, self.exit_hint))
        card_layout.addLayout(self._checkbox_row(self.cb_exit, self.cb_exit_dot))

        self.cb_auto_restore = QCheckBox(_("pset.cb_restore"))
        self.restore_hint = QLabel(_("pset.help.restore"))
        self.restore_hint.setObjectName("AdviceText")
        self.restore_hint.setProperty("role", "hint")
        self.restore_hint.setWordWrap(True)
        self.restore_hint.setVisible(False)
        self.cb_restore_dot = InfoDot(self.restore_hint.text())
        self._info_dots.append((self.cb_restore_dot, self.restore_hint))
        card_layout.addLayout(
            self._checkbox_row(self.cb_auto_restore, self.cb_restore_dot))

        self._update_trigger_help()
        self._align_label_width()
        return card

    def _build_status_card(self):
        card = CardFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.status_dot = StatusDot()
        head.addWidget(self.status_dot)

        self.head_title = QLabel(_("pset.status_title"))
        self.head_title.setObjectName("CardTitle")
        head.addWidget(self.head_title)
        head.addStretch(1)

        self.btn_refresh = QPushButton(_("pset.refresh"))
        self.btn_refresh.setObjectName("DialogAction")
        self.btn_refresh.clicked.connect(self._refresh_status)
        head.addWidget(self.btn_refresh)
        layout.addLayout(head)

        self.label_status = QLabel("")
        self.label_status.setObjectName("StatusText")
        self.label_status.setWordWrap(True)
        layout.addWidget(self.label_status)

        self.label_advice = QLabel("")
        self.label_advice.setObjectName("AdviceText")
        self.label_advice.setWordWrap(True)
        self.label_advice.setVisible(False)
        layout.addWidget(self.label_advice)

        return card

    def _fill_trigger_items(self):
        """（重新）填触发时机下拉，按 data 保留当前选中。"""
        current = self.combo_trigger.currentData() if self.combo_trigger.count() else None
        self.combo_trigger.blockSignals(True)
        self.combo_trigger.clear()
        self.combo_trigger.addItem(_("pset.trig.start"), "start")
        self.combo_trigger.addItem(_("pset.trig.close"), "close")
        self.combo_trigger.addItem(_("pset.trig.manual"), "manual")
        di = self.combo_trigger.findData(current) if current else -1
        # 没有选中就回到 -1：QComboBox 会显示 placeholderText，而不是假装选了第一项
        self.combo_trigger.setCurrentIndex(di if di >= 0 else -1)
        self.combo_trigger.blockSignals(False)

    def _wrap_with_browse(self, line_edit, kind):
        """把输入框、「扫描」和「浏览」按钮拼成一行。"""
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(line_edit, 1)

        btn_scan = QPushButton(_("pset.scan"))
        btn_scan.setObjectName("DialogAction")
        btn_scan.setToolTip(_("pset.tip.scan"))
        btn_scan.clicked.connect(lambda: self._on_scan(kind))
        row.addWidget(btn_scan)

        btn = QPushButton(_("pset.browse"))
        btn.setObjectName("DialogAction")
        btn.clicked.connect(lambda: self._on_browse(kind))
        row.addWidget(btn)
        # 记引用供语言切换重翻
        self._pair_buttons.setdefault(kind, []).append(btn_scan)
        self._pair_buttons.setdefault(kind, []).append(btn)
        return row

    def _on_scan(self, kind):
        """扫描运行中程序 → 选中候选 → 自动填好进程名 + 路径。只读，绝不动进程。"""
        dlg = ProcessScanDialog(self)
        if not dlg.exec():
            return
        cand = dlg.selected_candidate()
        if not cand:
            return

        # ★ 关键：进程名进检测字段，完整路径进路径字段，两者绝不可混
        name, exe = candidate_to_fields(cand, kind)
        if kind == "launcher":
            self.edit_launcher.setText(name)
            self.launcher_path = exe
            self._set_path_label(self.label_launcher_path, exe)
        elif kind == "extra":
            # 附加程序是分号分隔的多值字段：追加，不覆盖已有内容。
            # 旧实现在这里落到 else 分支，会把「游戏程序」改成附加项——真 bug。
            self.edit_extra.setText(self._append_proc_name(
                self.edit_extra.text(), name))
        else:
            self.edit_game.setText(name)
            self.game_path = exe
            self._set_path_label(self.label_game_path, exe)

        self._refresh_status()

    @staticmethod
    def _append_proc_name(existing, name):
        """往分号分隔的字段里追加一个进程名，重复的不重复加。"""
        names = split_proc_field(existing)
        if name and name not in names:
            names.append(name)
        return ";".join(names)

    # ────────────────────────── 语言切换 ──────────────────────────
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """重翻静态文案（只改文字，不动用户已填内容，也不重新查询进程）。"""
        self.setWindowTitle(_("pset.title"))
        self.title_bar.set_title(_("app.title"))
        self.title_label.setText(_("pset.title"))
        self.subtitle_label.setText(_("pset.subtitle"))
        self._lbl_card_programs.setText(_("pset.card.programs"))
        self._lbl_card_behavior.setText(_("pset.card.behavior"))
        self._lbl_launcher.setText(_("pset.lbl.launcher"))
        self._lbl_game.setText(_("pset.lbl.game"))
        self._lbl_extra.setText(_("pset.lbl.extra"))
        self._lbl_trigger.setText(_("pset.lbl.trigger"))

        self.edit_launcher.setPlaceholderText(_("pset.ph.launcher"))
        self.edit_game.setPlaceholderText(_("pset.ph.game"))
        self.edit_extra.setPlaceholderText(_("pset.ph.extra"))

        self.launcher_help.setText(_("pset.help.launcher"))
        self.game_help.setText(_("pset.help.game"))
        self.extra_help.setText(_("pset.help.extra"))
        self.exit_hint.setText(_("pset.help.exit"))
        self.restore_hint.setText(_("pset.help.restore"))
        self.hint_label.setText(_("pset.hint"))

        self.cb_exit.setText(_("pset.cb_exit"))
        self.cb_auto_restore.setText(_("pset.cb_restore"))
        self.programs_hint.setText(_("pset.programs.hint"))
        self._sync_tooltips()
        self._align_label_width()

        self.combo_trigger.setPlaceholderText(_("pset.trig.ph"))
        self._fill_trigger_items()          # 保留已选触发时机（currentData）
        self.head_title.setText(_("pset.status_title"))
        self.btn_refresh.setText(_("pset.refresh"))
        self.btn_cancel.setText(_("pset.cancel"))
        self.btn_ok.setText(_("pset.ok"))
        for kind, buttons in self._pair_buttons.items():
            keys = ("pset.scan", "pset.browse")
            for btn, key in zip(buttons, keys):
                btn.setText(_(key))
                if key == "pset.scan":
                    btn.setToolTip(_("pset.tip.scan"))

        # 路径行 / 触发说明 / 状态与建议都从已存数据重画，不重新查询进程
        self._set_path_label(self.label_launcher_path, self.launcher_path)
        self._set_path_label(self.label_game_path, self.game_path)
        self._update_trigger_help()
        self._render_status()

    def _sync_tooltips(self):
        """把隐藏说明标签的文案同步到标签旁的 i 图标（切语言后必须调）。"""
        for dot, source in getattr(self, "_info_dots", ()):
            dot.set_tip(source.text())
        # 触发说明随选中项变化，内容来自 label_trigger_help
        if hasattr(self, "combo_trigger"):
            self.combo_trigger.setToolTip("")

    # ────────────────────────── 逻辑 ──────────────────────────
    def _on_browse(self, kind):
        """选择程序文件 → 自动填出程序名，完整路径只存在内存里。"""
        start = os.path.dirname(self.launcher_path if kind == "launcher" else self.game_path) \
            if (self.launcher_path if kind == "launcher" else self.game_path) else ""
        path, _extra = QFileDialog.getOpenFileName(
            self, _("pset.choose_program"), start, _("pset.filter_exe")
        )
        if not path:
            return

        # ★ 关键：检测字段只保存文件名（进程名），完整路径另存
        proc_name = normalize_proc_name(path)
        if kind == "launcher":
            self.launcher_path = path
            self.edit_launcher.setText(proc_name)
            self._set_path_label(self.label_launcher_path, path)
        else:
            self.game_path = path
            self.edit_game.setText(proc_name)
            self._set_path_label(self.label_game_path, path)

        self._refresh_status()

    @staticmethod
    def _set_path_label(label, path):
        """只展示文件名与所在文件夹，避免一行超长路径吓到用户。"""
        if not path:
            label.setText("")
            return
        folder = os.path.dirname(path)
        name = os.path.basename(path)
        if folder:
            label.setText(tr("pset.path_in", name=name, folder=folder))
        else:
            label.setText(tr("pset.path_selected", name=name))

    def _refresh_status(self):
        """查询并展示运行状态。只读进程列表，绝不启动或结束任何进程。"""
        targets = build_targets(
            self.edit_launcher.text().strip(),
            self.edit_game.text().strip(),
            self.edit_extra.text().strip(),
        )
        self._last_results = query_status(targets)
        self._render_status()

    def _render_status(self):
        """按最近一次查询结果渲染状态与建议（语言切换时复用，不重查进程）。"""
        results = self._last_results or []

        # 收集建议：找不到文件、无法检测等
        # 注：r["message"] / r["suggestion"] / friendly_summary 来自 core，属数据型中文，
        #     有意不翻译；这里只翻对话框自己的前缀与补充说明。
        # ★ 只给"异常状态"列条目：正在运行 / 未运行由 friendly_summary 的汇总行
        #   说清楚了，再逐条列一遍会让状态卡变成四段重复的灰字。
        advice_lines = []
        seen = set()
        for r in results:
            if r["status"] in (ST_RUNNING, ST_STOPPED):
                continue
            if r["message"]:
                prefix = r["name"] or _("pset.advice.empty_name")
                line = tr("pset.advice.item", prefix=prefix, message=r["message"])
                if line not in seen:
                    seen.add(line)
                    advice_lines.append(line)
            if r["suggestion"] and r["suggestion"] not in seen:
                seen.add(r["suggestion"])
                advice_lines.append(f"  {r['suggestion']}")

        # ★ 检测字段只存了进程名，路径失效不会体现在上面，这里单独校验一次
        for label, path in ((_("pset.lbl.launcher_short"), self.launcher_path),
                            (_("pset.lbl.game_short"), self.game_path)):
            if path and not os.path.isfile(path):
                advice_lines.append(
                    tr("pset.advice.missing_path",
                       label=label, name=os.path.basename(path))
                )
                advice_lines.append(_("pset.advice.missing_hint"))

        if results:
            self.label_status.setText(friendly_summary(results))
        else:
            self.label_status.setText(_("pset.status_empty"))

        # 状态灯：任一目标在运行就点亮
        self.status_dot.set_running(any(r.get("running") for r in results))

        if advice_lines:
            self.label_advice.setText("\n".join(advice_lines))
            self.label_advice.setVisible(True)
        else:
            self.label_advice.setVisible(False)

    def _load_profile(self):
        """把档案数据填进表单"""
        self.edit_launcher.setText(self.profile.launcher_process)
        self.edit_game.setText(self.profile.game_process)
        self.edit_extra.setText(self.profile.extra_processes)

        # 老档案没有 launcher_path / game_path，取到空串，展示为空
        self._set_path_label(self.label_launcher_path, self.launcher_path)
        self._set_path_label(self.label_game_path, self.game_path)

        idx = self.combo_trigger.findData(self.profile.trigger_mode)
        if idx >= 0:
            self.combo_trigger.setCurrentIndex(idx)

        self.cb_exit.setChecked(self.profile.exit_after_complete)
        self.cb_auto_restore.setChecked(self.profile.auto_restore)

        self._update_trigger_help()
        self._refresh_status()

    def _update_trigger_help(self):
        """用大白话解释当前选中的触发时机，帮小白一眼看懂区别。"""
        keys = {
            "start": "pset.trig.help.start",
            "close": "pset.trig.help.close",
            "manual": "pset.trig.help.manual",
            "": "pset.trig.help.empty",
        }
        key = keys.get(self.combo_trigger.currentData() or "", "")
        text = _(key) if key else ""
        self.label_trigger_help.setText(text)
        self.label_trigger_help.setVisible(False)   # 说明只挂在旁边的 i 图标上
        self.combo_trigger.setToolTip("")           # 输入控件本身不弹说明
        self._sync_tooltips()

    def _collect_save_errors(self):
        """保存前轻量校验，返回友好错误提示列表（空列表=可以保存）。
        绝不真实改动任何系统设置，仅校验用户输入。"""
        return validate_profile_inputs(
            self.edit_launcher.text(),
            self.edit_game.text(),
            self.edit_extra.text(),
            self.combo_trigger.currentData() or "",
        )

    def _on_ok(self):
        """保存到 profile 对象"""
        # 保存前先做轻量校验：非法/缺失输入给友好提示，不写任何系统设置
        errors = self._collect_save_errors()
        if errors:
            self.label_advice.setText(
                _("pset.save.blocked")
                + "\n".join(f"· {e}" for e in errors)
            )
            self.label_advice.setVisible(True)
            self._scroll_to_advice()
            return

        # 若手填的是路径，归一化成进程名再存，保证检测器能匹配
        self.profile.launcher_process = normalize_proc_name(self.edit_launcher.text())
        self.profile.game_process = normalize_proc_name(self.edit_game.text())
        self.profile.extra_processes = self.edit_extra.text().strip()
        self.profile.launcher_path = self.launcher_path
        self.profile.game_path = self.game_path
        self.profile.trigger_mode = self.combo_trigger.currentData()
        self.profile.exit_after_complete = self.cb_exit.isChecked()
        self.profile.auto_restore = self.cb_auto_restore.isChecked()

        # 文件不存在只提示，不阻止保存（用户可能还没装、或路径在别的机器）
        problems = []
        for label, path in ((_("pset.lbl.launcher_short"), self.launcher_path),
                            (_("pset.lbl.game_short"), self.game_path)):
            if path and not os.path.isfile(path):
                v = validate_target(path)
                if v["status"] == ST_NOT_FOUND:
                    problems.append(
                        tr("pset.v.prefixed", label=label, msg=v["message"])
                    )
        if problems:
            self.label_advice.setText("\n".join(problems))
            self.label_advice.setVisible(True)

        self.accept()

    def _scroll_to_advice(self):
        """校验失败时把滚动区带到提示文字上，避免提示在可视区外白报错。

        visibleRegion 判断只在窗口已经显示时才有意义；offscreen / 未 show 的
        情况下直接跳过，不去碰滚动条。
        """
        if not self.isVisible() or not self.label_advice.isVisible():
            return
        try:
            self.scroll.ensureWidgetVisible(self.label_advice, 0, 24)
        except Exception:
            pass

    # ── 窗口几何 ──
    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_centered", False):
            self._centered = True
            self.center_on_parent()
