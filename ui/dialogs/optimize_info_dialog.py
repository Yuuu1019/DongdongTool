"""一键优化项详情对话框：可停留、可滚动、能装下配置化的开 / 关建议。

替代原来 4 秒即消失的 Toast。内核隔离与游戏模式的判断依据有十几条，
Toast 既装不下也来不及读，而且多行长文容易被裁切。这里用统一的
FramelessDialog 外壳，按 ScanResult.advice 的分区结构渲染：
基本信息 → 原理与代价 → 建议开启 / 建议关闭双栏 → 默认倾向 → 补充说明。

只读：本类不读注册表、不写系统、不替用户决定开或关。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)
from ui import theme

from core.i18n import _, register_listener
from core.optimize import STATE_UNCHECKED
from ui.dialog_frame import FramelessDialog


class OptimizeInfoDialog(FramelessDialog):
    """展示单个 ScanResult 的完整说明；restore_text 由调用方传入，避免
    反向 import optimize_page 造成循环依赖（_restore_text 在那里）。"""

    def __init__(self, parent=None, res=None, restore_text=""):
        super().__init__(parent, _("optimize.info.title"))
        self._res = res
        self._restore_text = restore_text
        self._info_rows = []        # [(QLabel, i18n_key, value)]
        self._section_labels = []   # [(QLabel, i18n_key)]

        self.title_bar.set_title(_("app.title"))
        self.setMinimumWidth(600)
        self.fit_to_screen(680, 760)
        self._build_ui()
        self._retranslate()
        register_listener(self._on_language_changed)

    # ── 构建（只读，不写入任何状态） ──
    def _build_ui(self):
        res = self._res
        root = self.content_layout
        self.set_heading(res.name, "")

        # 基本信息卡：作用 / 适用 / 当前状态 / 提示 / 风险 / 恢复
        base = QFrame()
        base.setObjectName("InfoCard")
        bl = QVBoxLayout(base)
        bl.setContentsMargins(16, 14, 16, 14)
        bl.setSpacing(9)

        rows = [("optimize.info.effect", res.desc)]
        if res.applies:
            rows.append(("optimize.info.applies", res.applies))
        if res.state != STATE_UNCHECKED:
            # detail 本身多以「当前：已开启…」开头；再拼 state_text
            # 会变成「已开启 · 当前：已开启…」，同一句说两遍。
            detail = res.detail or res.state_text
            if detail.startswith("当前："):
                detail = detail[len("当前："):]
            rows.append(("optimize.info.current", detail))
            if res.hint:
                rows.append(("optimize.info.hint", res.hint))
        if res.risk:
            rows.append(("optimize.info.risk", res.risk))
        rows.append(("optimize.info.restore", self._restore_text))

        for key, value in rows:
            bl.addWidget(self._info_label(key, value))
        root.addWidget(base)

        # 配置建议标题（两项都有；其余项目给一句「无需逐条判断」）
        title = QLabel()
        theme.tone(title, "text", 14, bold=True, extra="background: transparent;")
        root.addWidget(title)
        self._section_labels.append((title, "optimize.info.advice"))

        advice = res.advice or {}
        if not advice:
            empty = QLabel()
            empty.setWordWrap(True)
            theme.tone(empty, "muted", 12, extra="background: transparent;")
            root.addWidget(empty)
            self._section_labels.append((empty, "optimize.info.no_advice"))
        else:
            # 结论先行：默认倾向放最前，保证打开对话框首屏就能看见
            # 「游戏机建议关闭内核隔离」，不用先滚动再找。
            if advice.get("default"):
                root.addWidget(self._default_card(advice["default"]))

            if advice.get("principle"):
                note = self._info_label("optimize.info.advice_principle",
                                        advice["principle"])
                root.addWidget(note)

            cols = QHBoxLayout()
            cols.setSpacing(12)
            cols.addWidget(self._advice_col(
                "optimize.info.advice_on", advice.get("on", []), "ok"), 1)
            cols.addWidget(self._advice_col(
                "optimize.info.advice_off", advice.get("off", []), "warn"), 1)
            root.addLayout(cols)

            if advice.get("requirement"):
                root.addWidget(self._info_label(
                    "optimize.info.advice_notes", advice["requirement"]))

        root.addStretch(1)

        foot = self.footer_layout
        foot.addStretch(1)
        self.btn_close = QPushButton()
        self.btn_close.setMinimumWidth(110)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.accept)
        foot.addWidget(self.btn_close)

    def _info_label(self, key, value):
        """「标签：值」一行；标签走 i18n，值来自 core（中文数据不翻译）。"""
        lbl = QLabel()
        lbl.setWordWrap(True)
        theme.tone(lbl, "muted", 12, extra="background: transparent;")
        self._info_rows.append((lbl, key, value))
        return lbl

    def _advice_col(self, key, items, color):
        """建议开启 / 建议关闭单栏：半透明色底，叠在任意主题背景上都协调。"""
        color = theme.OK if color == "ok" else theme.WARN
        card = QFrame()
        # 必须用 #AdviceCol 限定：QLabel 继承自 QFrame，裸写 `QFrame {…}`
        # 会把背景和边框一起套到栏内每一条建议上（Qt 的 QSS 作用于整棵子树）。
        card.setObjectName("AdviceCol")
        card.setStyleSheet(
            f"QFrame#AdviceCol {{ background-color: {theme.rgba(color, 18)};"
            f" border: 1px solid {theme.rgba(color, 76)};"
            f" border-radius: {theme.R_INNER}px; }}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        head = QLabel()
        theme.tone(head, "ok" if color == theme.OK else "warn", 13, bold=True,
                   extra="background: transparent;")
        lay.addWidget(head)
        self._section_labels.append((head, key))

        for text in items:
            item = QLabel("• " + text)
            item.setWordWrap(True)
            theme.tone(item, "muted", 12, extra="background: transparent;")
            lay.addWidget(item)
        lay.addStretch(1)
        return card

    def _default_card(self, text):
        """默认倾向单独高亮：用户明确要求「游戏机建议关闭内核隔离」要看得见。"""
        card = QFrame()
        card.setObjectName("WarningCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        head = QLabel()
        theme.tone(head, "warn", 13, bold=True, extra="background: transparent;")
        lay.addWidget(head)
        self._section_labels.append((head, "optimize.info.advice_default"))

        body = QLabel(text)
        body.setWordWrap(True)
        theme.tone(body, "text", 12, extra="background: transparent;")
        lay.addWidget(body)
        return card

    # ── 语言切换 ──
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(_("optimize.info.title"))
        self.title_bar.set_title(_("app.title"))
        self.head_title.setText(self._res.name)
        self.head_subtitle.setText(_("optimize.info.subtitle"))
        for lbl, key, value in self._info_rows:
            lbl.setText(f"{_(key)}：{value}")
        for lbl, key in self._section_labels:
            lbl.setText(_(key))
        if getattr(self, "btn_close", None) is not None:
            self.btn_close.setText(_("optimize.info.close"))
