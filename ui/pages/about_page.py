"""
关于页面（接入全界面中英文切换，第 42 轮）。
"""

from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QLabel, QFrame
from PySide6.QtCore import Qt

from ui.page_shell import PageShell, SectionCard, centered_row
from ui import theme
from core.i18n import _, tr, register_listener
from core.appinfo import APP_VERSION


# 版本号唯一来源在 core/appinfo.py（侧栏品牌区也用它）
_APP_VERSION = APP_VERSION


def _app_icon():
    """取应用图标。

    ★ 不从 core.app_icon 直接取：那个模块尚未纳入版本库，
      直接 import 会让"干净检出"跑不起来。QApplication 的窗口图标
      main() 里已经设过，这里取同一份即可。
    """
    app = QApplication.instance()
    return app.windowIcon() if app is not None else None


class AboutPage(QWidget):
    def __init__(self):
        super().__init__()
        self._build_ui()
        register_listener(self._on_language_changed)

    def _build_ui(self):
        shell = PageShell(self)
        shell.add_header(_("about.title"), _("about.subtitle"))
        layout = shell.layout
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        card = SectionCard()
        card.body.setSpacing(10)

        # 应用图标（与标题栏/托盘同一份资源），居中
        icon = _app_icon()
        if icon is not None and not icon.isNull():
            icon_label = QLabel()
            icon_label.setPixmap(icon.pixmap(72, 72))
            icon_label.setAlignment(Qt.AlignCenter)
            card.body.addWidget(icon_label)

        self.name1 = QLabel(_("about.app_name"))
        self.name1.setAlignment(Qt.AlignCenter)
        theme.tone(self.name1, "text", 26, bold=True, extra="background: transparent;")
        card.body.addWidget(self.name1)

        name2 = QLabel("Dongdong Game Assistant")
        name2.setAlignment(Qt.AlignCenter)
        theme.tone(name2, "dim", theme.FS_CARD_TITLE,
                   extra="background: transparent; letter-spacing: 1px;")
        card.body.addWidget(name2)

        card.body.addSpacing(8)

        self.ver = QLabel(tr("about.version", v=_APP_VERSION))
        self.ver.setAlignment(Qt.AlignCenter)
        theme.tone(self.ver, "muted", theme.FS_BODY, extra="background: transparent;")
        card.body.addWidget(self.ver)

        self.author = QLabel(_("about.author"))
        self.author.setAlignment(Qt.AlignCenter)
        theme.tone(self.author, "muted", theme.FS_BODY, extra="background: transparent;")
        card.body.addWidget(self.author)

        self.github = QLabel()
        self.github.setAlignment(Qt.AlignCenter)
        self.github.setOpenExternalLinks(True)
        self.github.setStyleSheet("background: transparent;")
        self._apply_link_style()
        theme.register_listener(self._apply_link_style)
        card.body.addWidget(self.github)

        layout.addWidget(card)
        layout.addStretch()

    def _apply_link_style(self):
        """链接色写进富文本，换主题时由 theme 监听回调重设。"""
        style_attr = getattr(self, "github", None)
        if style_attr is None:
            return
        self.github.setText(
            '<a href="https://github.com/Yuuu1019" '
            f'style="color: {theme.ACCENT_TEXT}; text-decoration: none;">'
            'github.com/Yuuu1019</a>'
        )

    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """语言切换后刷新本页所有静态文字（已打开页面即时更新）。"""
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("about.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("about.subtitle"))
        self.name1.setText(_("about.app_name"))
        self.ver.setText(tr("about.version", v=_APP_VERSION))
        self.author.setText(_("about.author"))
