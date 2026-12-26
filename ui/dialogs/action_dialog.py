"""
添加 / 编辑动作对话框

易用性改善（任务 P2，不重构底层执行逻辑）：
- 每个动作类型都有「这是什么 / 默认怎么填」的小白说明
- 添加动作时给出合理默认值与占位提示，减少空着不会填的困惑
- 保存前做轻量校验：参数缺失 / 格式错误给出小白可懂的中文提示
- 列表级冲突（如「结束本脚本」不在末尾）由 validate_action_list 检测

多语言（第 48 轮）：界面静态文案全部走 ``core.i18n`` 的 ``act.*`` 键；
``ACTION_HELP`` / ``DROPDOWN_OPTIONS`` 等模块常量保留中文原文（既有测试与
对外契约依赖），渲染改用 i18n 键，另加测试锁死 zh 逐字一致。
动作类型名与 hint 来自 ``core.profile.ACTION_TYPES``，第 49 轮起由
``get_action_name`` / ``get_action_hint`` 统一走 ``act.type.<t>.name/.hint``
（zh 与 ACTION_TYPES 原值逐字一致），因此英文态下下拉与自动化页动作列表
显示的是同一种语言，不再出现「对话框英文、列表中文」。
"""

import os

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QLineEdit, QComboBox, QPushButton, QFrame,
    QStackedWidget, QWidget, QFileDialog, QSlider
)
from PySide6.QtCore import Qt

from ui.frost import CardFrame
from ui import theme
from core.profile import ACTION_TYPES, get_action_hint, get_action_name
from core import icc_library
from core import sys_settings
from core import clipboard_store
from core.i18n import _, register_listener, tr
from ui.dialog_frame import FramelessDialog
from ui.notify import notify_warn


_QUOTE_CHARS = "\"'“”‘’`"


def clean_path_text(text):
    """把用户粘贴来的路径清理成可用路径。

    ★ 第 90 轮：用户从资源管理器「复制文件地址」拿到的是带双引号的路径，
      直接粘进来会导致「文件不存在」。这里统一去引号、去首尾空白，
      并处理 file:/// 形式（某些聊天工具/浏览器会这么给）。
    """
    t = (text or "").strip()
    for _ in range(2):                     # 兼容「"\"C:\\x.exe\""」这种双层
        before = t
        t = t.strip()
        if t.lower().startswith("file:///"):
            t = t[8:]
        if len(t) >= 2 and t[0] in _QUOTE_CHARS and t[-1] in _QUOTE_CHARS:
            t = t[1:-1].strip()
        if t == before:
            break
    return t


