"""启动画面：简约卡片 + 真实阶段进度条。

设计原则（对着需求逐条来）：
- **尽早显示**：在 `main()` 里紧接 QApplication 之后创建，先绘制再干重活。
- **不伪造进度**：每个 `set_stage()` 的百分比都对应一个真实初始化阶段
  （读配置 / 载入记录 / 检查恢复点 / 创建主窗口），拿不到精确进度时
  用文字说明当前在做什么，而不是硬编一个假数字。
- **不拖慢启动**：没有 `sleep`，没有逐帧动画循环；只有 160ms 的淡出。
  进度条用 QProgressBar 自绘 chunk，不引入第三方依赖。
- **必须泵事件才能真显示**：`set_stage()` 先 `repaint()` 立即重绘，再主动
  `QApplication.processEvents()`。原因：上一版只 `repaint()` 不跑事件循环，而
  `main()` 全程同步执行、`app.exec()` 直到最后才启动，窗口虽被 `show()` 但从未被
  系统真正映射/呈现，于是"启动动画根本不显示"。改用 `ExcludeUserInputEvents`
  排除用户输入，初始化阶段没有业务定时器在跑，不会重入。
- **失败可控**：`fail()` 把错误画在启动画面上再关闭，由调用方弹正式错误框。
"""

import os
import time

from PySide6.QtCore import Qt, QEventLoop, QPropertyAnimation, QEasingCurve, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel,
    QProgressBar, QVBoxLayout, QWidget,
)

from ui import theme
from core.i18n import _

# 调试开关：DONGYU_SPLASH_DEBUG=1 时打印"出现 / 关闭"的时间戳，
# 便于在真实桌面上核对"启动进程 → 启动画面出现 → 主窗口出现"的时间差。
_SPLASH_DEBUG = os.environ.get("DONGYU_SPLASH_DEBUG") == "1"


def _dbg(msg: str) -> None:
    if _SPLASH_DEBUG:
        print(f"[splash] {time.time():.3f} {msg}", flush=True)

SPLASH_W = 440
SPLASH_H = 236


class _SplashCard(QFrame):
    """启动卡片：圆角 22 玻璃面板 —— 半透明主题 tint + 极淡内高光，无实线边框。

    用 QPainter 抗锯齿自绘（同主界面 ui/frost.py），不再是 QSS border-radius
    的硬切边；颜色现读 ui.theme，换主题自动跟着变。
    """

    RADIUS = 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SplashCard")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

    def paintEvent(self, event):
        from ui import frost
        p = QPainter(self)
        try:
            base = QColor(theme.BG_CARD)
            base.setAlpha(236)          # 半透明主题 tint：透出一点桌面，文字仍高对比
            lift = QColor(255, 255, 255, 14 if not theme.is_dark() else 10)
            frost.paint_glass_panel(p, self.rect(), self.RADIUS, base,
                                    highlight_alpha=16, top_lift=lift)
        finally:
            p.end()


