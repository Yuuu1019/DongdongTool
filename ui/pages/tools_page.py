"""
实用工具页面

当前提供：定时关机 / 取消关机，以及从「一键优化」迁移过来的实用工具
（内存工作集回收、监视器开关、电源计划）。

布局：
- 第一层是「启动器」：一个个小的圆角矩形卡片组成的网格，每张卡片标题在
  上方、副标题在下方；点击某张卡片进入该工具的详情界面。
- 第二层是「详情」：每个工具一个详情页（定时关机/取消关机沿用原界面，
  内存回收 / 监视器开关 / 电源计划为新增详情）。详情页左上角有「← 返回」回到卡片网格。

安全约定（与 core.tools 一致）：
- 只有在用户二次确认之后才会调用 Windows 的 shutdown 命令；
- 启动软件、打开本页、切回卡片网格都不会安排或取消任何关机计划；
- 取消关机走的是系统的 `shutdown /a`，会取消系统里所有待执行关机，
  不只是本软件安排的，界面上如实告知；
- 本软件只记录自己安排的计划，并会保存到配置文件；正常情况本软件重启后仍能显示。
  但记录只是「本软件看到的」，不等于 Windows 里仍有待执行的关机。
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QLineEdit, QMessageBox, QButtonGroup, QCheckBox,
    QStackedWidget, QGridLayout, QSizePolicy, QSlider,
)
from PySide6.QtCore import Qt, QTimer, QThread, Signal, QRectF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

import time as _time
from datetime import datetime, timedelta

from ui.frost import CardFrame
from core.tools import (
    PRESET_MINUTES, MIN_MINUTES, MAX_MINUTES, ABORT_WARNING,
    ToolsWorker, validate_minutes, format_duration, pending_shutdown,
    clear_expired_record, STATE_NONE, STATE_FUTURE, STATE_EXPIRED, STATE_INVALID,
)
from core.optimize import MemoryItem, clean_memory
from core import power_plan
from core import time_sync as _time_sync
from core.config import Config
from core.snapshot import SnapshotStore
from core.logger import Logger
from core.i18n import _, tr, register_listener
from ui.page_shell import PageShell, centered_row
from ui.dialog_frame import ConfirmDialog, ConfirmGlyph
from ui.notify import notify_info, notify_warn, notify_error
from ui import theme
from ui.widgets import NoWheelComboBox, AutoHideLabel


WARN_COLOR = "warn"
OK_COLOR = "ok"
FAIL_COLOR = "danger"
IDLE_COLOR = "muted"
BUSY_COLOR = "accent"

# 详情页与卡片内的统一按钮高度
BTN_H = 34


def _ts_auto_enabled():
    """启动自动同步开关的当前值（默认开）。读不到就当开。"""
    try:
        return _time_sync.auto_sync_enabled()
    except Exception:                          # noqa: BLE001
        return True


def _paint_tool_glyph(p, kind, rect, color):
    """24-unit line glyphs for the tool launcher badges (crisp at any DPI)."""
    p.save()
    p.translate(rect.x(), rect.y())
    p.scale(rect.width() / 24.0, rect.height() / 24.0)
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if kind == "memory":
        p.drawRoundedRect(QRectF(6, 7, 12, 10), 2, 2)
        p.drawLine(9, 4, 9, 7); p.drawLine(15, 4, 15, 7)
        p.drawLine(9, 17, 9, 20); p.drawLine(15, 17, 15, 20)
        p.drawLine(3, 10, 6, 10); p.drawLine(3, 14, 6, 14)
        p.drawLine(18, 10, 21, 10); p.drawLine(18, 14, 21, 14)
    elif kind == "vibrance":
        p.drawEllipse(QRectF(8, 8, 8, 8))
        for x1, y1, x2, y2 in ((12, 2, 12, 5), (12, 19, 12, 22), (2, 12, 5, 12),
                               (19, 12, 22, 12), (5, 5, 7, 7), (17, 17, 19, 19),
                               (19, 5, 17, 7), (7, 17, 5, 19)):
            p.drawLine(x1, y1, x2, y2)
    elif kind == "monitor":
        p.drawRoundedRect(QRectF(3, 4, 18, 12), 2, 2)
        p.drawLine(9, 20, 15, 20); p.drawLine(12, 16, 12, 20)
        p.drawLine(7, 12, 10, 9); p.drawLine(10, 9, 14, 12); p.drawLine(14, 12, 17, 8)
    elif kind == "power":
        p.drawArc(QRectF(4, 4, 16, 16), 120 * 16, 300 * 16)
        p.drawLine(12, 2.5, 12, 11)
    elif kind == "timesync":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawLine(12, 7, 12, 12); p.drawLine(12, 12, 16, 14)
        p.drawLine(18, 4, 21, 4); p.drawLine(21, 4, 21, 7)
    elif kind == "shutdown":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawLine(12, 8, 12, 12)
        p.drawLine(12, 12, 14, 14)
        p.drawLine(5, 2, 5, 5); p.drawLine(5, 5, 8, 5)
    elif kind == "winupdate":
        p.drawArc(QRectF(4, 4, 16, 16), 35 * 16, 285 * 16)
        p.drawLine(18, 3, 18, 7); p.drawLine(18, 7, 14, 7)
        p.drawRoundedRect(QRectF(9, 9, 6, 6), 1, 1)
    else:
        p.drawRoundedRect(QRectF(5, 5, 14, 14), 3, 3)
        p.drawEllipse(QRectF(9, 9, 6, 6))
    p.restore()


class _ToolBadge(QWidget):
    """画在卡片左侧的 38px 渐层徽章。颜色跟随主题，不引入位图。"""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(38, 38)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            rect = QRectF(0.5, 0.5, 37.0, 37.0)
            bg = QColor(theme.ACCENT_SOFT)
            bg.setAlpha(190 if theme.is_dark() else 150)
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, 12.0, 12.0)
            edge = QColor(theme.ACCENT_LINE)
            edge.setAlpha(150)
            pen = QPen(edge)
            pen.setWidthF(1.0)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect, 12.0, 12.0)
            _paint_tool_glyph(p, self._kind, QRectF(8.5, 8.5, 21.0, 21.0), theme.ACCENT_TEXT)
        finally:
            p.end()


class ToolCard(CardFrame):
    """流光工具卡：图标徽章 + 左对齐标题/副标题 + 进入箭头。"""

    def __init__(self, title, subtitle, on_click, parent=None, tool_id="generic"):
        super().__init__(parent, panel_kind="tool")
        self.setObjectName("ToolCard")
        self._on_click = on_click
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(190, 96)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        h = QHBoxLayout(self)
        h.setContentsMargins(16, 14, 14, 14)
        h.setSpacing(11)
        self._badge = _ToolBadge(tool_id, self)
        h.addWidget(self._badge, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)
        text_col.addStretch(1)

        self._title_label = QLabel(title)
        t = self._title_label
        t.setObjectName("ToolCardTitle")
        t.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        text_col.addWidget(t)

        self._subtitle_label = QLabel(subtitle)
        s = self._subtitle_label
        s.setObjectName("ToolCardSubtitle")
        s.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        s.setWordWrap(True)
        text_col.addWidget(s)

        text_col.addStretch(1)
        h.addLayout(text_col, 1)

        arrow = QLabel("›")
        arrow.setObjectName("ToolCardArrow")
        arrow.setAlignment(Qt.AlignCenter)
        arrow.setFixedWidth(14)
        h.addWidget(arrow, 0, Qt.AlignVCenter)

    def mousePressEvent(self, event):
        self._on_click()
        super().mousePressEvent(event)


class _MemoryWorker(QThread):
    """在后台线程回收内存工作集，避免界面卡顿；不结束进程、不改持久设置。"""

    finished = Signal(bool, str)

    def run(self):
        try:
            ok, msg = clean_memory()
        except Exception as e:  # noqa: BLE001
            ok, msg = False, tr("tools.memory.worker_fail", e=e)
        self.finished.emit(ok, msg)


class _TimeSyncWorker(QThread):
    """后台执行时间同步：网络请求绝不在主线程做（参照色板卡顿的教训）。

    ★ SNTP 要等 UDP 超时、HTTPS 回退还要 TLS 握手，主线程做必然卡住首屏。
    ★ 结果通过 done 信号回主线程；这里只负责跑，不碰任何控件。
    """

    done = Signal(bool, str, str)          # ok, status, message

    def run(self):
        try:
            from core import time_sync
            ok, status, data = time_sync.sync_now()
            self.done.emit(ok, status, data.get("message", ""))
        except Exception as e:             # noqa: BLE001
            self.done.emit(False, "fail", tr("tools.timesync.res_fail") + f"：{e}")


class _MonitorWorker(QThread):
    """后台线程执行监视器一键全开 / 全关，避免界面卡顿；需管理员权限。"""

    finished = Signal(bool, str)

    def __init__(self, enable):
        super().__init__()
        self._enable = enable

    def run(self):
        try:
            from core import monitor
            ok, msg = monitor.toggle_all_monitors(self._enable)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"执行异常：{e}"
        self.finished.emit(ok, msg)


class _VibranceWorker(QThread):
    """数字振动读写放到线程里，避免 NVAPI 调用卡 UI。"""

    done = Signal(bool, str, int)          # ok, message, level

    def __init__(self, action, level=0, parent=None):
        super().__init__(parent)
        self._action = action
        self._level = level

    def run(self):
        try:
            from core.vibrance import Vibrance
            v = Vibrance()
            if not v.supported:
                self.done.emit(False, v.last_error or "数字振动不可用", -1)
                return
            if self._action == "get":
                self.done.emit(True, "", v.get_level())
                return
            if self._action == "apply":
                out = v.set_level(self._level)
                back = v.get_level()
                if int(back) != int(out["level"]):
                    self.done.emit(False, _("tools.vibrance.verify_failed"), back)
                else:
                    self.done.emit(True, "", back)
                return
            if self._action == "reset":
                out = v.set_level(50)
                self.done.emit(True, "", out["level"])
                return
            self.done.emit(False, "unknown action", -1)
        except Exception as e:                 # noqa: BLE001
            self.done.emit(False, str(e), -1)


class _UpdateWorker(QThread):
    """后台执行停止 / 恢复更新：要起 sc.exe，不能占 UI 线程。"""

    finished = Signal(bool, str, str)

    def __init__(self, action):
        super().__init__()
        self._action = action

    def run(self):
        try:
            from core import windows_update as wu
            if self._action == "stop":
                ok, code, detail = wu.stop_updates()
            else:
                ok, code, detail = wu.resume_updates()
        except Exception as e:                         # noqa: BLE001
            ok, code, detail = False, "error", str(e)
        self.finished.emit(ok, code, detail)


class ToolsPage(QWidget):
    def __init__(self):
        super().__init__()
        self._selected_minutes = None   # 预设选中的分钟数
        self._plan = None               # 本软件记录的计划（dict）
        self._workers = []              # 运行中的后台线程：不能提前释放引用
        self._done_workers = []         # 已结束的线程（只留引用供退出时收尾）
        self._busy = False
        self._tool_cards = []           # [(tool_id, ToolCard)]，供测试 / 导航
        self._detail_titles = []        # [(key, QLabel)]，详情页标题，供重翻
        self._back_buttons = []         # 「← 返回」按钮，供重翻

        self._build_ui()

        # 只读本软件的内存记录：不查询、不修改、不取消任何系统计划
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._refresh_plan(initial=True)
        # 默认停在卡片网格（详情堆栈隐藏），停掉倒计时计时器
        self._show_launcher()

        # 订阅语言切换：全局设置改语言后本页立即重翻
        register_listener(self._on_language_changed)

    # ══════ 语言切换 ══════
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """语言切换后重翻静态文案；不重建界面、不动任何计划或系统设置。"""
        shell = getattr(self, "_shell", None)
        if shell is not None:
            shell.title_label.setText(_("tools.title"))
            shell.subtitle_label.setText(_("tools.subtitle"))
        for key, label in getattr(self, "_detail_titles", []):
            label.setText(_(key))
        for btn in getattr(self, "_back_buttons", []):
            btn.setText(_("tools.back"))
        for _tid, card in getattr(self, "_tool_cards", []):
            keys = getattr(card, "i18n_keys", None)
            if not keys:
                continue
            card._title_label.setText(_(keys[0]))
            card._subtitle_label.setText(_(keys[1]))
        for btn, key in (
            (getattr(self, "_btn_memory", None), "tools.memory.reclaim"),
            (getattr(self, "btn_monitor_on", None), "tools.monitor.all_on"),
            (getattr(self, "btn_monitor_off", None), "tools.monitor.all_off"),
            (getattr(self, "_btn_ts_sync", None), "tools.timesync.sync"),
        ):
            if btn is not None:
                btn.setText(_(key))
        # 时间同步：提示文字 / 当前时间 / 上次结果 / 勾选项都要重翻
        ts_hint = getattr(self, "_ts_hint", None)
        if ts_hint is not None:
            ts_hint.setText(_("tools.timesync.hint"))
        if getattr(self, "ts_now", None) is not None:
            self.ts_now.setText(tr("tools.timesync.current", now=self._now_text()))
        if getattr(self, "ts_auto", None) is not None:
            self.ts_auto.setText(_("tools.timesync.auto"))
        if getattr(self, "ts_last", None) is not None and not getattr(
                self, "_ts_busy", False):
            self._refresh_ts_last()
        self.btn_schedule.setText(_("tools.shutdown.schedule"))
        self.btn_cancel.setText(_("tools.shutdown.cancel"))
        self.btn_clear.setText(_("tools.shutdown.clear"))
        self.btn_clear.setToolTip(_("tools.shutdown.clear_tip"))
        self.power_current_label.setText(
            tr(
                "tools.power.current",
                name=getattr(self, "_power_active_name", "")
                or _("tools.power.unreadable"),
            )
            if getattr(self, "_power_active_loaded", False)
            else _("tools.power.current_checking")
        )
        for combo, key in (
            (self.power_combo, "tools.power.combo_ph"),
            (self.power_preset_combo, "tools.power.preset_ph"),
        ):
            if combo.count():
                combo.setItemText(0, _(key))
        self.btn_apply_power.setText(_("tools.power.apply"))
        self.btn_restore_power.setText(_("tools.power.restore"))
        self.btn_lock_power.setText(_("tools.power.lock"))
        self.btn_unlock_power.setText(_("tools.power.unlock"))
        self.btn_apply_preset.setText(_("tools.power.preset_apply"))
        # 状态行按当前状态重绘（只改文字，不查系统、不动计划）
        state = self._plan["state"] if self._plan is not None else STATE_NONE
        if state == STATE_FUTURE:
            self._tick()
        elif state == STATE_EXPIRED:
            self._show_expired()
        elif state == STATE_INVALID:
            self._show_invalid()
        else:
            self._show_none()
        # 锁定行/按钮可用性按本地记录重绘（不调 powercfg）
        self._update_power_lock_ui()
        if self.power_preset_combo.currentData() is None:
            self.power_preset_desc.setText(_("tools.power.preset_desc_ph"))

    # ══════ 界面（启动器 + 详情堆栈） ══════
    def _build_ui(self):
        shell = PageShell(self)
        shell.add_header(
            _("tools.title"), _("tools.subtitle")
        )
        self._shell = shell
        layout = shell.layout

        # ★ 数字振动必须先探测：卡片网格在详情之前构建，
        #   探测放在网格之后会导致「支持的机器也不出卡片」
        self._vib = None
        try:
            from core.vibrance import Vibrance
            self._vib = Vibrance()
        except Exception as e:                 # noqa: BLE001
            Logger.warn(f"数字振动探测失败：{e}")

        # ── 启动器：圆角矩形卡片网格（标题在上，点击进入详情） ──
        self._launcher = self._build_launcher()
        layout.addWidget(self._launcher)

        # ── 详情堆栈：每个工具一个详情页 ──
        self._stack = QStackedWidget()
        self._stack.setObjectName("ToolDetailStack")
        layout.addWidget(self._stack)

        self._idx_shutdown, _extra = self._add_detail(
            "tools.detail.shutdown", self._build_shutdown_body()
        )
        self._idx_memory, _extra = self._add_detail(
            "tools.detail.memory", self._build_memory_body()
        )
        self._idx_monitor, _extra = self._add_detail(
            "tools.detail.monitor", self._build_monitor_body()
        )
        self._idx_power, _extra = self._add_detail(
            "tools.detail.power", self._build_power_body()
        )
        self._idx_winupdate, _extra = self._add_detail(
            "tools.detail.winupdate", self._build_winupdate_body()
        )
        self._idx_timesync, _extra = self._add_detail(
            "tools.detail.timesync", self._build_timesync_body()
        )
        self._idx_vibrance = None
        if self._vib is not None and self._vib.supported:
            self._idx_vibrance, _extra = self._add_detail(
                "tools.detail.vibrance", self._build_vibrance_body()
            )

    # ── 启动器卡片网格 ──
    def _build_launcher(self):
        grid = QWidget()
        g = QGridLayout(grid)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(theme.GAP)
        g.setAlignment(Qt.AlignTop)

        # ★ 卡片顺序按用户 2026-12-18 指定：
        #   内存回收 → 数字振动 → 监视器开关 → 电源计划 → 时间同步 → 定时关机 → Windows 更新
        #   数字振动仅在 NVIDIA DVC 可用时出现，插在内存回收之后。
        tools = [
            ("memory", "tools.card.memory", "tools.card.memory_sub"),
            ("monitor", "tools.card.monitor", "tools.card.monitor_sub"),
            ("power", "tools.card.power", "tools.card.power_sub"),
            ("timesync", "tools.card.timesync", "tools.card.timesync_sub"),
            ("shutdown", "tools.card.shutdown", "tools.card.shutdown_sub"),
            ("winupdate", "tools.card.winupdate", "tools.card.winupdate_sub"),
        ]
        if getattr(self, "_vib", None) is not None and self._vib.supported:
            tools.insert(1, ("vibrance", "tools.card.vibrance",
                             "tools.card.vibrance_sub"))
        # ★ 3 列在 760 宽窗口里会横向溢出（栅格最小 700px）。2 列后最小宽度
        #   约 250px，小屏也完整；卡片本身更宽，点起来反而更好点。
        cols = 2
        self._tool_cards = []
        for i, (tid, title_key, sub_key) in enumerate(tools):
            card = ToolCard(
                _(title_key), _(sub_key), lambda t=tid: self._open_tool(t),
                tool_id=tid,
            )
            card.i18n_keys = (title_key, sub_key)
            row = i // cols
            g.addWidget(card, row, i % cols)
            # 卡片行不拉伸：窗口变高时高度留给底部占位行，卡片保持固有高度
            g.setRowStretch(row, 0)
            self._tool_cards.append((tid, card))
        # 底部占位行吸收多余高度，确保卡片永远不被列拉满（图七修复）
        g.setRowStretch((len(tools) + cols - 1) // cols, 1)
        return grid

    def _add_detail(self, title_key, body):
        """把 body 包一层「返回 + 标题」容器，加进详情堆栈，返回 (index, 容器)。"""
        container = QWidget()
        v = QVBoxLayout(container)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(theme.GAP_S)

        top = QHBoxLayout()
        top.setSpacing(theme.GAP_S)

        back = QPushButton(_("tools.back"))
        self._back_buttons.append(back)
        back.setObjectName("SecondaryButton")
        back.setCursor(Qt.PointingHandCursor)
        back.setFixedHeight(BTN_H)
        back.clicked.connect(self._show_launcher)
        top.addWidget(back)

        t = QLabel(_(title_key))
        t.setObjectName("CardTitle")
        self._detail_titles.append((title_key, t))
        top.addWidget(t, 1)
        v.addLayout(top)

        v.addWidget(body)
        v.addStretch()
        idx = self._stack.addWidget(container)
        return idx, container

    def _show_launcher(self):
        """回到卡片网格：隐藏详情堆栈，并停掉定时关机的倒计时计时器。"""
        self._launcher.setVisible(True)
        self._stack.setVisible(False)
        self._timer.stop()

    def _open_tool(self, tool_id):
        """点击卡片：隐藏网格、显示对应详情；定时器 / 内存状态按需刷新。"""
        idx = {
            "shutdown": self._idx_shutdown,
            "memory": self._idx_memory,
            "monitor": self._idx_monitor,
            "power": self._idx_power,
            "winupdate": self._idx_winupdate,
            "timesync": self._idx_timesync,
            "vibrance": self._idx_vibrance,
        }.get(tool_id)
        if idx is None:
            return
        self._launcher.setVisible(False)
        self._stack.setVisible(True)
        self._stack.setCurrentIndex(idx)
        if tool_id == "shutdown":
            self._refresh_plan()      # 重新计算倒计时并（若有必要）启动计时器
        elif tool_id == "memory":
            self._refresh_memory()
        elif tool_id == "power":
            self._refresh_power_plans()   # 打开电源卡才读 powercfg（避免构造期调系统命令）
        elif tool_id == "winupdate":
            self._refresh_update_status()  # 只读注册表，代价极小
        elif tool_id == "timesync":
            self._refresh_ts_last()        # 只读 Config，不发网络请求
        elif tool_id == "vibrance":
            self._refresh_vibrance()

    # ── 定时关机 / 取消关机 详情（沿用原界面） ──
    def _build_shutdown_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        # ── 风险提示 ──
        warn_card = QFrame()
        warn_card.setObjectName("WarningCard")
        warn_layout = QVBoxLayout(warn_card)
        warn_layout.setContentsMargins(20, 14, 20, 14)
        warn_layout.setSpacing(6)

        warn_title = QLabel(_("tools.shutdown.warn_title"))
        warn_title.setAlignment(Qt.AlignHCenter)
        theme.tone(warn_title, "warn", 13, bold=True)
        warn_layout.addWidget(warn_title)

        warn_text = QLabel(_("tools.shutdown.warn_text"))
        warn_text.setWordWrap(True)
        warn_text.setAlignment(Qt.AlignHCenter)
        theme.tone(warn_text, "muted", 12)
        warn_layout.addWidget(warn_text)

        bl.addWidget(warn_card)

        # ── 选择时间 ──
        pick_card = CardFrame()
        pick_card.setObjectName("Card")
        pick_layout = QVBoxLayout(pick_card)
        pick_layout.setContentsMargins(20, 16, 20, 16)
        pick_layout.setSpacing(12)

        pick_title = QLabel(_("tools.shutdown.pick_title"))
        pick_title.setObjectName("CardTitle")
        pick_title.setAlignment(Qt.AlignHCenter)
        pick_layout.addWidget(pick_title)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(10)
        self._preset_group = QButtonGroup(self)
        self._preset_group.setExclusive(True)
        self.preset_buttons = {}
        preset_row.addStretch(1)
        for minutes in PRESET_MINUTES:
            btn = QPushButton(self._preset_text(minutes))
            btn.setCheckable(True)
            btn.setFixedSize(96, 34)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(
                lambda _checked=False, m=minutes: self._on_preset(m)
            )
            self._preset_group.addButton(btn)
            preset_row.addWidget(btn)
            self.preset_buttons[minutes] = btn
        preset_row.addStretch(1)
        pick_layout.addLayout(preset_row)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(10)
        custom_row.addStretch(1)
        custom_label = QLabel(_("tools.shutdown.custom_label"))
        theme.tone(custom_label, "muted", 13)
        custom_row.addWidget(custom_label)

        self.custom_input = QLineEdit()
        self.custom_input.setFixedWidth(120)
        self.custom_input.setPlaceholderText(
            f"{MIN_MINUTES} - {MAX_MINUTES}"
        )
        # 用 textEdited（用户输入）而非 textChanged：程序化清空输入框时不会误判为「改用自定义」
        self.custom_input.textEdited.connect(self._on_custom_edited)
        self.custom_input.returnPressed.connect(self._on_schedule)
        custom_row.addWidget(self.custom_input)

        range_label = QLabel(
            tr("tools.shutdown.range", low=MIN_MINUTES, high=MAX_MINUTES)
        )
        # 第 202 轮：允许换行，窄窗口（760 宽 + 悬浮侧栏）下不把卡片撑出横向滚动
        range_label.setWordWrap(True)
        theme.tone(range_label, "dim", 12)
        custom_row.addWidget(range_label, 1)
        custom_row.addStretch(1)
        pick_layout.addLayout(custom_row)

        bl.addWidget(pick_card)

        # ── 状态 ──
        status_card = CardFrame()
        status_card.setObjectName("Card")
        self.status_layout = QVBoxLayout(status_card)
        self.status_layout.setContentsMargins(20, 16, 20, 16)
        self.status_layout.setSpacing(8)

        status_title = QLabel(_("tools.shutdown.status_title"))
        status_title.setObjectName("CardTitle")
        status_title.setAlignment(Qt.AlignHCenter)
        self.status_layout.addWidget(status_title)

        self.countdown_label = QLabel(_("tools.shutdown.status_none"))
        self.countdown_label.setAlignment(Qt.AlignHCenter)
        theme.tone(self.countdown_label, "muted", 20, bold=True)
        self.status_layout.addWidget(self.countdown_label)

        self.status_detail = QLabel(_("tools.shutdown.detail_none_init"))
        self.status_detail.setWordWrap(True)
        self.status_detail.setAlignment(Qt.AlignHCenter)
        theme.tone(self.status_detail, "dim", 12)
        self.status_layout.addWidget(self.status_detail)

        bl.addWidget(status_card)

        # ── 操作 ──
        act_card = CardFrame()
        act_card.setObjectName("Card")
        act_layout = QVBoxLayout(act_card)
        act_layout.setContentsMargins(20, 16, 20, 16)
        act_layout.setSpacing(10)

        self.btn_schedule = QPushButton(_("tools.shutdown.schedule"))
        self.btn_schedule.setObjectName("PrimaryButton")
        self.btn_schedule.setFixedSize(120, 36)
        self.btn_schedule.setCursor(Qt.PointingHandCursor)
        self.btn_schedule.clicked.connect(self._on_schedule)

        self.btn_cancel = QPushButton(_("tools.shutdown.cancel"))
        self.btn_cancel.setObjectName("DangerButton")
        self.btn_cancel.setFixedSize(120, 36)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._on_cancel)

        # 「清除本地记录」只删本软件保存的过期/无效记录，绝不调用系统命令
        self.btn_clear = QPushButton(_("tools.shutdown.clear"))
        self.btn_clear.setObjectName("DangerButton")
        self.btn_clear.setFixedSize(120, 36)
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.setToolTip(_("tools.shutdown.clear_tip"))
        self.btn_clear.clicked.connect(self._on_clear_record)

        act_layout.addLayout(centered_row(
            self.btn_schedule, self.btn_cancel, self.btn_clear
        ))

        self.status_label = QLabel(_("tools.status.idle"))
        self.status_label.setAlignment(Qt.AlignHCenter)
        theme.tone(self.status_label, "muted", 13)
        act_layout.addWidget(self.status_label)

        bl.addWidget(act_card)
        bl.addStretch()
        return body

    # ── 内存工作集回收 详情 ──
    def _build_memory_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        info = QLabel(_("tools.memory.info"))
        info.setObjectName("HintText")
        info.setWordWrap(True)
        bl.addWidget(info)

        self.memory_status = QLabel(_("tools.memory.idle"))
        self.memory_status.setAlignment(Qt.AlignHCenter)
        theme.tone(self.memory_status, "muted", 13)
        bl.addWidget(self.memory_status)

        btn = QPushButton(_("tools.memory.reclaim"))
        self._btn_memory = btn
        btn.setObjectName("PrimaryButton")
        btn.setFixedSize(140, BTN_H)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self._on_memory_reclaim)
        bl.addWidget(btn, 0, Qt.AlignHCenter)

        bl.addStretch()
        return body


    # ── 系统时间同步详情 ──
    def _build_timesync_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        info = QLabel(_("tools.timesync.hint"))
        info.setObjectName("HintText")
        info.setWordWrap(True)
        self._ts_hint = info          # 备 _retranslate 用
        bl.addWidget(info)

        self.ts_now = QLabel(
            tr("tools.timesync.current", now=self._now_text()))
        self.ts_now.setAlignment(Qt.AlignHCenter)
        theme.tone(self.ts_now, "muted", 13)
        bl.addWidget(self.ts_now)

        self.ts_last = QLabel(_("tools.timesync.last_none"))
        self.ts_last.setAlignment(Qt.AlignHCenter)
        self.ts_last.setWordWrap(True)
        theme.tone(self.ts_last, "muted", 13)
        bl.addWidget(self.ts_last)

        self._btn_ts_sync = btn = QPushButton(_("tools.timesync.sync"))
        btn.setObjectName("PrimaryButton")
        btn.setFixedSize(140, BTN_H)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self._on_ts_sync)
        bl.addWidget(btn, 0, Qt.AlignHCenter)

        self.ts_auto = QCheckBox(_("tools.timesync.auto"))
        self.ts_auto.setChecked(_ts_auto_enabled())
        self.ts_auto.toggled.connect(self._on_ts_auto_toggled)
        bl.addWidget(self.ts_auto, 0, Qt.AlignHCenter)

        # 当前时间每秒刷新一次；只在详情页可见时跑，避免无谓唤醒
        self._ts_timer = QTimer(self)
        self._ts_timer.setInterval(1000)
        self._ts_timer.timeout.connect(self._refresh_ts_now)
        self._ts_timer.start()

        bl.addStretch()
        self._refresh_ts_last()
        return body

    @staticmethod
    def _now_text():
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _refresh_ts_now(self):
        """只改文本，不查系统、不发网络请求。"""
        lbl = getattr(self, "ts_now", None)
        if lbl is not None and lbl.isVisible():
            lbl.setText(tr("tools.timesync.current", now=self._now_text()))

    def _refresh_ts_last(self):
        """按 Config 里的上次结果刷新状态行（打开卡片 / 同步完成后调）。

        ★ 结果文案由 status + method + offset 现场拼，不直接用 core 的
          message —— core 是中文数据，切英文界面时要能整句重翻。
        """
        lbl = getattr(self, "ts_last", None)
        if lbl is None:
            return
        try:
            from core import time_sync
            rec = time_sync.last_result()
        except Exception:                      # noqa: BLE001
            rec = None
        if not rec:
            lbl.setText(_("tools.timesync.last_none"))
            theme.tone(lbl, "muted", 13)
            return
        status = rec.get("status", "fail")
        off = rec.get("offset")
        offset_txt = "?" if off is None else f"{float(off):+.3f} 秒"
        if status == "ok":
            mkey = ("tools.timesync.method.w32tm"
                    if rec.get("method") == "w32tm"
                    else "tools.timesync.method.sntp")
            result = tr("tools.timesync.res_ok",
                        method=_(mkey), offset=offset_txt)
        elif status == "accurate":
            result = tr("tools.timesync.res_accurate", offset=offset_txt)
        elif status == "no_admin":
            result = tr("tools.timesync.res_no_admin_fmt", offset=offset_txt)
        elif status == "blocked":
            result = tr("tools.timesync.res_blocked_fmt", offset=offset_txt)
        elif status == "fail":
            result = tr("tools.timesync.res_fail_fmt",
                        reason=rec.get("message", "") or _("tools.timesync.res_fail"))
        else:
            result = tr("tools.timesync.res_fail_fmt",
                        reason=rec.get("message", "") or _("tools.timesync.res_fail"))
        lbl.setText(tr("tools.timesync.last", ts=rec.get("ts", ""),
                       result=result))
        color = {
            "ok": OK_COLOR,
            "accurate": OK_COLOR,
            "fail": FAIL_COLOR,
            "no_admin": WARN_COLOR,
            "blocked": WARN_COLOR,
        }.get(status, FAIL_COLOR)
        theme.tone(lbl, color, 13)

    def _on_ts_sync(self):
        """「立即同步」：后台线程跑，按钮立即置忙，主线程绝不做网络请求。"""
        if getattr(self, "_ts_busy", False):
            return
        self._ts_busy = True
        self._btn_ts_sync.setEnabled(False)
        self._btn_ts_sync.setText(_("tools.timesync.busy"))
        if getattr(self, "ts_last", None) is not None:
            self.ts_last.setText(_("tools.timesync.busy"))
            theme.tone(self.ts_last, "accent_text", 13)
        worker = _TimeSyncWorker()
        self._workers.append(worker)
        worker.done.connect(self._on_ts_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_ts_done(self, ok, status, msg):
        self._ts_busy = False
        self._btn_ts_sync.setEnabled(True)
        self._btn_ts_sync.setText(_("tools.timesync.sync"))
        self._refresh_ts_last()
        if not ok:
            Logger.warn(f"时间同步未完成（{status}）：{msg}")

    def _on_ts_auto_toggled(self, checked):
        """勾选「启动时自动同步」→ 写 Config。失败只记日志，不回弹复选框。"""
        try:
            Config.set("time_sync_auto", bool(checked))
            Config.save()
        except Exception as e:                 # noqa: BLE001
            Logger.warn(f"自动同步开关保存失败：{e}")

    # ── 数字振动详情 ──
    def _build_vibrance_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        rng = self._vib.scale_range if self._vib else (0, 100)
        self.vib_info = QLabel(
            tr("tools.vibrance.range") + f" {rng[0]}~{rng[1]}")
        self.vib_info.setObjectName("HintText")
        bl.addWidget(self.vib_info)

        self.vib_current = QLabel(_("tools.vibrance.current") + " —")
        self.vib_current.setAlignment(Qt.AlignHCenter)
        theme.tone(self.vib_current, "muted", 13)
        bl.addWidget(self.vib_current)

        row = QHBoxLayout()
        row.setSpacing(theme.GAP_S)
        self.vib_slider = QSlider(Qt.Horizontal)
        self.vib_slider.setRange(rng[0], rng[1])
        self.vib_slider.setSingleStep(1)
        self.vib_slider.setValue(50)
        self.vib_slider.valueChanged.connect(
            lambda v: self.vib_value.setText(str(v)))
        row.addWidget(self.vib_slider, 1)
        self.vib_value = QLabel("50")
        self.vib_value.setFixedWidth(38)
        self.vib_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.vib_value)
        bl.addLayout(row)

        btns = QHBoxLayout()
        btns.setSpacing(theme.GAP_S)
        self._btn_vib_apply = QPushButton(_("tools.vibrance.apply"))
        self._btn_vib_apply.setObjectName("PrimaryButton")
        self._btn_vib_apply.setFixedHeight(BTN_H)
        self._btn_vib_apply.setCursor(Qt.PointingHandCursor)
        self._btn_vib_apply.clicked.connect(self._on_vibrance_apply)
        btns.addWidget(self._btn_vib_apply)

        self._btn_vib_reset = QPushButton(_("tools.vibrance.reset"))
        self._btn_vib_reset.setObjectName("SecondaryButton")
        self._btn_vib_reset.setFixedHeight(BTN_H)
        self._btn_vib_reset.setCursor(Qt.PointingHandCursor)
        self._btn_vib_reset.clicked.connect(self._on_vibrance_reset)
        btns.addWidget(self._btn_vib_reset)
        btns.addStretch()
        bl.addLayout(btns)

        self.vib_note = QLabel("")
        self.vib_note.setObjectName("HintText")
        self.vib_note.setWordWrap(True)
        bl.addWidget(self.vib_note)

        # 只读降级：能读不能写时禁用交互并写明原因
        if self._vib is not None and not self._vib.write_supported:
            self.vib_slider.setEnabled(False)
            self._btn_vib_apply.setEnabled(False)
            self._btn_vib_reset.setEnabled(False)
            self.vib_note.setText(_("tools.vibrance.readonly"))

        bl.addStretch()
        return body

    def _refresh_vibrance(self):
        if not self._vib:
            return
        self._run_vibrance("get")

    def _on_vibrance_apply(self):
        self._run_vibrance("apply", self.vib_slider.value())

    def _on_vibrance_reset(self):
        self._run_vibrance("reset", 50)

    def _run_vibrance(self, action, level=0):
        if getattr(self, "_vib_busy", False):
            return
        self._vib_busy = True
        self._btn_vib_apply.setEnabled(False)
        worker = _VibranceWorker(action, level)
        self._workers.append(worker)
        worker.done.connect(self._on_vibrance_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_vibrance_done(self, ok, msg, level):
        self._vib_busy = False
        writable = self._vib is not None and self._vib.write_supported
        self._btn_vib_apply.setEnabled(writable)
        if level >= 0:
            self.vib_current.setText(
                f"{_('tools.vibrance.current')} {level}")
            if writable:
                self.vib_slider.setValue(level)
                self.vib_value.setText(str(level))
            theme.tone(self.vib_current, "muted", 13)
        if ok and level >= 0:
            Logger.info(f"数字振动：{level}")
        elif not ok:
            Logger.error(f"数字振动失败：{msg}")
            self.vib_current.setText(msg)
            theme.tone(self.vib_current, "danger", 13)
            try:
                from ui.notify import Toast
                Toast(_("tools.detail.vibrance"), msg, duration=2400, icon="!")
            except Exception:                  # noqa: BLE001
                pass

    def _refresh_memory(self):
        """读取当前内存占用并展示（只读，不修改任何设置）。"""
        try:
            state, detail, _extra = MemoryItem().scan()
        except Exception as e:  # noqa: BLE001
            self.memory_status.setText(tr("tools.memory.read_fail", e=e))
            theme.tone(self.memory_status, "danger", 13)
            return
        self.memory_status.setText(tr("tools.memory.current", detail=detail))
        theme.tone(self.memory_status, "muted", 13)

    def _on_memory_reclaim(self):
        if self._busy:
            return
        self._busy = True
        self.memory_status.setText(_("tools.memory.busy"))
        theme.tone(self.memory_status, "accent_text", 13)
        worker = _MemoryWorker()
        self._workers.append(worker)
        worker.finished.connect(self._on_memory_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_memory_done(self, ok, msg):
        (Logger.info if ok else Logger.error)(
            f"内存回收：{'成功' if ok else '失败'}——{msg}"
        )
        if ok:
            self.memory_status.setText(tr("tools.memory.done", msg=msg))
            theme.tone(self.memory_status, "ok", 13)
        else:
            self.memory_status.setText(tr("tools.memory.done", msg=msg))
            theme.tone(self.memory_status, "danger", 13)

    # ── 监视器开关 详情（一键全开 / 一键全关） ──
    def _build_monitor_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        info = QLabel(_("tools.monitor.info"))
        info.setObjectName("HintText")
        info.setWordWrap(True)
        bl.addWidget(info)

        # 一键全开 / 一键全关：两个按钮，后台线程执行，不卡界面
        self.btn_monitor_on = QPushButton(_("tools.monitor.all_on"))
        self.btn_monitor_on.setObjectName("PrimaryButton")
        self.btn_monitor_on.setFixedSize(160, BTN_H)
        self.btn_monitor_on.setCursor(Qt.PointingHandCursor)
        self.btn_monitor_on.clicked.connect(
            lambda _=False, e=True: self._on_monitor_toggle(e))

        self.btn_monitor_off = QPushButton(_("tools.monitor.all_off"))
        self.btn_monitor_off.setObjectName("PrimaryButton")
        self.btn_monitor_off.setFixedSize(160, BTN_H)
        self.btn_monitor_off.setCursor(Qt.PointingHandCursor)
        self.btn_monitor_off.clicked.connect(
            lambda _=False, e=False: self._on_monitor_toggle(e))

        bl.addLayout(centered_row(self.btn_monitor_on, self.btn_monitor_off))

        self.monitor_status = QLabel(_("tools.monitor.idle"))
        self.monitor_status.setAlignment(Qt.AlignHCenter)
        theme.tone(self.monitor_status, "muted", 13)
        bl.addWidget(self.monitor_status)

        bl.addStretch()
        return body

    def _on_monitor_toggle(self, enable):
        if self._busy:
            return
        self._busy = True
        self.btn_monitor_on.setEnabled(False)
        self.btn_monitor_off.setEnabled(False)
        label = _("tools.monitor.all_on") if enable else _("tools.monitor.all_off")
        self.monitor_status.setText(tr("tools.monitor.busy", action=label))
        theme.tone(self.monitor_status, "accent_text", 13)
        worker = _MonitorWorker(enable)
        self._workers.append(worker)
        worker.finished.connect(
            lambda ok, msg, e=enable: self._on_monitor_done(ok, msg, e))
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_monitor_done(self, ok, msg, enable):
        self._busy = False
        self.btn_monitor_on.setEnabled(True)
        self.btn_monitor_off.setEnabled(True)
        action = _("tools.monitor.all_on") if enable else _("tools.monitor.all_off")
        # 如实记录这次真实发生的用户操作（无论成功失败都记入日志）
        Logger.info(f"监视器开关：用户执行「{action}」——{msg}")
        self.monitor_status.setText(f"● {msg}")
        theme.tone(self.monitor_status, "ok" if ok else "danger", 13)
        self._show_result(
            action, msg,
            QMessageBox.Information if ok else QMessageBox.Warning,
        )

    # ── Windows 更新（停止 / 恢复） ──
    def _build_winupdate_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        info = QLabel(_("tools.winupdate.info"))
        info.setObjectName("HintText")
        info.setWordWrap(True)
        bl.addWidget(info)

        self.update_status = QLabel(_("tools.winupdate.state_on"))
        self.update_status.setAlignment(Qt.AlignHCenter)
        self.update_status.setWordWrap(True)
        theme.tone(self.update_status, "muted", 13)
        bl.addWidget(self.update_status)

        self.btn_upd_stop = QPushButton(_("tools.winupdate.stop"))
        self.btn_upd_stop.setObjectName("PrimaryButton")
        self.btn_upd_stop.setFixedSize(160, BTN_H)
        self.btn_upd_stop.setCursor(Qt.PointingHandCursor)
        self.btn_upd_stop.clicked.connect(
            lambda _=False: self._on_update_action("stop"))

        self.btn_upd_resume = QPushButton(_("tools.winupdate.resume"))
        self.btn_upd_resume.setObjectName("SecondaryButton")
        self.btn_upd_resume.setFixedSize(160, BTN_H)
        self.btn_upd_resume.setCursor(Qt.PointingHandCursor)
        self.btn_upd_resume.clicked.connect(
            lambda _=False: self._on_update_action("resume"))

        bl.addLayout(centered_row(self.btn_upd_stop, self.btn_upd_resume))
        bl.addStretch()
        return body

    def _refresh_update_status(self):
        """只读状态：注册表 + 服务启动类型，代价极小。"""
        try:
            from core import windows_update as wu
            state = wu.read_status()
        except Exception:                              # noqa: BLE001
            self.update_status.setText(_("tools.winupdate.state_on"))
            return
        key = {
            "stopped": "tools.winupdate.state_stopped",
            "partial": "tools.winupdate.state_partial",
            "on": "tools.winupdate.state_on",
        }.get(state["state"], "tools.winupdate.state_on")
        color = {"stopped": OK_COLOR, "partial": WARN_COLOR}.get(
            state["state"], IDLE_COLOR)
        self.update_status.setText(f"● {_(key)}")
        theme.tone(self.update_status, color, 13)

    def _on_update_action(self, action):
        if self._busy:
            return
        self._busy = True
        self.btn_upd_stop.setEnabled(False)
        self.btn_upd_resume.setEnabled(False)
        self._update_action = action
        label = _("tools.winupdate.stop" if action == "stop" else "tools.winupdate.resume")
        self.update_status.setText(tr("tools.winupdate.busy", action=label))
        theme.tone(self.update_status, "accent_text", 13)

        worker = _UpdateWorker(action)
        self._workers.append(worker)
        worker.finished.connect(self._on_update_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_update_done(self, ok, code, detail):
        self._busy = False
        self.btn_upd_stop.setEnabled(True)
        self.btn_upd_resume.setEnabled(True)
        self._refresh_update_status()

        stopped = getattr(self, "_update_action", "stop") == "stop"
        if code == "need_admin":
            notify_warn(_("tools.winupdate.stop"), _("tools.winupdate.need_admin"))
        elif code in ("ok", "already"):
            if code == "already":
                text = _("tools.winupdate.already")
            else:
                text = _("tools.winupdate.ok_stop" if stopped
                         else "tools.winupdate.ok_resume")
            notify_info(_("tools.card.winupdate"), text)
        elif code == "partial":
            notify_warn(_("tools.card.winupdate"),
                        tr("tools.winupdate.partial", items=detail))
        else:
            notify_error(_("tools.card.winupdate"), _("tools.winupdate.failed"))
        Logger.info(f"Windows 更新操作：{code} {detail}".strip())

    # ── 电源计划（T25 迁入：切换 / 恢复；T30 增补：锁定/自定义/预设） ──
    def _build_power_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(theme.GAP)

        info = QLabel(_("tools.power.info"))
        info.setObjectName("HintText")
        info.setWordWrap(True)
        info.setAlignment(Qt.AlignHCenter)
        bl.addWidget(info)

        self.power_current_label = QLabel(_("tools.power.current_checking"))
        theme.tone(self.power_current_label, "text", 13)
        self.power_current_label.setAlignment(Qt.AlignHCenter)
        bl.addWidget(self.power_current_label)

        self.power_combo = NoWheelComboBox()
        self.power_combo.setFixedWidth(320)
        self.power_combo.setCursor(Qt.PointingHandCursor)
        self.power_combo.currentIndexChanged.connect(self._on_power_choice_changed)
        bl.addWidget(self.power_combo, 0, Qt.AlignHCenter)

        self.btn_apply_power = QPushButton(_("tools.power.apply"))
        self.btn_apply_power.setObjectName("PrimaryButton")
        self.btn_apply_power.setFixedSize(130, BTN_H)
        self.btn_apply_power.setCursor(Qt.PointingHandCursor)
        self.btn_apply_power.clicked.connect(self._on_apply_power)

        self.btn_restore_power = QPushButton(_("tools.power.restore"))
        self.btn_restore_power.setFixedSize(120, BTN_H)
        self.btn_restore_power.setCursor(Qt.PointingHandCursor)
        self.btn_restore_power.clicked.connect(self._on_restore_power)

        bl.addLayout(centered_row(self.btn_apply_power, self.btn_restore_power))

        self.power_status_label = QLabel("")
        theme.tone(self.power_status_label, "muted", 12)
        self.power_status_label.setAlignment(Qt.AlignHCenter)
        bl.addWidget(self.power_status_label)

        # ── 锁定 / 解锁（T30：走 core.power_plan 锁定状态） ──
        lock_card = CardFrame()
        lock_card.setObjectName("Card")
        lock_layout = QVBoxLayout(lock_card)
        lock_layout.setContentsMargins(20, 16, 20, 16)
        lock_layout.setSpacing(10)

        lock_title = QLabel(_("tools.power.lock_card"))
        lock_title.setObjectName("CardTitle")
        lock_title.setAlignment(Qt.AlignHCenter)
        lock_layout.addWidget(lock_title)

        self.power_lock_label = QLabel(_("tools.power.lock_unknown"))
        self.power_lock_label.setAlignment(Qt.AlignHCenter)
        theme.tone(self.power_lock_label, "muted", 13)
        lock_layout.addWidget(self.power_lock_label)

        self.btn_lock_power = QPushButton(_("tools.power.lock"))
        self.btn_lock_power.setObjectName("PrimaryButton")
        self.btn_lock_power.setFixedSize(130, BTN_H)
        self.btn_lock_power.setCursor(Qt.PointingHandCursor)
        self.btn_lock_power.clicked.connect(self._on_lock_power)

        self.btn_unlock_power = QPushButton(_("tools.power.unlock"))
        self.btn_unlock_power.setObjectName("SecondaryButton")
        self.btn_unlock_power.setFixedSize(130, BTN_H)
        self.btn_unlock_power.setCursor(Qt.PointingHandCursor)
        self.btn_unlock_power.clicked.connect(self._on_unlock_power)

        lock_layout.addLayout(
            centered_row(self.btn_lock_power, self.btn_unlock_power)
        )

        self.power_lock_status = QLabel("")
        self.power_lock_status.setAlignment(Qt.AlignHCenter)
        theme.tone(self.power_lock_status, "muted", 12)
        lock_layout.addWidget(self.power_lock_status)

        self.power_lock_hint = QLabel(_("tools.power.lock_hint"))
        self.power_lock_hint.setObjectName("HintText")
        self.power_lock_hint.setWordWrap(True)
        self.power_lock_hint.setAlignment(Qt.AlignHCenter)
        lock_layout.addWidget(self.power_lock_hint)

        bl.addWidget(lock_card)

        # ── 常用预设（T30：5 项内置方案，副作用必须可见） ──
        preset_card = CardFrame()
        preset_card.setObjectName("Card")
        preset_layout = QVBoxLayout(preset_card)
        preset_layout.setContentsMargins(20, 16, 20, 16)
        preset_layout.setSpacing(10)

        preset_title = QLabel(_("tools.power.preset_card"))
        preset_title.setObjectName("CardTitle")
        preset_title.setAlignment(Qt.AlignHCenter)
        preset_layout.addWidget(preset_title)

        preset_hint = QLabel(_("tools.power.preset_hint"))
        preset_hint.setObjectName("HintText")
        preset_hint.setWordWrap(True)
        preset_hint.setAlignment(Qt.AlignHCenter)
        preset_layout.addWidget(preset_hint)

        self.power_preset_combo = NoWheelComboBox()
        self.power_preset_combo.setFixedWidth(360)
        self.power_preset_combo.setCursor(Qt.PointingHandCursor)
        self.power_preset_combo.currentIndexChanged.connect(
            self._on_preset_changed
        )
        self.power_preset_combo.blockSignals(True)
        self.power_preset_combo.clear()
        self.power_preset_combo.addItem(_("tools.power.preset_ph"), None)
        for preset in power_plan.list_presets():
            self.power_preset_combo.addItem(preset["name"], preset["key"])
        self.power_preset_combo.blockSignals(False)
        preset_layout.addWidget(self.power_preset_combo, 0, Qt.AlignHCenter)

        self.power_preset_desc = QLabel(_("tools.power.preset_desc_ph"))
        self.power_preset_desc.setObjectName("HintText")
        self.power_preset_desc.setWordWrap(True)
        self.power_preset_desc.setAlignment(Qt.AlignHCenter)
        preset_layout.addWidget(self.power_preset_desc)

        # 副作用用警示色单独一行，空文本时自动隐藏（AutoHideLabel）
        self.power_preset_side = AutoHideLabel("")
        self.power_preset_side.setWordWrap(True)
        self.power_preset_side.setAlignment(Qt.AlignHCenter)
        theme.tone(self.power_preset_side, "warn", 12)
        preset_layout.addWidget(self.power_preset_side)

        self.btn_apply_preset = QPushButton(_("tools.power.preset_apply"))
        self.btn_apply_preset.setObjectName("PrimaryButton")
        self.btn_apply_preset.setFixedSize(120, BTN_H)
        self.btn_apply_preset.setCursor(Qt.PointingHandCursor)
        self.btn_apply_preset.clicked.connect(self._on_apply_preset)
        preset_layout.addLayout(centered_row(self.btn_apply_preset))

        self.power_preset_status = QLabel("")
        self.power_preset_status.setAlignment(Qt.AlignHCenter)
        theme.tone(self.power_preset_status, "muted", 12)
        preset_layout.addWidget(self.power_preset_status)

        bl.addWidget(preset_card)

        # 构造期只放占位项，不读 powercfg（打开本卡时才 _refresh_power_plans）
        self.power_active_guid = ""
        self._power_schemes = []
        self._power_locked = False
        self.power_combo.blockSignals(True)
        self.power_combo.clear()
        self.power_combo.addItem(_("tools.power.combo_ph"), None)
        self.power_combo.blockSignals(False)
        self._update_power_buttons()

        bl.addStretch()
        return body

    def _on_power_choice_changed(self, _index):
        self._update_power_buttons()

    def _selected_power_guid(self):
        """当前下拉所选的目标计划 GUID；未明确选择时返回 None。"""
        data = self.power_combo.currentData()
        return data if data else None

    def _refresh_power_plans(self):
        """只读刷新：本机计划列表 + 当前活动计划（不修改任何设置）"""
        try:
            schemes = power_plan.list_power_schemes()
            active_guid, active_name = power_plan.get_active_power_scheme()
        except Exception:
            schemes = []
            active_guid, active_name = None, None

        self._power_schemes = list(schemes or [])
        self.power_active_guid = (active_guid or "").lower()
        self._power_active_loaded = True
        self._power_active_name = active_name or active_guid or ""
        self.power_current_label.setText(
            tr(
                "tools.power.current",
                name=self._power_active_name or _("tools.power.unreadable"),
            )
        )

        self.power_combo.blockSignals(True)
        self.power_combo.clear()
        # 占位项：不预设任何目标计划，用户必须明确选择
        self.power_combo.addItem(_("tools.power.combo_ph"), None)
        for guid, name in self._power_schemes:
            self.power_combo.addItem(f"{name or guid}  ({guid})", guid)
        self.power_combo.blockSignals(False)

        # 锁定状态只读本地 JSON（不走 powercfg，不修改任何设置）
        self._update_power_lock_ui()

    def _update_power_lock_ui(self):
        """按锁定状态刷新锁定行与相关按钮可用性（只读，不修改任何设置）。"""
        try:
            locked = bool(power_plan.is_power_plan_locked())
        except Exception:
            locked = False
        self._power_locked = locked
        if locked:
            self.power_lock_label.setText(_("tools.power.lock_on"))
            theme.tone(self.power_lock_label, "warn", 13)
            self.power_lock_hint.setText(_("tools.power.lock_hint_on"))
        else:
            self.power_lock_label.setText(_("tools.power.lock_off"))
            theme.tone(self.power_lock_label, "muted", 13)
            self.power_lock_hint.setText(_("tools.power.lock_hint"))
        self.btn_lock_power.setEnabled(not locked)
        self.btn_unlock_power.setEnabled(locked)
        self._update_power_buttons()

    def _update_power_buttons(self):
        selected = self._selected_power_guid()
        locked = bool(getattr(self, "_power_locked", False))
        can_apply = (
            bool(selected) and selected != self.power_active_guid
            and not self._busy and not locked
        )
        # 可恢复：有待恢复快照（档案动作留下的），或本页手动切换记下的
        # power_last.json —— 后者是第 76 轮起手动切换的唯一来源
        can_restore = (
            not self._busy and not locked
            and (SnapshotStore.profile_has_pending(power_plan.POWER_PROFILE_ID)
                 or power_plan.load_last() is not None)
        )
        self.btn_apply_power.setEnabled(can_apply)
        self.btn_restore_power.setEnabled(can_restore)
        # 锁定时预设相关入口一并禁用（构造期这些按钮可能还没建，
        # 用 getattr 兜底，避免 _build_power_body 中途调用时报属性错误）
        for btn_name in ("btn_apply_preset",):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(not locked)

    def _on_apply_power(self):
        if self._busy:
            return
        if self._power_locked:
            self.power_status_label.setText(_("tools.power.locked_dot"))
            theme.tone(self.power_status_label, "warn", 12)
            return
        guid = self._selected_power_guid()
        if not guid:
            self.power_status_label.setText(_("tools.power.no_target"))
            theme.tone(self.power_status_label, "warn", 12)
            return
        name = next(
            (n for g, n in self._power_schemes if g == guid), guid
        )
        if not self._confirm(
            _("tools.power.confirm_switch_title"),
            tr("tools.power.confirm_switch_body", name=name),
            _("tools.power.confirm_switch_ok"),
        ):
            self.power_status_label.setText(_("tools.power.cancel_switch"))
            theme.tone(self.power_status_label, "muted", 12)
            return
        # ★ 用户手动选择 = 长期设置，不是「临时改动」：record=False 不写
        #   待恢复快照，否则下次启动弹「恢复上次设置」一确认就把刚选的计划退回去，
        #   用户看到的现象就是「重启后电源计划失效」。原值只记 power_last.json，
        #   供本页「恢复」按钮使用。
        ok, msg = power_plan.apply_power_plan(guid, record=False)
        self._show_power_result(_("tools.power.result_switch"), ok, msg)
        self._refresh_power_plans()

    def _on_restore_power(self):
        if self._busy:
            return
        if self._power_locked:
            self.power_status_label.setText(_("tools.power.locked_dot"))
            theme.tone(self.power_status_label, "warn", 12)
            return
        if not self._confirm(
            _("tools.power.confirm_restore_title"),
            _("tools.power.confirm_restore_body"),
            _("tools.power.confirm_restore_ok"),
        ):
            self.power_status_label.setText(_("tools.power.cancel_restore"))
            theme.tone(self.power_status_label, "muted", 12)
            return
        ok, msg = power_plan.restore_power_plan()
        self._show_power_result(_("tools.power.result_restore"), ok, msg)
        self._refresh_power_plans()

    def _show_power_result(self, title, ok, msg):
        # 电源计划所有真实操作（切换/恢复/锁定/解锁/克隆/预设）的唯一出口
        (Logger.info if ok else Logger.error)(f"{title}：{'成功' if ok else '失败'}——{msg}")
        if ok:
            self.power_status_label.setText(f"● {msg}")
            theme.tone(self.power_status_label, "ok", 12)
        else:
            self.power_status_label.setText(f"● {msg}")
            theme.tone(self.power_status_label, "danger", 12)
        # ★ 结果反馈统一用 toast 渐隐（非危险操作，无需点确定）
        if ok:
            notify_info(title, msg)
        else:
            notify_warn(title, msg)

    def _confirm(self, title, text, ok_text, informative=None):
        """统一确认框（自绘深色外壳）。返回 True = 用户点了确认。"""
        return ConfirmDialog.ask(
            self, title, text,
            ok_text=ok_text,
            cancel_text=_("tools.common.cancel"),
            informative=(
                informative if informative is not None
                else _("tools.common.confirm_info")
            ),
            kind=ConfirmGlyph.KIND_WARNING,
        )

    # ══════ 电源计划：锁定 / 解锁（T30） ══════
    def _on_lock_power(self):
        if self._busy:
            return
        if not self._confirm(
            _("tools.power.confirm_lock_title"),
            _("tools.power.confirm_lock_body"),
            _("tools.power.confirm_lock_ok"),
            informative=_("tools.power.confirm_lock_info"),
        ):
            self.power_lock_status.setText(_("tools.power.cancel_lock"))
            theme.tone(self.power_lock_status, "muted", 12)
            return
        ok, msg = power_plan.lock_power_plan()
        self.power_lock_status.setText(f"● {msg}")
        theme.tone(self.power_lock_status, "ok" if ok else "danger", 12)
        self._show_power_result(_("tools.power.lock"), ok, msg)
        self._refresh_power_plans()

    def _on_unlock_power(self):
        if self._busy:
            return
        ok, msg = power_plan.unlock_power_plan()
        self.power_lock_status.setText(f"● {msg}")
        theme.tone(self.power_lock_status, "ok" if ok else "danger", 12)
        self._show_power_result(_("tools.power.unlock"), ok, msg)
        self._refresh_power_plans()

    # ══════ 电源计划：常用预设（T30） ══════
    def _on_preset_changed(self, _index):
        key = self.power_preset_combo.currentData()
        preset = power_plan.get_preset(key) if key else None
        if not preset:
            self.power_preset_desc.setText(_("tools.power.preset_desc_ph"))
            self.power_preset_side.setText("")
            return
        self.power_preset_desc.setText(preset["description"])
        self.power_preset_side.setText(
            tr("tools.power.side_effects", text=preset["side_effects"])
        )

    def _set_power_preset_status(self, text, ok=None):
        color = "muted" if ok is None else (OK_COLOR if ok else FAIL_COLOR)
        self.power_preset_status.setText(f"● {text}")
        theme.tone(self.power_preset_status, color, 12)

    def _on_apply_preset(self):
        if self._busy:
            return
        if self._power_locked:
            self._set_power_preset_status("电源计划已锁定，解锁后可修改")
            theme.tone(self.power_preset_status, "warn", 12)
            return
        key = self.power_preset_combo.currentData()
        if not key:
            self._set_power_preset_status(_("tools.power.pick_preset"))
            theme.tone(self.power_preset_status, "warn", 12)
            return
        preset = power_plan.get_preset(key) or {}
        extra = ""
        if preset.get("base_guid"):
            extra = _("tools.power.preset_extra")
        if not self._confirm(
            tr("tools.power.confirm_preset_title", name=preset.get("name", key)),
            tr(
                "tools.power.confirm_preset_body",
                desc=preset.get("description", ""),
                side=preset.get("side_effects", ""),
                extra=extra,
            ),
            _("tools.power.preset_apply"),
            informative=_("tools.power.confirm_preset_info"),
        ):
            self._set_power_preset_status(_("tools.power.cancel_preset"))
            return
        ok, msg = power_plan.apply_preset(key)
        self._set_power_preset_status(msg, ok=ok)
        self._show_power_result(_("tools.power.preset_apply"), ok, msg)
        self._refresh_power_plans()

    @staticmethod
    def _preset_text(minutes):
        if minutes % 60 == 0 and minutes >= 60:
            return tr("tools.duration_hours", n=minutes // 60)
        return tr("tools.duration_minutes", n=minutes)

    # ══════ 时间选择 ══════
    def _on_preset(self, minutes):
        self._selected_minutes = minutes
        # 按钮可能由代码选中（测试/程序化调用），显式同步勾选状态
        btn = self.preset_buttons.get(minutes)
        if btn is not None:
            btn.setChecked(True)
        # 选了预设就清掉自定义输入，避免两个来源同时有效
        if self.custom_input.text():
            self.custom_input.clear()
        self._set_status(
            tr("tools.status.selected", text=self._preset_text(minutes)),
            BUSY_COLOR,
        )

    def _on_custom_edited(self, text):
        """用户真的在输入框里打字：改为使用自定义时间"""
        if not text:
            return
        self._selected_minutes = None
        self._clear_preset_checks()
        self._set_status(_("tools.status.custom"), BUSY_COLOR)

    def _clear_preset_checks(self):
        """取消所有预设按钮的勾选。

        独占的 QButtonGroup 不允许把「当前已选中」的按钮 setChecked(False)，
        必须临时关掉独占再取消，否则上一个预设会一直显示为选中。
        """
        self._preset_group.setExclusive(False)
        for btn in self._preset_group.buttons():
            btn.setChecked(False)
        self._preset_group.setExclusive(True)

    def _chosen_minutes(self):
        """返回 (ok, 分钟数或错误提示)"""
        text = self.custom_input.text().strip()
        if text:
            return validate_minutes(text)
        if self._selected_minutes:
            return True, self._selected_minutes
        return False, _("tools.err.pick_time")

    # ══════ 安排关机 ══════
    def _on_schedule(self):
        if self._busy:
            return

        ok, value = self._chosen_minutes()
        if not ok:
            notify_warn(_("tools.err.bad_time_title"), value)
            return
        minutes = value

        if self._plan is not None:
            if self._plan.get("state") in (STATE_EXPIRED, STATE_INVALID):
                notify_info(
                    _("tools.err.need_clear_title"),
                    _("tools.err.need_clear_body"),
                )
                return
            notify_info(
                _("tools.err.pending_title"),
                _("tools.err.pending_body"),
            )
            return

        deadline = datetime.now() + timedelta(minutes=minutes)
        if not self._confirm_schedule(minutes, deadline):
            self._set_status(_("tools.status.cancelled_schedule"), IDLE_COLOR)
            return

        self._start_worker(ToolsWorker.MODE_SCHEDULE, minutes)

    def _confirm_schedule(self, minutes, deadline):
        return ConfirmDialog.ask(
            self,
            _("tools.confirm.schedule_title"),
            tr(
                "tools.confirm.schedule_body",
                text=self._preset_text(minutes),
                time=deadline.strftime("%Y-%m-%d %H:%M:%S"),
            ),
            ok_text=_("tools.confirm.schedule_ok"),
            cancel_text=_("tools.common.cancel"),
            informative=_("tools.confirm.schedule_info"),
            kind=ConfirmGlyph.KIND_WARNING,
        )
    # ══════ 取消关机 ══════
    def _on_cancel(self):
        if self._busy:
            return
        if not self._confirm_cancel():
            self._set_status(_("tools.status.cancelled_op"), IDLE_COLOR)
            return
        self._start_worker(ToolsWorker.MODE_CANCEL)

    def _confirm_cancel(self):
        plan = self._plan

        if plan is not None:
            text = tr("tools.confirm.cancel_body_plan", time=plan["deadline_text"])
        else:
            text = _("tools.confirm.cancel_body_none")
        detail = ABORT_WARNING

        return ConfirmDialog.ask(
            self,
            _("tools.confirm.cancel_title"),
            text,
            ok_text=_("tools.confirm.cancel_ok"),
            cancel_text=_("tools.confirm.cancel_back"),
            # ABORT_WARNING 里用 ** 标重点，QLabel 不解析 Markdown，去掉标记
            informative=detail.replace("**", "") + _("tools.confirm.cancel_info_tail"),
            kind=ConfirmGlyph.KIND_WARNING,
        )

    # ══════ 后台任务 ══════
    def _start_worker(self, mode, minutes=None):
        if self._busy:
            return
        self._busy = True
        self._set_busy(True)
        self._set_status(_("tools.status.running"), BUSY_COLOR)

        worker = ToolsWorker(mode, minutes)
        self._workers.append(worker)
        worker.finished_ok.connect(self._on_worker_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _release_worker(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)
        if worker not in self._done_workers:
            self._done_workers.append(worker)
        self._busy = False
        self._set_busy(False)

    def _on_worker_done(self, mode, result):
        if mode == ToolsWorker.MODE_SCHEDULE:
            self._on_schedule_done(result)
        else:
            self._on_cancel_done(result)

    def _on_schedule_done(self, res):
        if res.ok:
            Logger.info(f"定时关机：安排成功——{res.message}")
            self._set_status(_("tools.status.scheduled"), OK_COLOR)
            self._show_result(
                _("tools.result.scheduled"), res.message, QMessageBox.Information
            )
        else:
            Logger.error(f"定时关机：安排失败——{res.message}")
            self._set_status(_("tools.status.schedule_fail"), FAIL_COLOR)
            self._show_result(
                _("tools.result.schedule_fail"),
                res.message + _("tools.result.schedule_fail_extra"),
                QMessageBox.Critical,
            )
        self._refresh_plan()

    def _on_cancel_done(self, res):
        if res.ok:
            Logger.info(f"定时关机：取消成功——{res.message}")
            self._set_status(_("tools.status.cancelled"), OK_COLOR)
            self._show_result(
                _("tools.result.cancelled"), res.message, QMessageBox.Information
            )
        else:
            Logger.error(f"定时关机：取消失败——{res.message}")
            self._set_status(_("tools.status.cancel_fail"), FAIL_COLOR)
            self._show_result(
                _("tools.result.cancel_fail"),
                res.message + _("tools.result.cancel_fail_extra"),
                QMessageBox.Critical,
            )
        self._refresh_plan()

    def _show_result(self, title, text, icon):
        # ★ 结果反馈统一用 toast 渐隐（非危险操作，无需点确定）
        if icon == QMessageBox.Critical:
            notify_error(title, text)
        elif icon == QMessageBox.Warning:
            notify_warn(title, text)
        else:
            notify_info(title, text)

    # ══════ 状态刷新 ══════
    def _refresh_plan(self, initial=False):
        """只读本软件记录的待执行计划（不查询系统，不修改任何东西）"""
        self._plan = pending_shutdown()
        state = self._plan["state"] if self._plan is not None else STATE_NONE

        if state == STATE_FUTURE:
            self._tick()
            if not self._timer.isActive():
                self._timer.start()
        elif state == STATE_EXPIRED:
            self._timer.stop()
            self._show_expired()
        elif state == STATE_INVALID:
            self._timer.stop()
            self._show_invalid()
        else:
            self._timer.stop()
            self._show_none()

        self._update_buttons()
        if initial:
            Logger.info("实用工具页已就绪（未安排、未取消任何关机计划）")

    def _show_none(self):
        self.countdown_label.setText(_("tools.shutdown.status_none"))
        theme.tone(self.countdown_label, "muted", 20, bold=True)
        self.status_detail.setText(_("tools.show.none_detail"))

    def _show_expired(self):
        plan = self._plan
        self.countdown_label.setText(_("tools.show.expired_title"))
        theme.tone(self.countdown_label, "warn", 20, bold=True)
        self.status_detail.setText(
            tr("tools.show.expired_detail", time=plan["deadline_text"])
        )

    def _show_invalid(self):
        self.countdown_label.setText(_("tools.show.invalid_title"))
        theme.tone(self.countdown_label, "warn", 20, bold=True)
        self.status_detail.setText(_("tools.show.invalid_detail"))

    def _tick(self):
        """每秒刷新未来计划的倒计时；走到过期就切到过期显示"""
        plan = self._plan
        if plan is None:
            self._timer.stop()
            return

        remaining = plan["deadline"] - _time.time()
        if remaining <= 0:
            self._timer.stop()
            self._refresh_plan()
            return

        self.countdown_label.setText(
            tr("tools.tick.countdown", duration=format_duration(remaining))
        )
        theme.tone(self.countdown_label, "warn", 20, bold=True)
        self.status_detail.setText(
            tr("tools.tick.detail", time=plan["deadline_text"])
            + (
                tr("tools.tick.detail_suffix", text=self._preset_text(plan["minutes"]))
                if plan["minutes"]
                else ""
            )
            + _("tools.tick.detail_tail")
        )

    def _set_status(self, text, color):
        self.status_label.setText(text)
        theme.tone(self.status_label, color, 13)

    def _update_buttons(self):
        state = self._plan["state"] if self._plan is not None else STATE_NONE
        self.btn_schedule.setEnabled(not self._busy)
        self.btn_cancel.setEnabled(not self._busy)
        show_clear = state in (STATE_EXPIRED, STATE_INVALID)
        self.btn_clear.setEnabled(not self._busy and show_clear)
        self.btn_clear.setVisible(show_clear)

    def _set_busy(self, busy):
        self.custom_input.setEnabled(not busy)
        for btn in self._preset_group.buttons():
            btn.setEnabled(not busy)
        self._update_buttons()

    # ══════ 清除本地记录 ══════
    def _on_clear_record(self):
        if self._busy:
            return
        ok, msg = clear_expired_record()
        if ok:
            Logger.info(f"定时关机：本地记录已清除——{msg}")
            self._set_status(_("tools.status.record_cleared"), OK_COLOR)
            self._show_result(
                _("tools.result.record_cleared"), msg, QMessageBox.Information
            )
        else:
            Logger.warn(f"定时关机：清除本地记录失败——{msg}")
            self._set_status(_("tools.status.record_clear_fail"), FAIL_COLOR)
            self._show_result(
                _("tools.result.record_clear_fail"), msg, QMessageBox.Warning
            )
        self._refresh_plan()

    # ══════ 退出收尾 ══════
    def shutdown(self):
        """退出前等待后台命令结束。

        这里**不会**取消或安排任何关机计划：已交给 Windows 执行的计划保持有效。
        """
        self._timer.stop()
        for worker in list(self._workers):
            if not worker.wait(5000):
                Logger.warn("实用工具后台任务未在 5 秒内结束")