class PathLineEdit(QLineEdit):
    """路径输入框：支持把 .exe 拖进来，粘贴时自动去掉引号。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setClearButtonEnabled(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            if urls:
                path = urls[0].toLocalFile()
                if path:
                    self.setText(clean_path_text(path))
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def insertFromMimeData(self, source):
        if source.hasText():
            self.insert(clean_path_text(source.text()))
            return
        super().insertFromMimeData(source)


# 分辨率预设
RESOLUTION_PRESETS = [
    "1440x1080", "1920x1080", "1920x1440", "2088x1440", "2560x1440"
]

# 下拉类型的选项（仅保留仍用「启用/禁用」布尔的动作）
# ★ ICC 动作已改为「选择 ICC 文件 / 恢复 ICC 滤镜」（见下方 icc 专属输入控件），
#   不再走下拉布尔。旧配置里 icc 的 "on"/"off" 语义由 core/executor._do_icc
#   向后兼容解析，但编辑器侧一律视为「需要重选」；"restore"（第 31 轮新增）
#   表示恢复到应用前的原值，主程序与独立运行器都支持。
DROPDOWN_OPTIONS = {
    "monitor": [("启用", "enable"), ("禁用", "disable")],
}

# 下拉项显示文案的 i18n 键（label 本身在 DROPDOWN_OPTIONS 里保留中文，
# 渲染时优先用这里的键；缺键则回退 label 原文）
DROPDOWN_LABEL_KEYS = {
    "monitor": {"enable": "act.monitor_enable", "disable": "act.monitor_disable"},
}

# 每个动作类型的「这是什么」说明，帮助小白理解
# （zh 文案与 core/i18n.py 的 act.help.<type> 逐字一致，由测试锁死）
ACTION_HELP = {
    "resolution": "进入游戏时把屏幕临时切换到这个分辨率，退出后会自动恢复到原来的设置。",
    "monitor": "启用或禁用某个显示器（例如打游戏时关掉副屏以提升性能）。",
    "icc": "选择一个 ICC 颜色配置文件（.icc/.icm）来校准屏幕颜色；也可以选「恢复 ICC 滤镜」还原到应用前的样子。",
    "cleanmem": "释放一部分内存，让系统更流畅。不需要填任何参数。",
    "run": "启动一个程序（比如游戏平台或辅助工具）。右键点中 .exe →「复制文件地址」→ 粘贴，引号会自动去掉；或点「浏览…」选。（管理员运行时不能拖入。）",
    "openurl": "用默认浏览器打开一个网页（比如攻略或直播）。",
    "kill": "结束一个正在运行的进程。只填进程名（例如 notepad.exe），不要填完整路径；任务管理器 →「详细信息」里的「名称」那一列就是，也可以点右侧「选择运行中的程序…」。",
    "clipboard": "提前放好一段文本 / 图片 / 文件，触发时放进系统剪贴板，你直接 Ctrl+V 就能粘贴。内容在「管理内容…」里维护。",
    "sleep": "暂停指定的秒数，再执行下一个动作。常用于等程序启动完成。",
    "exit": "执行到这里就关闭本软件。一般请放在动作列表的最后。",
}


def _help_text(action_type: str) -> str:
    """动作类型说明文案（未登记的类型返回空串，与旧行为一致）。"""
    if action_type not in ACTION_HELP:
        return ""
    return _(f"act.help.{action_type}")


def validate_action(action_type: str, param: str):
    """单动作校验（薄壳）。

    ★ 第 152 轮：规则下沉到 `core/action_rules.py`，plus 不 import ui 也能复用同一套。
      本函数保持签名与返回结构与旧版完全一致（(ok, message)，语言跟随 core.i18n）。
    """
    from core.action_rules import validate_action as _core_validate
    return _core_validate(action_type, param)


def validate_action_list(actions: list) -> list:
    """列表级提示（薄壳）：exit 不在最后时给出警告，与旧行为一致。"""
    from core.action_rules import validate_action_list as _core_list
    return _core_list(actions)


class ActionDialog(FramelessDialog):
    def __init__(self, action: dict | None = None, parent=None):
        """
        action: 传入 dict → 编辑模式；None → 新建模式
        """
        self.is_edit = action is not None
        super().__init__(parent, _("act.title_edit") if action is not None
                         else _("act.title_add"))
        self.action = action
        # 标题栏挂应用名，内容区大标题才是「添加/编辑动作」
        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(520)
        self.resize(560, 420)
        self.fit_to_content(560, 640, 380)

        self._build_ui()

        if self.is_edit:
            self._load_action()

        # 订阅语言切换：全局设置改语言后已打开的对话框立即重翻
        register_listener(self._on_language_changed)

    def _title_text(self) -> str:
        return _("act.title_edit") if self.is_edit else _("act.title_add")

    def _build_ui(self):
        layout = self.content_layout

        # 页头：大标题 + 一句说明（内容区标题，不是标题栏那个）
        self.set_heading(self._title_text(), "")
        self.title_label = self.head_title

        # ── 表单卡片 ──
        form_frame = CardFrame()
        form_frame.setObjectName("Card")
        form_layout = QVBoxLayout(form_frame)
        form_layout.setContentsMargins(20, 20, 20, 20)
        form_layout.setSpacing(14)

        # 第一行：动作类型
        row_type = QHBoxLayout()
        self.lbl_type = QLabel(_("act.label_type"))
        self.lbl_type.setObjectName("FieldLabel")
        self.lbl_type.setFixedWidth(80)
        row_type.addWidget(self.lbl_type)

        self.combo_type = QComboBox()
        for t in ACTION_TYPES:
            self.combo_type.addItem(get_action_name(t["type"]), t["type"])
        self.combo_type.currentIndexChanged.connect(self._on_type_changed)
        row_type.addWidget(self.combo_type, 1)
        form_layout.addLayout(row_type)

        # 动作说明：这是什么、会做什么（小白友好）
        self.desc_label = QLabel("")
        self.desc_label.setWordWrap(True)
        self.desc_label.setObjectName("HintText")
        self.desc_label.setStyleSheet(
            "padding-left: 80px; padding-right: 4px; line-height: 1.5;")
        form_layout.addWidget(self.desc_label)

        # 第二行：参数（用 QStackedWidget 动态切换不同输入控件）
        row_param = QHBoxLayout()
        self.lbl_param = QLabel(_("act.label_param"))
        self.lbl_param.setObjectName("FieldLabel")
        self.lbl_param.setFixedWidth(80)
        row_param.addWidget(self.lbl_param)

        self.stack = QStackedWidget()

        # 0 - 普通文本输入（kill 额外带一个「选择运行中的程序…」按钮）
        text_widget = QWidget()
        text_layout = QHBoxLayout(text_widget)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(8)
        self.edit_text = QLineEdit()
        text_layout.addWidget(self.edit_text, 1)
        self.btn_pick_proc = QPushButton(_("act.pick_process"))
        self.btn_pick_proc.setFixedWidth(150)
        self.btn_pick_proc.clicked.connect(self._on_pick_process)
        text_layout.addWidget(self.btn_pick_proc)
        self.stack.addWidget(text_widget)

        # 1 - 下拉选择
        self.combo_param = QComboBox()
        self.stack.addWidget(self.combo_param)

        # 2 - 文件选择（带浏览按钮 + 取路径说明）
        file_widget = QWidget()
        file_vbox = QVBoxLayout(file_widget)
        file_vbox.setContentsMargins(0, 0, 0, 0)
        file_vbox.setSpacing(6)
        file_layout = QHBoxLayout()
        file_layout.setContentsMargins(0, 0, 0, 0)
        file_layout.setSpacing(8)
        self.edit_file = PathLineEdit()
        self.edit_file.editingFinished.connect(self._normalize_run_path)
        file_layout.addWidget(self.edit_file, 1)
        self.btn_browse = QPushButton(_("act.browse"))
        self.btn_browse.setFixedWidth(70)
        self.btn_browse.clicked.connect(self._on_browse)
        file_layout.addWidget(self.btn_browse)
        file_vbox.addLayout(file_layout)

        # 小白最容易卡住的一步：路径从哪来。直接写清楚，别再让他们猜
        self.run_help = QLabel(_("act.run_path_help"))
        self.run_help.setObjectName("HintText")
        self.run_help.setWordWrap(True)
        self.run_help.setStyleSheet("line-height: 1.5;")
        file_vbox.addWidget(self.run_help)
        self.stack.addWidget(file_widget)

        # 3 - 分辨率（预设下拉 + 自定义输入）+ 刷新率档位
        res_widget = QWidget()
        res_vbox = QVBoxLayout(res_widget)
        res_vbox.setContentsMargins(0, 0, 0, 0)
        res_vbox.setSpacing(8)

        res_hbox = QHBoxLayout()
        res_hbox.setContentsMargins(0, 0, 0, 0)
        res_hbox.setSpacing(8)
        self.combo_res = QComboBox()
        for r in RESOLUTION_PRESETS:
            self.combo_res.addItem(r, r)
        self.combo_res.addItem(_("act.custom"), "__custom__")
        self.combo_res.currentIndexChanged.connect(self._on_resolution_changed)
        res_hbox.addWidget(self.combo_res)
        self.edit_res = QLineEdit()
        self.edit_res.setPlaceholderText(_("act.wxh"))
        self.edit_res.textChanged.connect(self._on_res_text_changed)
        res_hbox.addWidget(self.edit_res, 1)
        res_vbox.addLayout(res_hbox)

        # 刷新率：档位随分辨率变化（最大档 = 该分辨率支持的最高刷新率）
        hz_hbox = QHBoxLayout()
        hz_hbox.setContentsMargins(0, 0, 0, 0)
        hz_hbox.setSpacing(8)
        self.lbl_hz = QLabel(_("act.label_hz"))
        self.lbl_hz.setObjectName("FieldLabel")
        self.lbl_hz.setFixedWidth(80)
        hz_hbox.addWidget(self.lbl_hz)
        self.combo_hz = QComboBox()
        self.combo_hz.currentIndexChanged.connect(self._on_hz_changed)
        hz_hbox.addWidget(self.combo_hz, 1)
        res_vbox.addLayout(hz_hbox)

        self.stack.addWidget(res_widget)

        # 4 - 空（无参数动作）
        self.stack.addWidget(QWidget())

        # 5 - ICC 文件选择（文件库下拉 + 浏览）
        icc_widget = QWidget()
        icc_vbox = QVBoxLayout(icc_widget)
        icc_vbox.setContentsMargins(0, 0, 0, 0)
        icc_vbox.setSpacing(6)
        icc_hbox = QHBoxLayout()
        icc_hbox.setContentsMargins(0, 0, 0, 0)
        icc_hbox.setSpacing(8)
        self.combo_icc = QComboBox()
        self.combo_icc.currentIndexChanged.connect(self._on_icc_selected)
        icc_hbox.addWidget(self.combo_icc, 1)
        self.btn_icc_browse = QPushButton(_("act.browse"))
        self.btn_icc_browse.setFixedWidth(70)
        self.btn_icc_browse.clicked.connect(self._on_browse_icc)
        icc_hbox.addWidget(self.btn_icc_browse)
        icc_vbox.addLayout(icc_hbox)
        self.edit_icc = QLineEdit()
        self.edit_icc.setReadOnly(True)
        self.edit_icc.setPlaceholderText(_("act.ph_icc"))
        icc_vbox.addWidget(self.edit_icc)
        self._icc_index = self.stack.addWidget(icc_widget)

        # 6 - 剪贴板（预设内容下拉 + 管理按钮）
        clip_widget = QWidget()
        clip_vbox = QVBoxLayout(clip_widget)
        clip_vbox.setContentsMargins(0, 0, 0, 0)
        clip_vbox.setSpacing(6)
        clip_row = QHBoxLayout()
        clip_row.setContentsMargins(0, 0, 0, 0)
        clip_row.setSpacing(8)
        self.combo_clip = QComboBox()
        clip_row.addWidget(self.combo_clip, 1)
        self.btn_manage_clip = QPushButton(_("clip.manage"))
        self.btn_manage_clip.setFixedWidth(100)
        self.btn_manage_clip.clicked.connect(self._on_manage_clipboard)
        clip_row.addWidget(self.btn_manage_clip)
        clip_vbox.addLayout(clip_row)
        self.clip_help = QLabel(_("clip.action_help"))
        self.clip_help.setObjectName("HintText")
        self.clip_help.setWordWrap(True)
        clip_vbox.addWidget(self.clip_help)
        self._clip_index = self.stack.addWidget(clip_widget)

        # 7 - 数字振动滑块（第 204 轮：复刻实用工具页的当前值 + 滑块 + 数值）
        vib_widget = QWidget()
        vib_vbox = QVBoxLayout(vib_widget)
        vib_vbox.setContentsMargins(0, 0, 0, 0)
        vib_vbox.setSpacing(10)
        self.vib_current = QLabel(_("act.vibrance.current").format(n=50))
        self.vib_current.setAlignment(Qt.AlignHCenter)
        theme.tone(self.vib_current, "muted", 13)
        vib_vbox.addWidget(self.vib_current)
        vib_row = QHBoxLayout()
        vib_row.setContentsMargins(0, 0, 0, 0)
        vib_row.setSpacing(theme.GAP_S)
        self.vib_slider = QSlider(Qt.Horizontal)
        self.vib_slider.setRange(0, 100)
        self.vib_slider.setSingleStep(1)
        self.vib_slider.setPageStep(10)
        self.vib_slider.setValue(50)
        self.vib_slider.valueChanged.connect(self._on_vibrance_changed)
        vib_row.addWidget(self.vib_slider, 1)
        self.vib_value = QLabel("50")
        self.vib_value.setFixedWidth(38)
        self.vib_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        theme.tone(self.vib_value, "muted", 13)
        vib_row.addWidget(self.vib_value)
        vib_vbox.addLayout(vib_row)
        self._vibrance_index = self.stack.addWidget(vib_widget)

        row_param.addWidget(self.stack, 1)
        form_layout.addLayout(row_param)

        # 提示文字
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("HintText")
        self.hint_label.setStyleSheet("padding-left: 80px;")
        self.hint_label.setWordWrap(True)
        form_layout.addWidget(self.hint_label)

        layout.addWidget(form_frame)
        layout.addStretch(1)

        # ── 底部按钮（固定在滚动区外） ──
        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("act.cancel"))
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("act.ok"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(90)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.footer_layout.addWidget(self.btn_ok)

        # 初始状态：先置默认，再同步说明
        self._on_type_changed(0)

    # ══════ 语言切换 ══════
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _on_vibrance_changed(self, value):
        value = int(value)
        self.vib_value.setText(str(value))
        self.vib_current.setText(_("act.vibrance.current").format(n=value))

    def _retranslate(self):
        """重翻静态文案（只改文字，不动用户已填的参数与当前选中项）。"""
        self.setWindowTitle(self._title_text())
        self.title_bar.set_title(_("app.title"))
        self.title_label.setText(self._title_text())
        self.lbl_type.setText(_("act.label_type"))
        self.lbl_param.setText(_("act.label_param"))
        self.lbl_hz.setText(_("act.label_hz"))
        self.btn_browse.setText(_("act.browse"))
        self.btn_icc_browse.setText(_("act.browse"))
        self.btn_cancel.setText(_("act.cancel"))
        self.btn_ok.setText(_("act.ok"))

        # 动作类型下拉的文字（类型名走 i18n，按 data 就地改文字，不重建下拉）
        for i in range(self.combo_type.count()):
            self.combo_type.setItemText(i, get_action_name(self.combo_type.itemData(i)))

        # 分辨率下拉的「自定义」项（其它项是数据，不用翻）
        custom_idx = self.combo_res.findData("__custom__")
        if custom_idx >= 0:
            self.combo_res.setItemText(custom_idx, _("act.custom"))

        action_type = self.combo_type.currentData()
        # 下拉参数项 / ICC 项重建都保留当前选中（按 data 匹配，不按索引）
        if action_type in DROPDOWN_OPTIONS:
            self._fill_dropdown_param(action_type, preserve=True)
        if action_type == "icc":
            self._populate_icc_combo(preserve=True)
            if self.combo_icc.currentData() == "restore":
                self.edit_icc.setText(_("act.icc_restore_text"))

        # 说明 / 提示 / 占位符按当前类型重画（只读，不重置用户输入）
        self._apply_type_texts(action_type)
        if hasattr(self, "vib_slider"):
            self._on_vibrance_changed(self.vib_slider.value())

    def _apply_type_texts(self, action_type):
        """按类型刷新说明文字、hint 与各输入框占位符（纯读取，不改值）。"""
        self.desc_label.setText(_help_text(action_type))
        self.hint_label.setText(get_action_hint(action_type))
        if hasattr(self, "vib_current"):
            self.vib_current.setText(
                _("act.vibrance.current").format(n=self.vib_slider.value()))
        self.edit_res.setPlaceholderText(_("act.wxh"))
        self.edit_icc.setPlaceholderText(_("act.ph_icc"))
        self.run_help.setText(_("act.run_path_help"))
        self.btn_pick_proc.setText(_("act.pick_process"))
        self.btn_pick_proc.setToolTip(_("act.pick_process_tip"))
        self.btn_manage_clip.setText(_("clip.manage"))
        self.clip_help.setText(_("clip.action_help"))
        # 只有对应类型才显示这些辅助控件，别的类型别占地方
        self.btn_pick_proc.setVisible(action_type == "kill")
        self.run_help.setVisible(action_type == "run")
        if action_type == "run":
            self.edit_file.setPlaceholderText(_("act.ph_run"))
        elif action_type == "sleep":
            self.edit_text.setPlaceholderText(_("act.ph_sleep"))
        elif action_type == "openurl":
            self.edit_text.setPlaceholderText("https://...")
        elif action_type == "kill":
            self.edit_text.setPlaceholderText(_("act.ph_kill"))
        else:
            self.edit_text.setPlaceholderText("")

    def _populate_clip_combo(self, preserve=True):
        """列出剪贴板内容库里的条目；空库时给一条提示项（不可选）。"""
        current = self.combo_clip.currentData() if preserve else None
        self.combo_clip.blockSignals(True)
        self.combo_clip.clear()
        items = clipboard_store.list_items()
        if not items:
            self.combo_clip.addItem(_("clip.empty_short"), "")
        else:
            seen = {}
            for it in items:
                name = clipboard_store.describe(it)
                seen[name] = seen.get(name, 0) + 1
                label = name if seen[name] == 1 else f"{name}（{seen[name]}）"
                self.combo_clip.addItem(label, it.get("id"))
            if current:
                idx = self.combo_clip.findData(current)
                if idx >= 0:
                    self.combo_clip.setCurrentIndex(idx)
        self.combo_clip.blockSignals(False)

    def _on_manage_clipboard(self):
        from ui.dialogs.clipboard_manager_dialog import ClipboardManagerDialog
        dlg = ClipboardManagerDialog(self)
        dlg.exec()
        self._populate_clip_combo()

    def _on_pick_process(self):
        """从运行中的进程里挑一个，自动填「进程名」而不是完整路径。"""
        from ui.dialogs.process_scan_dialog import ProcessScanDialog
        from core.proc_query import candidate_to_fields

        dlg = ProcessScanDialog(self)
        if not dlg.exec():
            return
        cand = dlg.selected_candidate()
        if not cand:
            return
        name, exe = candidate_to_fields(cand, "game")
        # taskkill /IM 认的是映像名（xx.exe），路径不行
        image = os.path.basename(exe) if exe else ""
        if not image:
            image = name if name.lower().endswith(".exe") else f"{name}.exe"
        self.edit_text.setText(image)
        self.edit_text.setFocus()

    def _normalize_run_path(self):
        """失焦时把粘贴进来的引号/空白清掉，显示成干净路径。"""
        raw = self.edit_file.text()
        cleaned = clean_path_text(raw)
        if cleaned != raw:
            self.edit_file.setText(cleaned)

    # ══════ 类型切换 ══════
    def _on_type_changed(self, idx):
        action_type = self.combo_type.currentData()

        # 这是什么 / 会做什么 + 占位符
        self._apply_type_texts(action_type)

        if action_type == "resolution":
            self.stack.setCurrentIndex(3)
            # 默认给一个常见分辨率，避免小白面对空白不知填什么
            di = self.combo_res.findData("1920x1080")
            if di >= 0:
                self.combo_res.setCurrentIndex(di)
                self.edit_res.setText("1920x1080")
                self.edit_res.setReadOnly(True)
        elif action_type in DROPDOWN_OPTIONS:
            # 填充下拉选项
            self._fill_dropdown_param(action_type, preserve=False)
            self.stack.setCurrentIndex(1)
        elif action_type == "icc":
            # ★ ICC 改为「选择 ICC 文件」：下拉列出文件库里的文件 + 「浏览…」选其它
            self._populate_icc_combo()
            self.edit_icc.clear()
            self.stack.setCurrentIndex(self._icc_index)
        elif action_type == "clipboard":
            self._populate_clip_combo()
            self.stack.setCurrentIndex(self._clip_index)
        elif action_type == "vibrance":
            self.stack.setCurrentIndex(self._vibrance_index)
            self.vib_slider.setValue(50)
        elif action_type == "run":
            self.stack.setCurrentIndex(2)
        elif action_type in ("cleanmem", "exit"):
            self.stack.setCurrentIndex(4)
        else:
            # text 类
            self.stack.setCurrentIndex(0)
            if action_type == "sleep":
                if not self.edit_text.text().strip():
                    self.edit_text.setText("1")  # 默认等待 1 秒

    def _fill_dropdown_param(self, action_type, preserve=True):
        """（重新）填充下拉参数项。preserve=True 时按 data 保留当前选中。"""
        options = DROPDOWN_OPTIONS.get(action_type)
        if not options:
            return
        current = self.combo_param.currentData() if self.combo_param.count() else None
        keys = DROPDOWN_LABEL_KEYS.get(action_type, {})
        self.combo_param.blockSignals(True)
        self.combo_param.clear()
        for label, value in options:
            key = keys.get(value)
            self.combo_param.addItem(_(key) if key else label, value)
        if preserve and current is not None:
            di = self.combo_param.findData(current)
            if di >= 0:
                self.combo_param.setCurrentIndex(di)
        self.combo_param.blockSignals(False)

    def _on_resolution_changed(self, idx):
        data = self.combo_res.currentData()
        if data == "__custom__":
            self.edit_res.clear()
            self.edit_res.setReadOnly(False)
            self.edit_res.setFocus()
        else:
            self.edit_res.setText(data)
            self.edit_res.setReadOnly(True)

    def _on_res_text_changed(self, _text):
        """自定义分辨率输入框变化时，按当前 WxH 刷新可选刷新率档位。"""
        parsed = sys_settings.parse_resolution_full(self.edit_res.text().strip())
        if parsed is None:
            # 分辨率非法 / 空白：禁用刷新率下拉，避免选到不成立的档位
            self.combo_hz.blockSignals(True)
            self.combo_hz.clear()
            self.combo_hz.setEnabled(False)
            self.combo_hz.blockSignals(False)
            self._hz_for = None
            return
        w, h, _hz = parsed
        self._populate_hz(w, h)

    def _on_hz_changed(self, _idx):
        """用户手动改刷新率时无需额外处理，收集参数时直接读 combo_hz.currentData()。"""
        pass

    def _populate_hz(self, w, h, force=False):
        """填充刷新率档位下拉：5 个常用档，最大档 = 该分辨率支持的最高刷新率。

        force=True 时无论是否刚填充过都重填（用于加载已有动作后强制选中指定档位）；
        否则同一 WxH 只填一次，保留用户手动改过的选择。
        """
        if not force and getattr(self, "_hz_for", None) == (w, h):
            return  # 分辨率没变，不重置用户已选的刷新率
        self._hz_for = (w, h)

        presets = sys_settings.refresh_rate_presets(w, h)
        self.combo_hz.blockSignals(True)
        self.combo_hz.clear()
        if not presets:
            self.combo_hz.setEnabled(False)
            self.combo_hz.blockSignals(False)
            return
        self.combo_hz.setEnabled(True)
        # 「保持当前」为默认：不改刷新率（与旧版「只改分辨率」行为一致），
        # 仅在用户手动选了具体档位时才把 @hz 写进参数。
        self.combo_hz.addItem(_("act.hz_keep"), None)
        for hz in presets:
            self.combo_hz.addItem(f"{hz} Hz", hz)
        self.combo_hz.setCurrentIndex(0)  # 保持当前
        self.combo_hz.blockSignals(False)

    def _on_browse(self):
        path, _extra = QFileDialog.getOpenFileName(
            self, _("act.choose_program"), "", _("act.filter_exe")
        )
        if path:
            self.edit_file.setText(path)

    # ══════ ICC 文件选择 ══════
    def _populate_icc_combo(self, preserve=False):
        """下拉列出文件库里的 ICC 文件，末尾加一个「浏览其它文件…」入口。

        第二项是「恢复 ICC 滤镜」（data="restore"，第 31 轮新增）：
        执行到这个动作时把色彩配置恢复到应用前的原值。

        preserve=True（语言切换重翻用）：按 data 保留当前选中项。
        """
        current = self.combo_icc.currentData() if self.combo_icc.count() else None
        self.combo_icc.blockSignals(True)
        self.combo_icc.clear()
        self.combo_icc.addItem(_("act.icc_placeholder"), "")
        self.combo_icc.addItem(_("act.icc_restore_item"), "restore")
        for p in icc_library.list_icc():
            self.combo_icc.addItem(os.path.basename(p), p)
        self.combo_icc.addItem(_("act.icc_browse_item"), "__browse__")
        if preserve and current not in (None, ""):
            di = self.combo_icc.findData(current)
            if di >= 0:
                self.combo_icc.setCurrentIndex(di)
        self.combo_icc.blockSignals(False)

    def _on_icc_selected(self, idx):
        data = self.combo_icc.currentData()
        if data == "__browse__":
            # 选中「浏览」项：直接弹出文件选择（不占用一个稳定选中态）
            self._on_browse_icc()
            return
        if data == "restore":
            # 恢复项：路径框改显示说明文字（该动作没有文件参数）
            self.edit_icc.setText(_("act.icc_restore_text"))
            return
        self.edit_icc.setText(data or "")

    def _on_browse_icc(self):
        path, _extra = QFileDialog.getOpenFileName(
            self, _("act.choose_icc"), "", _("act.filter_icc")
        )
        if not path:
            # 用户取消：把下拉复位到占位项，避免在「浏览」项上停留
            self._populate_icc_combo()
            self.combo_icc.setCurrentIndex(0)
            return

        ext = os.path.splitext(path)[1].lower()
        if ext not in (".icc", ".icm"):
            notify_warn(
                 _("act.bad_format_title"),
                tr("act.warn_icc_bad_ext", ext=ext or _("act.v.no_ext"))
            )
            self._populate_icc_combo()
            self.combo_icc.setCurrentIndex(0)
            return

        # 加入文件库（去重 + 持久化由 icc_library 负责），再在下拉里选中它
        icc_library.add_icc(path)
        self._populate_icc_combo()
        norm = os.path.abspath(path)
        di = self.combo_icc.findData(norm)
        if di < 0:
            # 极端情况：已在库里但 basename 冲突导致 findData 没命中——兜底插一项
            self.combo_icc.insertItem(1, os.path.basename(norm), norm)
            di = 1
        self.combo_icc.setCurrentIndex(di)
        self.edit_icc.setText(norm)

    # ══════ 加载已有动作 ══════
    def _load_action(self):
        action_type = self.action.get("type", "")
        param = self.action.get("param", "")

        # 选类型
        idx = self.combo_type.findData(action_type)
        if idx >= 0:
            self.combo_type.setCurrentIndex(idx)
            self._on_type_changed(idx)

        # 填参数
        if action_type == "resolution":
            # 新格式 1920x1080@144 或旧格式 1920x1080 都兼容
            parsed = sys_settings.parse_resolution_full(param)
            if parsed is None:
                res_str = param
            else:
                w, h, _hz = parsed
                res_str = f"{w}x{h}"
            preset_idx = self.combo_res.findData(res_str)
            if preset_idx >= 0:
                self.combo_res.setCurrentIndex(preset_idx)
                self.edit_res.setText(res_str)
                self.edit_res.setReadOnly(True)
            else:
                self.combo_res.setCurrentIndex(len(RESOLUTION_PRESETS))  # 自定义
                self.edit_res.setText(res_str)
                self.edit_res.setReadOnly(False)
            # 刷新率下拉：WxH 确定后再填充并选中对应档位
            if parsed is not None:
                w, h, hz = parsed
                self._populate_hz(w, h, force=True)
                if hz is not None:
                    di = self.combo_hz.findData(hz)
                    if di >= 0:
                        self.combo_hz.setCurrentIndex(di)
        elif action_type in DROPDOWN_OPTIONS:
            idx = self.combo_param.findData(param)
            if idx >= 0:
                self.combo_param.setCurrentIndex(idx)
        elif action_type == "icc":
            # 旧配置 on/off 没有具体文件 → 清空让用户重选；
            # "restore" → 选中恢复项；
            # 新配置是路径 → 确保下拉里有这一项（可能不在文件库）后选中。
            if param in ("on", "off"):
                self.combo_icc.setCurrentIndex(0)
                self.edit_icc.clear()
            elif param == "restore":
                self._populate_icc_combo()
                di = self.combo_icc.findData("restore")
                self.combo_icc.setCurrentIndex(di if di >= 0 else 0)
                if di >= 0:
                    self.edit_icc.setText(_("act.icc_restore_text"))
            else:
                self._populate_icc_combo()
                di = self.combo_icc.findData(param)
                if di < 0:
                    self.combo_icc.insertItem(1, os.path.basename(param), param)
                    di = 1
                self.combo_icc.setCurrentIndex(di)
                self.edit_icc.setText(param)
        elif action_type == "clipboard":
            self._populate_clip_combo()
            idx = self.combo_clip.findData(param)
            if idx >= 0:
                self.combo_clip.setCurrentIndex(idx)
        elif action_type == "vibrance":
            # 第 204 轮：解析整数回填；非法/空默认 50，越界夹到 0~100
            try:
                lvl = int(str(param).strip())
            except (TypeError, ValueError):
                lvl = 50
            self.vib_slider.setValue(max(0, min(100, lvl)))
        elif action_type == "run":
            self.edit_file.setText(param)
        elif action_type == "sleep":
            # param 存的是毫秒，显示时转成秒
            try:
                sec = int(param) / 1000
                self.edit_text.setText(f"{sec:g}")
            except Exception:
                self.edit_text.setText(param)
        else:
            self.edit_text.setText(param)

    # ══════ 收集参数（不做校验，返回用户填写的原始值） ══════
    def _collect_param(self, action_type):
        if action_type == "resolution":
            hz = self.combo_hz.currentData()
            base = self.edit_res.text().strip()
            if hz:
                return f"{base}@{hz}"
            return base
        if action_type in DROPDOWN_OPTIONS:
            return self.combo_param.currentData() or ""
        if action_type == "clipboard":
            return self.combo_clip.currentData() or ""
        if action_type == "run":
            return clean_path_text(self.edit_file.text())
        if action_type == "kill":
            # 粘贴带引号 / 带路径都自动纠正成映像名，避免「路径填进进程名」
            return os.path.basename(clean_path_text(self.edit_text.text()))
        if action_type == "icc":
            # 优先用下拉的 data：文件路径 / "restore" / 占位空串
            # （edit_icc 在 restore 时显示的是说明文字，不能当参数用）
            data = self.combo_icc.currentData()
            if data == "__browse__":
                return ""
            return data or self.edit_icc.text().strip()
        if action_type == "vibrance":
            return str(int(self.vib_slider.value()))
        if action_type == "sleep":
            return self.edit_text.text().strip()  # 用户填的是秒
        if action_type in ("cleanmem", "exit"):
            return ""
        return self.edit_text.text().strip()

    # ══════ 确定 ══════
    def _on_ok(self):
        action_type = self.combo_type.currentData()
        param = self._collect_param(action_type)

        ok, message = validate_action(action_type, param)
        if not ok:
            notify_warn( _("act.err_title"), message)
            return

        # 存储前的单位换算：sleep 用户填秒，内部存毫秒
        if action_type == "sleep":
            try:
                param = str(int(float(param) * 1000))
            except ValueError:
                param = param  # 理论上不会到这里（validate 已拦截）

        self.result_action = {"type": action_type, "param": param}
        self.accept()

    def get_action(self) -> dict:
        return self.result_action
