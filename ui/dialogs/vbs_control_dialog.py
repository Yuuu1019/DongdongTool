"""
内存完整性启用/禁用确认对话框（应用内开关 UI）

安全约束：
- 只在用户主动点击「确认{启用/禁用}」后，才调用 core.vbs_control.apply_memory_integrity
  并以 confirmed=True 进入真实执行逻辑；绝不静默修改。
- 禁用模式强制展示「将降低系统安全防护」警告（二次确认）。
- 测试可注入 backend（InMemoryBackend），不触碰真实系统。
- 生产用法（backend=None）会走 RealVBSBackend，那一步才是真实写 HKLM；
  因此测试务必注入 backend，不要把对话框指向真实后端再点确认。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QVBoxLayout, QLabel, QPushButton, QFrame,
)
from PySide6.QtCore import Qt

from core import vbs_control
from ui import theme
from core.i18n import _, register_listener, tr
from ui.dialog_frame import FramelessDialog
from core.vbs_control import (
    ST_PENDING_REBOOT, ST_ENABLED, ST_DISABLED, ST_UNKNOWN,
)


class VBSControlDialog(FramelessDialog):
    def __init__(self, parent=None, target=True, backend=None):
        super().__init__(parent, _("vbs.title_on") if target else _("vbs.title_off"))
        self._target = target          # True=启用，False=禁用
        self._backend = backend        # 注入；生产为 None → RealVBSBackend
        self._last_result = None       # 供测试读取执行结果
        self._info = {}                # 最近一次读到的状态（供重翻复用）
        # 标题栏挂应用名，内容区大标题才是这次操作做什么
        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(480)
        self.resize(520, 300)
        self.fit_to_content(520, 560, 250)
        self._build_ui()
        self._refresh()
        # 订阅语言切换：改语言后已打开的确认框立即重翻
        register_listener(self._on_language_changed)

    def _build_ui(self):
        root = self.content_layout

        # 页头：标题 + 当前状态（状态行由 _retranslate 填，避免先写死中文）
        self.set_heading("", "")
        self.title_label = self.head_title
        self.current_label = self.head_subtitle

        # 警告卡（禁用时显眼，启用时温和提示）
        self.warn_frame = QFrame()
        self.warn_frame.setObjectName("WarningCard")
        wlay = QVBoxLayout(self.warn_frame)
        wlay.setContentsMargins(14, 11, 14, 11)
        self.warn_label = QLabel()
        theme.tone(self.warn_label, "warn", 12, extra="line-height: 1.6;")
        self.warn_label.setWordWrap(True)
        wlay.addWidget(self.warn_label)
        root.addWidget(self.warn_frame)

        self.result_label = QLabel("")
        self.result_label.setObjectName("HintText")
        self.result_label.setWordWrap(True)
        root.addWidget(self.result_label)
        root.addStretch(1)

        # ── 底部按钮（固定在滚动区外） ──
        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("vbs.cancel"))
        self.btn_cancel.setMinimumWidth(96)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_confirm = QPushButton(
            _("vbs.confirm_on") if self._target else _("vbs.confirm_off")
        )
        if not self._target:
            self.btn_confirm.setObjectName("DangerButton")
        else:
            self.btn_confirm.setObjectName("PrimaryButton")
        self.btn_confirm.setMinimumWidth(120)
        self.btn_confirm.setCursor(Qt.PointingHandCursor)
        self.btn_confirm.clicked.connect(self._on_confirm)
        self.footer_layout.addWidget(self.btn_confirm)

    def _refresh(self):
        backend = self._backend
        if backend is None:
            from core.vbs_control import RealVBSBackend
            backend = RealVBSBackend()
        self._info = backend.read_state()
        self._retranslate()

    # ──────────────────── 语言切换 ────────────────────
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """重翻确认框文案（只改文字，不重新探测、不写入任何系统设置）。

        状态标签 / 警告正文 / 执行结果说明来自 core（中文数据），按既有
        边界不翻译：这里只翻对话框自己生成的标题、前缀与按钮。
        """
        title = _("vbs.title_on") if self._target else _("vbs.title_off")
        self.setWindowTitle(title)
        self.title_bar.set_title(_("app.title"))

        info = self._info or {}
        text = tr("vbs.current", label=info.get("label") or _("vbs.unknown"))
        if info.get("detail"):
            text += "\n" + info["detail"]
        # 标题 + 当前状态一起交给页头，切语言时不会两个控件各自为政
        self.set_heading(title, text)
        self.warn_label.setText(vbs_control.warning_for(self._target))
        self.warn_frame.setVisible(True)

        self.btn_cancel.setText(_("vbs.cancel"))
        self.btn_confirm.setText(
            _("vbs.confirm_on") if self._target else _("vbs.confirm_off")
        )
        self._render_result()

    def _render_result(self):
        """把最近一次执行结果写回结果标签（无结果时留空）。"""
        result = self._last_result
        if not result:
            return
        if result["ok"]:
            if result["state"] == ST_PENDING_REBOOT:
                color = "warn"
            else:
                color = "ok"
        else:
            color = "danger"
        theme.tone(self.result_label, color, 12, extra="line-height: 1.6;")
        self.result_label.setText(
            tr("vbs.result", label=result["label"], detail=result["detail"])
        )

    def _on_confirm(self):
        """最终确认：进入真实执行逻辑。"""
        self._do_apply()

    def _do_apply(self):
        """执行启用/禁用（进入真实逻辑）。测试可直接调用以验证流程。"""
        result = vbs_control.apply_memory_integrity(
            self._target, confirmed=True, backend=self._backend
        )
        self._last_result = result
        self._show_result(result)
        return result

    def _show_result(self, result):
        # 结果文案与配色统一交给 _render_result（_refresh → _retranslate 会调用），
        # 这样切语言后连结果说明一起重翻，不会留在旧语言。
        self._last_result = result
        self._refresh()
        if result["state"] in (ST_ENABLED, ST_DISABLED, ST_PENDING_REBOOT):
            self.btn_confirm.setEnabled(False)
