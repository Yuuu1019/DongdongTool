"""
选择程序对话框：一个列表同时给出「正在运行」和「已安装」两类目标。

面向电脑小白的设计：
- 用户不用知道 exe 叫什么。正在运行的程序带**窗口标题**，已安装的程序用
  **快捷方式名 / 注册表显示名**（中文名），认得出就能选。
- 每行带真实图标（系统 shell 图标），扫一眼就能对上。
- 正在运行的排在前面；同一个程序只出现一次，不会重复。
- 顶部搜索框即时过滤，程序名 / 中文名 / 窗口标题 / 所在文件夹都能搜。
- 选中后点「选这个」把 (进程名, 路径) 交给上层；路径缺失时提示改用「浏览」。

只读：绝不启动、结束或终止任何进程。
"""

import os
import time
import weakref

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QFrame, QFileIconProvider,
    QSizePolicy, QWidget,
)
from ui import theme
from PySide6.QtCore import (
    Qt, QSize, QTimer, QFileInfo, QEvent, QObject, Signal, QRunnable, QThread,
    QThreadPool,
)
from PySide6.QtGui import QIcon

from core.proc_query import scan_running_processes
from core.program_library import scan_installed_programs, is_system_program
from core.i18n import _, tr, register_listener
from ui.dialog_frame import FramelessDialog
from ui.spinner import BusyOverlay


# ── 第 202 轮：后台扫描（不卡 UI 线程） ──
#: 测试/特殊场景可置 True 强制走后台线程（即使主线程没有事件循环）
_FORCE_ASYNC = False
#: 在飞的任务中转站：保持引用到回调完成为止，防止被 GC 提前回收
_ACTIVE_RELAYS = set()


class _ScanRelay(QObject):
    """后台线程 → UI 线程的结果转发（跨线程信号自动排队）。"""
    finished = Signal(object, object)


def _submit_scan(fn, on_done):
    """在后台线程执行 fn()，完成后在 UI 线程回调 on_done(result, error)。

    主线程没有事件循环（单元测试 / 同步调用）时直接同步执行并回调，保持既有
    「调完即得结果」的语义；应用运行时（事件循环在跑）一律走 QThreadPool。
    """
    if not _FORCE_ASYNC and QThread.currentThread().loopLevel() == 0:
        try:
            result = fn()
        except Exception as exc:                       # noqa: BLE001
            on_done(None, exc)
        else:
            on_done(result, None)
        return

    relay = _ScanRelay()
    _ACTIVE_RELAYS.add(relay)

    def _finish(result, error):
        try:
            on_done(result, error)
        finally:
            _ACTIVE_RELAYS.discard(relay)

    relay.finished.connect(_finish, Qt.QueuedConnection)

    class _Task(QRunnable):
        def run(self):
            try:
                res = fn()
            except Exception as exc:                   # noqa: BLE001
                relay.finished.emit(None, exc)
            else:
                relay.finished.emit(res, None)

    QThreadPool.globalInstance().start(_Task())


def _alive_cb(owner, fn):
    """把回调绑到控件生命周期：控件已被销毁就静默丢弃结果。"""
    ref = weakref.ref(owner)

    def _cb(result, error):
        obj = ref()
        if obj is None:
            return
        try:
            fn(obj, result, error)
        except RuntimeError:
            pass
    return _cb


def _badge_css(color):
    """状态徽标内联样式：文字色 + 同色系半透明细描边（随主题令牌走）。"""
    return "color: %s; border: 1px solid %s;" % (color, theme.rgba(color, 140))


# 图标缓存：同一条路径只让 shell 解一次图标
_ICON_SIZE = 32


class ElideLabel(QLabel):
    """按可用宽度省略的标签。

    QLabel 默认的 minimumSizeHint 就是整段文字宽度，长路径会把整行撑得比
    列表还宽 —— 结果是右侧的窗口标题被挤出可视区，用户以为没显示。
    这里把 sizeHint 放开（Ignored），自己按实际宽度截断加省略号，
    完整内容放进 tooltip。
    """

    def __init__(self, text="", mode=Qt.ElideRight, parent=None):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.set_full_text(text)

    def set_full_text(self, text):
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def full_text(self):
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply()

    def _apply(self):
        width = max(0, self.width() - 2)
        if width <= 0:
            QLabel.setText(self, "")
            return
        QLabel.setText(self, self.fontMetrics().elidedText(self._full, self._mode, width))