class SplashScreen(QWidget):
    """启动画面。生命周期：`show()` → 多次 `set_stage()` → `finish()` / `fail()`。"""

    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedSize(SPLASH_W, SPLASH_H)

        self._closed = False
        self._failing = False
        self._fade = None

        # ── 卡片（第 202 轮：玻璃卡片，与主界面玻璃卡片同一套语言）──
        self.card = _SplashCard(self)
        self.card.setGeometry(10, 10, SPLASH_W - 20, SPLASH_H - 20)

        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(44)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 170))
        self.card.setGraphicsEffect(shadow)

        root = QVBoxLayout(self.card)
        root.setContentsMargins(30, 26, 30, 22)
        root.setSpacing(0)

        # ── 图标 ──
        icon = QApplication.instance().windowIcon() if QApplication.instance() else None
        icon_row = QHBoxLayout()
        icon_row.setContentsMargins(0, 0, 0, 0)
        if icon is not None and not icon.isNull():
            lbl_icon = QLabel()
            lbl_icon.setPixmap(icon.pixmap(56, 56))
            lbl_icon.setAlignment(Qt.AlignCenter)
            icon_row.addStretch(1)
            icon_row.addWidget(lbl_icon)
            icon_row.addStretch(1)
            root.addLayout(icon_row)
            root.addSpacing(12)

        # ── 名称 ──
        self.lbl_name = QLabel(_("app.title"))
        self.lbl_name.setAlignment(Qt.AlignCenter)
        self.lbl_name.setStyleSheet(
            f"color: {theme.TEXT}; font-size: 20px; font-weight: bold; letter-spacing: 2px;"
        )
        root.addWidget(self.lbl_name)
        root.addSpacing(5)

        self.lbl_tag = QLabel("游戏环境 · 一键就绪")
        self.lbl_tag.setAlignment(Qt.AlignCenter)
        self.lbl_tag.setStyleSheet(
            f"color: {theme.TEXT_DIM}; font-size: 12px; letter-spacing: 1px;"
        )
        root.addWidget(self.lbl_tag)

        root.addStretch(1)

        # ── 进度条 ──
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setStyleSheet(
            f"""
            QProgressBar {{
                background-color: {theme.BG_INPUT};
                border: none;
                border-radius: 3px;
            }}
            QProgressBar::chunk {{
                background-color: {theme.ACCENT};
                border-radius: 3px;
            }}
            """
        )
        root.addWidget(self.bar)
        root.addSpacing(10)

        # ── 阶段文字 + 百分比 ──
        stage_row = QHBoxLayout()
        stage_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_stage = QLabel("正在启动…")
        self.lbl_stage.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        stage_row.addWidget(self.lbl_stage)
        stage_row.addStretch(1)
        self.lbl_pct = QLabel("0%")
        self.lbl_pct.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")
        stage_row.addWidget(self.lbl_pct)
        root.addLayout(stage_row)

        self._center_on_screen()

    # ── 定位 ──
    def _center_on_screen(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(
            geo.center().x() - self.width() // 2,
            geo.center().y() - self.height() // 2,
        )

    # ── 对外接口 ──
    def set_stage(self, text, percent=None):
        """更新阶段文字与进度。

        percent 为 None 时只改文字（进度条停在当前值），不去猜一个假数字。
        """
        if self._closed or self._failing:
            return
        self.lbl_stage.setText(text)
        if percent is not None:
            pct = max(0, min(100, int(percent)))
            # 只前进不回退：初始化阶段有回退会让进度看起来在"抽动"
            if pct >= self.bar.value():
                self.bar.setValue(pct)
            self.lbl_pct.setText(f"{self.bar.value()}%")
        # 立刻重绘，保证长任务开始前画面上已有进度；
        # 再用 processEvents 把 WM_PAINT / 窗口映射事件真正派发出去——
        # 这是"启动画面能真正显示在屏幕上"的关键（之前只 repaint 不泵事件，
        # 窗口创建了却没被系统呈现，app.exec 启动前用户什么都看不到）。
        # ExcludeUserInputEvents 排除用户输入，初始化阶段无业务定时器，不会重入。
        self.repaint()
        app = QApplication.instance()
        if app is not None:
            app.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def finish(self):
        """完成：进度到 100%，淡出后关闭。"""
        if self._closed or self._failing:
            return
        self.set_stage("启动完成", 100)
        _dbg("finish")
        self._fade_out()

    def fail(self, message):
        """初始化失败：把原因写在画面上，短暂停留后关闭（正式提示由调用方弹）。"""
        if self._closed or self._failing:
            return
        self._failing = True
        _dbg("fail")
        self.bar.setStyleSheet(
            f"QProgressBar {{ background-color: {theme.BG_INPUT}; border: none;"
            f" border-radius: 3px; }}"
            f" QProgressBar::chunk {{ background-color: {theme.DANGER};"
            f" border-radius: 3px; }}"
        )
        self.lbl_stage.setText(str(message)[:120])
        self.lbl_stage.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        self.lbl_pct.setText("")
        self.repaint()
        QTimer.singleShot(900, self._fade_out)

    # ── 淡出 ──
    def _fade_out(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._fade = QPropertyAnimation(self, b"windowOpacity", self)
            self._fade.setDuration(180)
            self._fade.setStartValue(1.0)
            self._fade.setEndValue(0.0)
            self._fade.setEasingCurve(QEasingCurve.InQuad)
            self._fade.finished.connect(self.close)
            self._fade.start()
        except Exception:  # noqa: BLE001 - 某些平台不支持窗口透明度
            self.close()
        # ★ 兜底：动画被系统/负载打断时 400ms 后强制关闭。
        #   启动画面绝不能挂在屏幕上，哪怕淡出没跑完。
        QTimer.singleShot(400, self._force_close)

    def _force_close(self):
        try:
            if self.isVisible():
                self.close()
        except Exception:  # noqa: BLE001
            pass


def create_splash(enabled=True):
    """按需创建启动画面；任何异常都不能挡住程序启动。"""
    if not enabled:
        return None
    try:
        splash = SplashScreen()
        splash.show()
        splash.repaint()
        _dbg("shown")
        app = QApplication.instance()
        if app is not None:
            # 首次映射窗口必须泵一次事件，否则窗口虽被 show() 却没被系统呈现
            app.processEvents()
        return splash
    except Exception:  # noqa: BLE001
        return None