class ProcessScanDialog(FramelessDialog):
    def __init__(self, parent=None):
        super().__init__(parent, _("scan.title"))
        self._running = []          # 正在运行（每秒刷新）
        self._installed = None      # 已安装（读一次后缓存；None = 还没读）
        self._candidates = []       # 合并后的展示列表，运行中在前
        self._selected = None
        self._scan_failed = False
        self._installed_error = ""
        self._sig = ()
        self._icon_provider = QFileIconProvider()
        self._icon_cache = {}
        self._placeholder = None
        self._icon_gen = 0
        self._rows = []
        self._item_to_cand = {}
        self._pending_since = None      # 有变动但还没重排的起始时间
        self._list_pressed = False      # 用户正按着列表（拖动/滚动）
        self._loading = 0               # 在飞扫描计数：>0 时显示加载提示
        self._live_inflight = False     # 每秒刷新：上一次还没回来就跳过本轮
        self._refresh_inflight = False  # 手动刷新：防连点
        self._installed_inflight = False
        self._scan_gen = 0              # 刷新代次：过期结果直接丢
        self._closing = False

        # 标题栏挂应用名，内容区大标题才是「选择要监控的程序」
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(600, 460)
        self.fit_to_screen(660, 760)

        self._build_ui()
        # 第 202 轮：构造阶段不再同步扫描 —— 立即弹框，运行中/已安装列表走后台，
        # 列表区先显示 spinner + 「正在扫描程序列表…」，结果回来再填。
        self._load()

        # 已安装列表推迟到窗口起来之后再读：打开对话框不能卡在遍历开始菜单上。
        QTimer.singleShot(0, self._ensure_installed)

        # ★ 对话框开着时每秒复查运行中的程序：刚启动的游戏能立刻出现在列表里。
        #   列表内容没变就不重建（避免每秒刷新导致的闪烁和选中丢失）。
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh_live)
        self._timer.start()

        # 搜索防抖：200 条记录逐键重建会卡，等用户停手再筛
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._update_visibility)

        # 订阅语言切换：全局设置改语言后本对话框立即重翻
        register_listener(self._on_language_changed)

    # ────────────────────────── UI ──────────────────────────
    def _build_ui(self):
        layout = self.content_layout

        self.set_heading(_("scan.title"), _("scan.subtitle"))
        # 老的属性名被测试与重翻引用，保持不换
        self._title_label = self.head_title
        self._sub_label = self.head_subtitle

        self.search = QLineEdit()
        self.search.setPlaceholderText(_("scan.search_ph"))
        self.search.textChanged.connect(self._on_search_changed)
        layout.addWidget(self.search)

        self.list = QListWidget()
        self.list.setObjectName("ScanList")
        self.list.setMinimumHeight(240)
        # 行内文字自己省略，绝不让内容把列表撑出横向滚动条
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.installEventFilter(self)
        self.list.itemSelectionChanged.connect(self._on_selection_changed)
        self.list.itemDoubleClicked.connect(self._on_accept)
        layout.addWidget(self.list, 1)

        self.detail = QLabel("")
        self.detail.setObjectName("AdviceText")
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)

        # 刷新回执：显示两秒就自己消失，不占位置也不打断用户
        self.refresh_hint = QLabel("")
        self.refresh_hint.setObjectName("AdviceText")
        self.refresh_hint.setVisible(False)
        layout.addWidget(self.refresh_hint)

        # ── 底部按钮（固定在滚动区外） ──
        self.btn_refresh = QPushButton(_("scan.refresh"))
        self.btn_refresh.setObjectName("DialogAction")
        self.btn_refresh.setToolTip(_("scan.refresh_tip"))
        self.btn_refresh.clicked.connect(self.refresh_now)
        self.footer_layout.addWidget(self.btn_refresh)

        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("scan.cancel"))
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(_("scan.use_this"))
        self.btn_ok.setObjectName("PrimaryButton")
        self.btn_ok.setMinimumWidth(90)
        self.btn_ok.setDefault(True)
        self.btn_ok.setEnabled(False)
        self.btn_ok.clicked.connect(self._on_accept)
        self.footer_layout.addWidget(self.btn_ok)

    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(_("scan.title"))
        self.title_bar.set_title(_("app.title"))
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("scan.title"))
        if getattr(self, "_sub_label", None) is not None:
            self._sub_label.setText(_("scan.subtitle"))
        self.search.setPlaceholderText(_("scan.search_ph"))
        if getattr(self, "btn_cancel", None) is not None:
            self.btn_cancel.setText(_("scan.cancel"))
        if getattr(self, "btn_refresh", None) is not None:
            self.btn_refresh.setText(_("scan.refresh"))
            self.btn_refresh.setToolTip(_("scan.refresh_tip"))
        self.btn_ok.setText(_("scan.use_this"))
        self._apply_filter()

    # ────────────────────────── 数据 ──────────────────────────
    @staticmethod
    def _key_of(cand):
        exe = (cand.get("exe") or "").lower()
        return exe or ("name:" + (cand.get("name") or "").lower())

    def _merge(self):
        """运行中 + 已安装 合并去重；运行中的排前面，标题/路径取并集。

        顺序：运行中的保持扫描器给的顺序（按进程名），已安装的按显示名排在后面。
        不把运行中的重排，否则每次刷新列表都会跳。
        """
        by_key = {}
        name_index = {}
        for c in self._installed or []:
            item = dict(c)
            item["running"] = False
            item.setdefault("display", item.get("name", ""))
            by_key[self._key_of(item)] = item
            name_index.setdefault((item.get("name") or "").lower(), self._key_of(item))

        ordered = []
        for c in self._running:
            # 系统进程（System32 / SysWOW64…）且没有窗口标题的，一律不显示：
            # 它们对用户毫无意义，只会把要选的游戏挤到几十行以外。
            if not c.get("title") and is_system_program(c.get("exe", "")):
                continue
            key = self._key_of(c)
            if not c.get("exe"):
                # 读不到路径的运行中进程，按进程名去重，避免和已安装项重复出现
                key = name_index.get((c.get("name") or "").lower(), key)
            installed = by_key.pop(key, None)
            item = installed or dict(c)
            item["running"] = True
            item["title"] = c.get("title") or item.get("title", "")
            item["accessible"] = bool(c.get("accessible"))
            item["z"] = c.get("z", 9999)
            item["foreground"] = bool(c.get("foreground"))
            item["recent"] = c.get("recent", 999)
            item["minimized"] = bool(c.get("minimized"))
            if c.get("exe"):
                item["exe"] = c["exe"]
            if not item.get("display"):
                item["display"] = c.get("name", "")
            # ★ 没有「已安装」的中文显示名时，用窗口标题当主名字：
            #   用户认的是「永劫无间」，不是 NarakaBladepoint.exe。
            #   这就是任务管理器「应用」栏的做法。已安装项保留自己的名字更稳
            #   （窗口标题常带「- 第 3 章」这类后缀）。
            if installed is None:
                item["display"] = c.get("title") or c.get("name", "")
            ordered.append(item)

        # 任务管理器式排序：有窗口的「应用」排最前，按 Z 序（最前台的在最上），
        # 然后是没有窗口的后台进程，最后是装了但没运行的。
        def _rank(c):
            # 三档：有窗口的 > 最小化的 > 纯后台。窗口档里先看前台，
            # 再看「最近用过」，最后按层序。
            if c.get("title") and not c.get("minimized"):
                return (0, 0 if c.get("foreground") else 1,
                        c.get("recent", 999), c.get("z", 9999))
            if c.get("title"):
                return (1, 0, c.get("recent", 999), c.get("z", 9999))
            return (2, 0, c.get("recent", 999), c.get("z", 9999))

        ordered.sort(key=_rank)

        # 兜底：真正的前台窗口可能是我们自己的对话框，也可能属于一个读不到
        # 进程信息的窗口。这时把层序最靠前的那个可见窗口标成「前台」，
        # 保证列表里始终有一条能解释「为什么它排第一」。
        if ordered and not any(c.get("foreground") for c in ordered):
            for c in ordered:
                if c.get("title"):
                    c["foreground"] = True
                    break

        rest = sorted(by_key.values(),
                      key=lambda c: (c.get("display") or c.get("name") or "").lower())
        return ordered + rest

    @staticmethod
    def _sig_of(cands):
        return sorted((c.get("name", ""), c.get("exe", ""), bool(c.get("running")))
                      for c in cands)

    # ── 第 202 轮：加载提示 ──
    def _push_loading(self):
        """后台扫描在飞：显示列表区加载遮罩 + 刷新按钮禁用（防连点）。"""
        ov = getattr(self, "_loading_overlay", None)
        if ov is None:
            ov = BusyOverlay(self.list, _("scan.loading"))
            self._loading_overlay = ov
        self._loading += 1
        ov.setText(_("scan.loading"))
        ov._fit()
        ov.start()
        if getattr(self, "btn_refresh", None) is not None:
            self.btn_refresh.setEnabled(False)

    def _pop_loading(self):
        if self._loading > 0:
            self._loading -= 1
        if self._loading > 0:
            return
        ov = getattr(self, "_loading_overlay", None)
        if ov is not None:
            ov.stop()
        if getattr(self, "btn_refresh", None) is not None:
            self.btn_refresh.setEnabled(True)

    def _finish_scan(self, kind, gen, result, error, pushed=True):
        """后台结果回到 UI 线程后落地（已关闭 / 已过期就丢弃）。"""
        if kind == "live":
            self._live_inflight = False
        if kind == "refresh":
            self._refresh_inflight = False
        if kind == "installed":
            self._installed_inflight = False
        if self._closing:
            if pushed:
                self._pop_loading()
            return
        if kind in ("load", "refresh") and gen != self._scan_gen:
            if pushed:
                self._pop_loading()
            return
        try:
            if kind == "load":
                if error is not None:
                    self._running = []
                    self._scan_failed = True
                    self.detail.setText(tr("scan.scan_failed", e=error))
                else:
                    self._running = result
                    self._scan_failed = False
                self._candidates = self._merge()
                self._sig = self._sig_of(self._candidates)
                self._apply_filter()
            elif kind == "refresh":
                if error is not None:
                    self._running = []
                    self._scan_failed = True
                    self.detail.setText(tr("scan.scan_failed", e=error))
                else:
                    self._running = result
                    self._scan_failed = False
                pending_inst = getattr(self, "_pending_installed", None)
                if pending_inst is not None:
                    self._installed = pending_inst
                    self._installed_error = ""
                self._pending_installed = None
                self._candidates = self._merge()
                self._sig = self._sig_of(self._candidates)
                self._apply_filter(keep=self._pending_keep)
                self._pending_keep = None
                import datetime
                self.refresh_hint.setText(
                    tr("scan.refreshed",
                       time=datetime.datetime.now().strftime("%H:%M:%S")))
                self.refresh_hint.setVisible(True)
                QTimer.singleShot(2000, lambda: self.refresh_hint.setVisible(False))
            elif kind == "installed":
                if error is not None:
                    self._installed = []
                    self._installed_error = str(error)
                else:
                    self._installed = result
                    self._installed_error = ""
                if self._installed is not None:
                    self._candidates = self._merge()
                    self._sig = self._sig_of(self._candidates)
                    self._apply_filter(keep=self._selected_sig())
            elif kind == "live":
                if error is None:
                    self._apply_live(result)
            elif kind == "pending":
                if error is None:
                    self._apply_pending_result(result)
        finally:
            if pushed:
                self._pop_loading()

    def _load(self):
        """只读扫描运行中的进程（后台线程）；失败降级为空列表并提示。"""
        self._scan_gen += 1
        gen = self._scan_gen
        self._push_loading()
        _submit_scan(scan_running_processes,
                     _alive_cb(self, lambda o, r, e: o._finish_scan("load", gen, r, e)))

    def refresh_now(self):
        """手动刷新：后台重扫运行中 + 重读已安装，保留当前选中。

        只读操作：不启动、不结束任何进程，也不写注册表。
        """
        if self._refresh_inflight:
            return  # 上一次刷新还没回来，忽略连点
        self._refresh_inflight = True
        self._scan_gen += 1
        gen = self._scan_gen
        self._pending_keep = self._selected_sig()
        self._pending_installed = None
        self._push_loading()

        def _work():
            # 运行中与已安装一起在后台取；失败分开记
            run, run_err = None, None
            try:
                run = scan_running_processes()
            except Exception as exc:                   # noqa: BLE001
                run_err = exc
            inst = None
            try:
                inst = scan_installed_programs()
            except Exception:                          # noqa: BLE001
                inst = []
            return run, run_err, inst

        def _done(o, r, e):
            if e is not None:
                o._finish_scan("refresh", gen, None, e)
                return
            run, run_err, inst = r
            o._pending_installed = inst
            o._finish_scan("refresh", gen, run, run_err)

        _submit_scan(_work, _alive_cb(self, _done))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F5:
            self.refresh_now()
            return
        super().keyPressEvent(event)

    def _ensure_installed(self):
        """后台读一次已安装程序（开始菜单 + 注册表）。失败不影响运行中列表。"""
        if self._installed is not None or self._installed_inflight:
            return
        self._installed_inflight = True
        self._push_loading()

        def _done(o, r, e):
            o._finish_scan("installed", 0, r, e)

        _submit_scan(scan_installed_programs, _alive_cb(self, _done))

    #: 有变动后等多久自动重排（用户要求「隔两秒一次」，测试里可调小）
    _PENDING_DELAY = 2.0

    def _refresh_live(self):
        """每秒复查运行中的程序：**只刷状态，不动列表结构**。

        教训：之前允许每秒插入/删除行，结果列表会停在某个莫名其妙的顺序上
        （已安装项跑到第一行），用户根本没法选。大厂的进程/文件列表也是这个规矩：
        打开期间顺序固定，新增项走显式刷新。

        现在每秒只做一件事：把已有行的徽标（前台/可见/已最小化/运行中）刷新。
        有新程序启动或退出时，在「刷新」按钮上标出数量，由用户决定什么时候重排。
        第 202 轮：扫描放后台线程，上一次还没回来就跳过本轮（不堆积）。
        """
        if self._live_inflight or self._closing:
            return
        self._live_inflight = True

        def _done(o, r, e):
            o._finish_scan("live", 0, r, e, pushed=False)

        _submit_scan(scan_running_processes, _alive_cb(self, _done))

    def _apply_live(self, running):
        """把后台拿到的运行中列表刷到已有行（不重建、不动顺序）。"""
        try:
            self._running = running
            items = self._merge()
        except Exception:                              # noqa: BLE001 - 刷新失败别打扰用户
            return
        by_key = {self._key_of(c): c for c in items}

        self.list.blockSignals(True)
        for row in self._rows:
            c = by_key.get(row["key"])
            if c is None:
                self._paint_exited(row)                # 退出的进程：标灰，等用户刷新
                continue
            row["cand"] = c
            self._item_to_cand[id(row["item"])] = c
            self._paint_row(row, c)
        self.list.blockSignals(False)

        self._candidates = [row["cand"] for row in self._rows]
        self._sig = self._sig_of(self._candidates)

        # 有新进程 / 少了进程 → 先在刷新按钮上挂数字；两秒内没人动就自动重排一次。
        # 用户明确要求「不能一直不动」，但也说过「别在我选的时候乱动」：
        # 所以拖动/滚动列表、正在搜索框打字时都先等着，手一停就应用。
        existing = {r["key"] for r in self._rows}
        pending = sum(1 for k in by_key if k not in existing)
        pending += sum(1 for k in existing if k not in by_key)
        if not pending:
            self._pending_since = None
            self.btn_refresh.setText(_("scan.refresh"))
            return

        self.btn_refresh.setText(tr("scan.refresh_pending", n=pending))
        now = time.monotonic()
        if self._pending_since is None:
            self._pending_since = now
            return
        if now - self._pending_since < self._PENDING_DELAY:
            return
        if self._list_pressed or self.search.hasFocus():
            return                                     # 用户正在操作，等手停
        self._apply_pending()

    def eventFilter(self, obj, event):
        if obj is self.list:
            if event.type() == QEvent.MouseButtonPress:
                self._list_pressed = True
            elif event.type() in (QEvent.MouseButtonRelease, QEvent.Leave):
                self._list_pressed = False
        return super().eventFilter(obj, event)

    def _apply_pending(self):
        """把手里的变动顺序真正应用一次：重排、保留选中、保留滚动位置。"""
        keep = self._selected_sig()
        scroll = self.list.verticalScrollBar().value()

        def _done(o, r, e):
            o._apply_pending_result(r, e, keep, scroll)

        _submit_scan(scan_running_processes, _alive_cb(self, _done))

    def _apply_pending_result(self, running, error, keep=None, scroll=None):
        if error is not None:
            return
        try:
            self._running = running
            self._candidates = self._merge()
        except Exception:                              # noqa: BLE001
            return
        self._sig = self._sig_of(self._candidates)
        self._pending_since = None
        self.btn_refresh.setText(_("scan.refresh"))
        self._apply_filter(keep=keep)
        if scroll is not None:
            self.list.verticalScrollBar().setValue(scroll)

    def _paint_exited(self, row):
        """进程已经退出：把徽标改成灰的「已退出」，不删行、不动顺序。"""
        badge = row["refs"]["badge"]
        if badge.text() != _("scan.badge.exited"):
            badge.setText(_("scan.badge.exited"))
            badge.setStyleSheet(
                "font-size: 11px; padding: 1px 7px; border-radius: 7px; "
                "background: transparent; " + _badge_css(theme.TEXT_DIM))

    def _current_cand(self):
        """当前选中行对应的候选。

        不能用 currentRow() 去索引 _visible()：过滤是隐藏行，行号仍是全表的，
        两者会错位（选第 2 行却拿到第 2 个可见项）。
        """
        item = self.list.currentItem()
        if item is None:
            return None
        if item.isHidden():
            return None
        return self._item_to_cand.get(id(item))

    def _selected_sig(self):
        c = self._current_cand()
        if c is None:
            return None
        return (c.get("name", ""), c.get("exe", ""))

    def closeEvent(self, event):
        self._closing = True
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        ov = getattr(self, "_loading_overlay", None)
        if ov is not None:
            ov.stop()
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        ov = getattr(self, "_loading_overlay", None)
        if ov is not None and ov.isVisible():
            ov._fit()

    # ────────────────────────── 过滤 / 渲染 ──────────────────────────
    def _haystack(self, c):
        return " ".join((
            c.get("display", "") or "",
            c.get("name", "") or "",
            c.get("title", "") or "",
            os.path.dirname(c.get("exe", "") or ""),
        )).lower()

    def _visible(self):
        text = (self.search.text() or "").strip().lower()
        if not text:
            return list(self._candidates)
        return [c for c in self._candidates if text in self._haystack(c)]

    def _on_search_changed(self, _text):
        # 防抖：连续输入时只过滤一次（不重建控件）
        self._filter_timer.start()

    def _apply_filter(self, keep=None):
        """重建列表并应用当前搜索词。

        只在**数据变了**（扫描结果/已安装列表/语言）时调用。搜索框打字走
        `_update_visibility`，只隐藏行、不重建 —— 每行是一个 QWidget，
        重建 185 行要 0.4 秒，逐键重建会让输入卡死。
        """
        self._rows = []
        self._item_to_cand = {}
        self.list.blockSignals(True)
        self.list.clear()

        pending_icons = []
        for c in self._candidates:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 58))
            self.list.addItem(item)
            row, refs = self._make_row(c)
            self.list.setItemWidget(item, row)
            self._rows.append({"item": item, "cand": c, "refs": refs,
                               "key": self._key_of(c)})
            self._item_to_cand[id(item)] = c
            pending_icons.append((refs["icon"], c.get("exe", "")))

        if not self._rows:
            item = QListWidgetItem(_("scan.no_match"))
            item.setFlags(Qt.NoItemFlags)
            self.list.addItem(item)
            self.list.blockSignals(False)
            self._on_selection_changed()
            return

        self.list.blockSignals(False)
        self._fill_icons(pending_icons)
        self._update_visibility(keep=keep)

    def _update_visibility(self, keep=None):
        """只切隐藏/显示，不重建控件。"""
        visible = self._visible()
        vis_ids = {id(c) for c in visible}

        self.list.blockSignals(True)
        for row in self._rows:
            row["item"].setHidden(id(row["cand"]) not in vis_ids)
        self.list.blockSignals(False)

        # 刷新数据时按 keep 还原原选中（同名同路径）
        if keep:
            for row in self._rows:
                c = row["cand"]
                if (c.get("name", ""), c.get("exe", "")) == keep and not row["item"].isHidden():
                    self.list.blockSignals(True)
                    self.list.setCurrentItem(row["item"])
                    self.list.blockSignals(False)
                    self._on_selection_changed()
                    return

        # 没有 keep 时：保留原选中；原选中被过滤掉就选第一个可见行
        current = self.list.currentItem()
        current_cand = self._item_to_cand.get(id(current)) if current else None
        if current_cand is None or id(current_cand) not in vis_ids:
            first = next((r["item"] for r in self._rows if not r["item"].isHidden()), None)
            if first is not None:
                self.list.blockSignals(True)
                self.list.setCurrentItem(first)
                self.list.blockSignals(False)
        self._on_selection_changed()

    def _placeholder_icon(self):
        """通用程序图标，只取一次。"""
        if self._placeholder is None:
            try:
                self._placeholder = self._icon_provider.icon(
                    QFileIconProvider.IconType.File)
            except Exception:                          # noqa: BLE001
                self._placeholder = QIcon()
        return self._placeholder

    def _fill_icons(self, pending):
        """首屏同步补前 15 个图标，剩下的每 10ms 补一批。

        系统取图标是逐文件走 shell 的，185 行同步做要 3 秒左右，
        期间窗口完全卡死。分批之后窗口先出来，图标随后落位。
        """
        self._icon_gen = getattr(self, "_icon_gen", 0) + 1
        gen = self._icon_gen
        if not pending:
            return

        def _apply(entries):
            for label, exe in entries:
                try:
                    label.setPixmap(self._icon_for(exe).pixmap(_ICON_SIZE, _ICON_SIZE))
                except Exception:                      # noqa: BLE001
                    pass

        _apply(pending[:15])
        rest = list(pending[15:])
        if not rest:
            return

        def _step():
            if gen != getattr(self, "_icon_gen", 0):
                return                                  # 列表已重建，别往旧行上贴
            started = time.monotonic()
            while rest and (time.monotonic() - started) < 0.01:
                label, exe = rest.pop(0)
                try:
                    label.setPixmap(self._icon_for(exe).pixmap(_ICON_SIZE, _ICON_SIZE))
                except Exception:                      # noqa: BLE001
                    pass
            if rest:
                QTimer.singleShot(0, _step)

        QTimer.singleShot(0, _step)

    def _icon_for(self, exe):
        key = (exe or "").lower()
        cached = self._icon_cache.get(key)
        if cached is not None:
            return cached
        try:
            if exe and os.path.isfile(exe):
                icon = self._icon_provider.icon(QFileInfo(exe))
            else:
                icon = self._icon_provider.icon(QFileIconProvider.IconType.File)
        except Exception:                              # noqa: BLE001 - 图标失败不能影响列表
            icon = QIcon()
        self._icon_cache[key] = icon
        return icon

    def _make_row(self, c):
        row = QFrame()
        row.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(6, 4, 6, 4)
        rl.setSpacing(10)

        icon_label = QLabel()
        icon_label.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        # 先放通用图标，真实图标由 _fill_icons 分批补 —— 185 行同步取图标要 3 秒
        icon_label.setPixmap(self._placeholder_icon().pixmap(_ICON_SIZE, _ICON_SIZE))
        icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        rl.addWidget(icon_label, 0, Qt.AlignVCenter)

        left = QVBoxLayout()
        left.setSpacing(2)

        display = c.get("display") or c.get("name") or ""
        name = ElideLabel(display, Qt.ElideRight)
        theme.tone(name, "text", 13, bold=True, extra="background: transparent;")
        name.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        left.addWidget(name)

        # 第二行：进程名 · 所在文件夹。已装程序的 display 可能不等于进程名，
        # 这时把进程名也露出来，方便用户对账（用户看不到就还是不知道选的是啥）。
        sub_text = c.get("name") or ""
        folder = os.path.dirname(c.get("exe", "")) or _("scan.dir_unreadable")
        if display and display.lower() != sub_text.lower():
            sub_text = f"{sub_text} · {folder}"
        else:
            sub_text = folder
        sub = ElideLabel(sub_text, Qt.ElideMiddle)
        theme.tone(sub, "muted", 11, extra="background: transparent;")
        sub.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        left.addWidget(sub)
        rl.addLayout(left, 1)

        # 状态徽标：前台（有焦点）/ 可见（窗口在屏幕上）/ 已最小化 / 运行中 / 已安装
        badge_text, badge_style = self._badge_for(c)
        badge = QLabel(badge_text)
        badge.setStyleSheet(
            "font-size: 11px; padding: 1px 7px; border-radius: 7px; background: transparent;"
            + badge_style
        )
        badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        rl.addWidget(badge, 0, Qt.AlignVCenter)
        # 不再单独画一列窗口标题：运行中条目的主标题就是窗口标题，
        # 再画一列既重复又会把行撑宽（之前就是这么把标题挤出可视区的）。
        return row, {"icon": icon_label, "name": name, "sub": sub, "badge": badge}

    @staticmethod
    def _badge_for(c):
        """状态徽标文案 + 配色。抽出来是因为每秒刷新要原地改它。"""
        if c.get("foreground"):
            return _("scan.badge.foreground"), _badge_css(theme.WARN)
        if c.get("minimized"):
            return _("scan.badge.minimized"), _badge_css(theme.TEXT_DIM)
        if c.get("title"):
            return _("scan.badge.visible"), _badge_css(theme.ACCENT)
        if c.get("running"):
            return _("scan.badge.running"), _badge_css(theme.OK)
        return _("scan.badge.installed"), _badge_css(theme.TEXT_MUTED)

    @staticmethod
    def _sub_text_for(c):
        display = c.get("display") or c.get("name") or ""
        name = c.get("name") or ""
        folder = os.path.dirname(c.get("exe", "")) or _("scan.dir_unreadable")
        if display and display.lower() != name.lower():
            return f"{name} · {folder}"
        return folder

    def _paint_row(self, row, c):
        """把一条候选的最新状态刷到已有控件上（不重建、不动顺序、不动选中）。"""
        refs = row["refs"]
        display = c.get("display") or c.get("name") or ""
        if refs["name"].full_text() != display:
            refs["name"].set_full_text(display)
        sub_text = self._sub_text_for(c)
        if refs["sub"].full_text() != sub_text:
            refs["sub"].set_full_text(sub_text)
        badge_text, badge_style = self._badge_for(c)
        if refs["badge"].text() != badge_text:
            refs["badge"].setText(badge_text)
            refs["badge"].setStyleSheet(
                "font-size: 11px; padding: 1px 7px; border-radius: 7px; "
                "background: transparent;" + badge_style)

    def _on_selection_changed(self):
        # 扫描失败时的提示信息不能被空列表的选中逻辑清掉
        if self._scan_failed:
            self.btn_ok.setEnabled(False)
            return
        c = self._current_cand()
        if c is None:
            self.btn_ok.setEnabled(False)
            self.detail.setText("")
            return
        self.btn_ok.setEnabled(True)
        lines = [tr("scan.detail_name", name=c.get("name") or "")]
        display = c.get("display") or ""
        if display and display.lower() != (c.get("name") or "").lower():
            lines.append(tr("scan.detail_display", display=display))
        lines.append(tr("scan.detail_path",
                        path=os.path.dirname(c.get("exe", ""))
                        or _("scan.dir_unreadable_short")))
        # 主标题已经用了窗口标题时不再重复一行
        if c.get("title") and c["title"] != display:
            lines.append(tr("scan.detail_title", title=c["title"]))
        if not c.get("accessible"):
            lines.append(_("scan.detail_inaccessible"))
        self.detail.setText("\n".join(lines))

    def _on_accept(self):
        cand = self._current_cand()
        if cand is None:
            return
        self._selected = cand
        self.accept()

    def selected_candidate(self):
        return self._selected
