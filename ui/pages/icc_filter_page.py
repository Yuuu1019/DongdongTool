"""
ICC 滤镜页面

- 把原「全局设置」里的 ICC 卡片迁入，并新增 ICC 文件库能力
- 文件库：按钮添加 / 拖拽添加（.icc/.icm，拖进本窗任意位置都算）/ 应用 / 取消 / 删除 / 打开目录
- 基础配置：当前 ICC 文件（v2 / v4 都支持，直接写显示器关联表）
- 底层色彩应用走 core.icc_library（委托 sys_settings），全程不写 HKLM

拖拽说明（本轮重做，彻底解决）：
- 现代资源管理器拖文件走 **OLE/COM 拖放（IDropTarget）**，不是旧式
  WM_DROPFILES。因此整窗拖放由 MainWindow 用 Qt 原生 dragEnterEvent /
  dropEvent 统一接收（顶层窗口接收最稳，不会被 viewport / 堆叠窗口吞），
  过滤出 .icc/.icm 后路由到本页 `_on_icc_files_dropped`。
- 本页所有输入控件都关掉 setAcceptDrops（输入框、文件库列表），让拖放事件
  能一路冒泡到 MainWindow，不会出现「拖进某块区域没反应」。
"""

import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QLineEdit, QFileDialog, QListWidgetItem,
)
from ui import theme
from PySide6.QtCore import Qt, QSize

from ui.page_shell import (
    PageShell, SectionCard, FormGrid, field_with_button,
)
from ui.widgets import ElidedLabel, InnerScrollList
from ui.notify import notify_info, notify_warn
from ui.dialog_frame import ConfirmDialog, ConfirmGlyph
from core.config import Config
from core.logger import Logger
from core import icc_library
from core.i18n import _, tr, register_listener

#: 文件库接受的色彩配置文件扩展名（统一小写比较）
ICC_EXTENSIONS = (".icc", ".icm")


def _running_as_admin():
    """当前进程是否管理员（决定要不要提示拖放可能被拦）。"""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                          # noqa: BLE001 - 非 Windows
        return False


def filter_icc_paths(paths):
    """从任意路径列表里挑出 .icc / .icm（扩展名小写比较）。纯函数，便于单测。

    MainWindow.dropEvent 从 OLE 拖放拿到本地路径列表，这里只负责按扩展名
    过滤，不碰 Qt 事件对象、不碰文件系统。
    """
    out = []
    for p in paths or []:
        if os.path.splitext(p)[1].lower() in ICC_EXTENSIONS:
            out.append(p)
    return out


# 文件库列表：拖放由 MainWindow 在顶层用 OLE 接管，列表本身 acceptDrops=False
# 把事件冒泡上去即可（见 _build_ui 里的 setAcceptDrops(False)）。


class IccFilterPage(QWidget):
    def __init__(self):
        super().__init__()
        self._build_ui()
        self._refresh_library()
        # ★ 第 71 轮：一进页面就把「用户自己原来的 ICC」记成基线。
        #   只在基线不存在时写，之后 apply 绝不覆盖它 —— 这是"还原原来的"
        #   的唯一依据。测试进程里 icc_apply 会自己跳过真实写入。
        icc_library.ensure_baseline()
        self._load_config()          # 基线抓完再刷「系统默认 ICC」，否则首开显示「没有记录」

        # 订阅语言切换：全局设置改语言后本页立即重翻
        register_listener(self._on_language_changed)

    def _build_ui(self):
        # 文件拖入由 MainWindow 的 Qt OLE 拖放统一接收（顶层窗口），整窗任意
        # 位置拖入 .icc/.icm 都会被捕获并路由到本页（见 main_window.dropEvent
        # → _on_native_drop）。本页各控件都已 setAcceptDrops(False)，让拖放
        # 事件能冒泡到 MainWindow，不依赖 Qt 的逐控件拖放链路。
        shell = PageShell(self)
        shell.add_header(
            _("icc.title"),
            _("icc.subtitle"),
        )
        layout = shell.layout
        self._shell = shell

        # ── 系统默认 ICC（只读记录，不改任何设置） ──
        # ★ 原来这里是「当前 ICC 文件 + 保存配置」：输入框只是把路径存进 config，
        #   对系统没有任何作用，真正生效的是下面文件库里的「应用」。留着只会误导。
        #   现在改成「本机初始配置」记录卡：第一次打开本页时抓一次显示器关联，
        #   之后一直保留，供用户对照 / 一键改回。
        cfg = SectionCard(
            _("icc.basic_card"),
            _("icc.basic_hint"),
        )
        self.lbl_default = QLabel("")
        self.lbl_default.setObjectName("StatusText")
        self.lbl_default.setWordWrap(True)
        self.lbl_default.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
        cfg.body.addWidget(self.lbl_default)

        # 路径是不能断行的长字符串，用 ElidedLabel：窄窗口下显示省略号，
        # 完整路径进 tooltip（WordWrap 对无空格路径无效，会把整页顶宽）。
        self.lbl_default_path = ElidedLabel("")
        self.lbl_default_path.setObjectName("AdviceText")
        self.lbl_default_path.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
        cfg.body.addWidget(self.lbl_default_path)

        self.btn_default_restore = QPushButton(_("icc.default.restore"))
        self.btn_default_restore.setObjectName("DialogAction")
        self.btn_default_restore.setMinimumWidth(150)
        self.btn_default_restore.setCursor(Qt.PointingHandCursor)
        self.btn_default_restore.clicked.connect(self._on_restore_original)

        # 默认配置允许改：用户第一次启动时可能挂着别的 ICC，需要能纠正记录
        self.btn_default_use = QPushButton(_("icc.default.use_current"))
        self.btn_default_use.setObjectName("DialogAction")
        self.btn_default_use.setMinimumWidth(120)
        self.btn_default_use.setCursor(Qt.PointingHandCursor)
        self.btn_default_use.clicked.connect(self._on_use_current_as_default)

        self.btn_default_pick = QPushButton(_("icc.default.pick"))
        self.btn_default_pick.setObjectName("DialogAction")
        self.btn_default_pick.setMinimumWidth(120)
        self.btn_default_pick.setCursor(Qt.PointingHandCursor)
        self.btn_default_pick.clicked.connect(self._on_pick_default_file)

        self.btn_default_detect = QPushButton(_("icc.default.detect"))
        self.btn_default_detect.setObjectName("DialogAction")
        self.btn_default_detect.setMinimumWidth(120)
        self.btn_default_detect.setCursor(Qt.PointingHandCursor)
        self.btn_default_detect.clicked.connect(self._on_detect_default)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch(1)
        actions.addWidget(self.btn_default_restore)
        actions.addWidget(self.btn_default_use)
        actions.addWidget(self.btn_default_pick)
        actions.addWidget(self.btn_default_detect)
        actions.addStretch(1)
        cfg.body.addLayout(actions)
        layout.addWidget(cfg)

        # ── 文件库 ──
        lib = SectionCard(
            _("icc.lib_card"),
            _("icc.lib_hint"),
        )
        self.list_lib = InnerScrollList()
        # 关掉列表自身的拖放：否则 QListWidget 默认 acceptDrops=True 会吞掉
        # 拖入事件（期望内部 item 拖放），导致整窗拖入无法冒泡到 MainWindow
        # 的 OLE 拖放接收器。交给 MainWindow 统一处理即可。
        self.list_lib.setAcceptDrops(False)
        lib.body.addWidget(self.list_lib)

        row = QHBoxLayout()
        btn_add = QPushButton(_("icc.add_file"))
        btn_add.setObjectName("DialogAction")
        btn_add.setCursor(Qt.PointingHandCursor)
        btn_add.clicked.connect(self._on_add_file)
        btn_open = QPushButton(_("icc.open_dir"))
        btn_open.setObjectName("DialogAction")
        btn_open.setCursor(Qt.PointingHandCursor)
        btn_open.clicked.connect(self._on_open_dir)
        # ★ 第 75 轮：用户报「屏幕有噪点」这种说不清的问题，靠文字没法定位。
        #   一键把环境 / 关联表 / 当前 LUT / profile 曲线 / 日志 / 截图 打包，
        #   发回来就能查。
        btn_diag = QPushButton(_("icc.export_diag"))
        btn_diag.setObjectName("DialogAction")
        btn_diag.setCursor(Qt.PointingHandCursor)
        btn_diag.clicked.connect(self._on_export_diag)
        btn_diag.setToolTip(_("icc.export_diag_tip"))

        row.addStretch(1)
        row.addWidget(btn_add)
        row.addWidget(btn_open)
        row.addWidget(btn_diag)
        row.addStretch(1)
        lib.body.addLayout(row)

        # ★ 第 78 轮：管理员运行时给一条明确的替代路径。
        #   跨权限（UIPI）拖放不保证成功，与其让用户以为「拖进来没反应是坏的」，
        #   不如在页面上直说「用添加文件」。
        self._lbl_elevated = None
        if _running_as_admin():
            self._lbl_elevated = QLabel(_("icc.elevated_hint"))
            self._lbl_elevated.setWordWrap(True)
            theme.tone(self._lbl_elevated, "warn", 11,
                       extra="background: transparent;")
            lib.body.addWidget(self._lbl_elevated)

        layout.addWidget(lib)

        # 留引用供语言切换重翻
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label
        self._cfg_card = cfg
        self._lib_card = lib
        self._btn_restore = self.btn_default_restore
        self._btn_detect = self.btn_default_detect
        self._btn_use = self.btn_default_use
        self._btn_pick = self.btn_default_pick
        self._btn_add = btn_add
        self._btn_open = btn_open
        self._btn_diag = btn_diag

        layout.addStretch()

    # ── 原生拖放入口 ──
    # 文件拖入由 MainWindow 的 WM_DROPFILES 原生处理接管（绕开 Qt 拖放链路），
    # 过滤出 .icc/.icm 后直接调用本方法：加入文件库并应用第一个有效文件。
    def _on_icc_files_dropped(self, paths):
        # 拖入即应用：加入文件库后直接应用第一个有效文件
        added = self._add_icc_files(paths, source="拖拽添加", silent=True)
        if not added:
            return
        first = added[0]
        Logger.info(
            f"ICC 滤镜：拖拽文件已加入并直接应用——{os.path.basename(first)}")
        self._on_apply(first)

    # ── 顶部按钮 ──
    def _on_add_file(self):
        paths, _extra = QFileDialog.getOpenFileNames(
            self, _("icc.pick_icc"), "",
            _("icc.filter_icc"),
        )
        if not paths:
            return
        self._add_icc_files(paths, source="按钮添加")

    def _add_icc_files(self, paths, source, silent=False):
        """把 .icc / .icm 路径加入文件库：逐条记日志，汇总如实反馈。

        按钮添加与拖拽添加共用本方法；部分失败时列出具体文件与原因，
        绝不静默吞掉（用户第 39 轮：真实操作都要记入日志）。
        返回成功加入的路径列表（供拖拽「加入并应用」复用）。
        silent=True 时跳过「已添加 N 个」的成功弹窗（交给调用方统一反馈）。
        """
        added, failed = [], []
        for p in paths:
            ok, msg, _extra = icc_library.add_icc(p)
            name = os.path.basename(p)
            if ok:
                added.append(p)
                Logger.info(f"ICC 文件库：{name} 已加入（{source}）")
            else:
                failed.append((name, msg))
                Logger.warn(f"ICC 文件库：{name} 加入失败（{source}）——{msg}")
        self._refresh_library()
        if not failed:
            if added and not silent:
                notify_info(_("common.tip"), tr("icc.added_n", n=added))
            # silent 且 added：不弹「已添加」，交给调用方（拖拽→应用）统一反馈
            return added
        detail = "\n".join(f"· {n}：{m}" for n, m in failed)
        if added:
            notify_warn(
                _("icc.partial_fail_title"),
                tr("icc.partial_fail_body", added=added, n=len(failed), detail=detail),
            )
        else:
            notify_warn(_("icc.add_fail_title"), detail)
        return added

    def _on_open_dir(self):
        ok, msg = icc_library.open_icc_dir()
        if not ok:
            notify_info(_("common.tip"), msg)

    # ── 诊断包 ──
    def _grab_screen_png(self):
        """当前屏幕截图的 PNG 字节；失败返回 None。"""
        try:
            from PySide6.QtCore import QBuffer, QByteArray
            from PySide6.QtWidgets import QApplication
            screen = QApplication.primaryScreen()
            if screen is None:
                return None
            pix = screen.grabWindow(0)
            if pix.isNull():
                return None
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QBuffer.WriteOnly)
            pix.save(buf, "PNG")
            buf.close()
            return bytes(ba.data())
        except Exception:                          # noqa: BLE001 - 没有截图也要出包
            return None

    def _on_export_diag(self):
        """把定位噪点需要的东西打成一个 zip。"""
        from core import diagnose
        shot = self._grab_screen_png()
        try:
            gray = diagnose.gray_test_png_bytes()
        except Exception:                          # noqa: BLE001
            gray = None
        ok, msg = diagnose.export(screenshot_png=shot, gray_png=gray)
        if not ok:
            Logger.error(f"诊断包导出失败：{msg}")
            notify_warn(_("icc.diag_fail"), msg)
            return
        Logger.info(f"诊断包已导出：{msg}")
        notify_info(_("common.tip"), _("icc.diag_saved").format(path=msg))
        try:
            os.startfile(os.path.dirname(msg))     # 直接打开所在文件夹
        except Exception:                          # noqa: BLE001
            pass

    def _on_apply(self, path):
        """应用前先看曲线质量：暗部被压死的曲线会让画面出色带/颗粒，得先问。"""
        quality = icc_library.curve_quality(path)
        if quality.get("severity") == "warn":
            reasons = "\n".join(f"· {r}" for r in quality.get("reasons") or [])
            if not ConfirmDialog.ask(
                self,
                _("icc.curve_warn_title"),
                _("icc.curve_warn_body").format(reasons=reasons),
                ok_text=_("icc.curve_warn_ok"),
                cancel_text=_("common.cancel"),
                kind=ConfirmGlyph.KIND_WARNING,
            ):
                return
        ok, msg = icc_library.apply_icc(path)
        (Logger.info if ok else Logger.error)(
            f"ICC 应用：{os.path.basename(path)}——{msg}"
        )
        if ok:
            notify_info(_("common.tip"), msg)
        else:
            notify_warn(_("icc.apply_fail"), msg)
        self._refresh_library()

    def _on_cancel(self):
        ok, msg = icc_library.cancel_icc()
        (Logger.info if ok else Logger.error)(f"ICC 取消应用：{msg}")
        if ok:
            notify_info(_("common.tip"), msg)
        else:
            notify_warn(_("icc.cancel_fail"), msg)
        self._refresh_library()

    def _on_delete(self, path):
        ok, msg, _extra = icc_library.remove_icc(path)
        (Logger.info if ok else Logger.error)(
            f"ICC 删除：{os.path.basename(path)}——{msg}"
        )
        if ok:
            notify_info(_("common.tip"), msg)
        else:
            notify_warn(_("icc.delete_fail"), msg)
        self._refresh_library()

    def _refresh_library(self):
        self.list_lib.clear()
        active = icc_library.get_active_icc()
        for path in icc_library.list_icc():
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 42))
            self.list_lib.addItem(item)

            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(4, 4, 4, 4)
            h.setSpacing(8)

            # 名字 + 曲线信息两行：用户最常问「为什么应用了没反应」，
            # 直接把「这个文件带不带校准曲线、改动多少」摆在文件名下面。
            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)

            name = QLabel(os.path.basename(path))
            theme.tone(name, "text", 13, extra="background: transparent;")
            text_col.addWidget(name)

            try:
                info = icc_library.curve_info(path)
                if isinstance(info, tuple) and len(info) == 2:
                    has_curve, dev = bool(info[0]), float(info[1])
                else:
                    has_curve, dev = False, 0.0
            except Exception:                      # noqa: BLE001 - 列表渲染不许被拖垮
                has_curve, dev = False, 0.0

            try:
                quality = icc_library.curve_quality(path)
                bad_curve = quality.get("severity") == "warn"
            except Exception:                      # noqa: BLE001
                quality, bad_curve = {}, False

            if has_curve:
                sub_text = _("icc.curve_dev").format(n=dev)
                if bad_curve:
                    # 暗部被压死的曲线：红色标出来，用户一眼知道别用
                    sub_text += f" · {_('icc.curve_bad_tag')}"
                    sub_tone = "danger"
                else:
                    sub_tone = "ok" if dev >= 8 else "dim"
            else:
                sub_text = _("icc.no_curve")
                sub_tone = "dim"
            sub = QLabel(sub_text)
            theme.tone(sub, sub_tone, 11, extra="background: transparent;")
            if bad_curve and quality.get("reasons"):
                sub.setToolTip("\n".join(f"· {r}" for r in quality["reasons"]))
            text_col.addWidget(sub)
            h.addLayout(text_col, 1)

            if active and os.path.normcase(active) == os.path.normcase(path):
                tag = QLabel(_("icc.active"))
                theme.tone(tag, "ok", 11, extra="background: transparent;")
                h.addWidget(tag)

            btn_app = QPushButton(_("icc.apply"))
            btn_app.setObjectName("RowAction")
            btn_app.setFixedSize(54, 26)
            btn_app.setCursor(Qt.PointingHandCursor)
            btn_app.clicked.connect(lambda _=False, p=path: self._on_apply(p))
            h.addWidget(btn_app)

            btn_cancel = QPushButton(_("icc.cancel"))
            btn_cancel.setObjectName("RowAction")
            btn_cancel.setFixedSize(54, 26)
            btn_cancel.setCursor(Qt.PointingHandCursor)
            btn_cancel.clicked.connect(lambda _=False: self._on_cancel())
            h.addWidget(btn_cancel)

            btn_del = QPushButton(_("icc.delete"))
            btn_del.setObjectName("RowAction")
            btn_del.setFixedSize(54, 26)
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.clicked.connect(lambda _=False, p=path: self._on_delete(p))
            h.addWidget(btn_del)

            self.list_lib.setItemWidget(item, row)

    # ── 语言切换 ──
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("icc.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("icc.subtitle"))
        if getattr(self, "_cfg_card", None) is not None:
            if self._cfg_card.title_label is not None:
                self._cfg_card.title_label.setText(_("icc.basic_card"))
            if self._cfg_card.subtitle_label is not None:
                self._cfg_card.subtitle_label.setText(_("icc.basic_hint"))
        if getattr(self, "_lib_card", None) is not None:
            if self._lib_card.title_label is not None:
                self._lib_card.title_label.setText(_("icc.lib_card"))
            if self._lib_card.subtitle_label is not None:
                self._lib_card.subtitle_label.setText(_("icc.lib_hint"))
        if getattr(self, "_btn_restore", None) is not None:
            self._btn_restore.setText(_("icc.default.restore"))
        if getattr(self, "_btn_detect", None) is not None:
            self._btn_detect.setText(_("icc.default.detect"))
        if getattr(self, "_btn_use", None) is not None:
            self._btn_use.setText(_("icc.default.use_current"))
        if getattr(self, "_btn_pick", None) is not None:
            self._btn_pick.setText(_("icc.default.pick"))
        if getattr(self, "_btn_add", None) is not None:
            self._btn_add.setText(_("icc.add_file"))
        if getattr(self, "_btn_open", None) is not None:
            self._btn_open.setText(_("icc.open_dir"))
        if getattr(self, "_lbl_elevated", None) is not None:
            self._lbl_elevated.setText(_("icc.elevated_hint"))
        if getattr(self, "_btn_diag", None) is not None:
            self._btn_diag.setText(_("icc.export_diag"))
            self._btn_diag.setToolTip(_("icc.export_diag_tip"))
        self._refresh_default_card()      # 默认 ICC 卡文案随语言重画
        self._refresh_library()

    # ── 基础配置 ──
    def _load_config(self):
        """只刷新「系统默认 ICC」记录卡，不再读写 icc_profile 配置项。"""
        self._refresh_default_card()

    def _default_paths(self):
        """本机默认 ICC：第一次记录后一直保留，之后不再被系统状态覆盖。

        优先级：配置里已记录的 → 基线（显示器关联表）→ 系统当前 ICC。
        新版 Windows 的关联表经常是空的，所以必须有第三条兜底，
        否则卡片永远显示「没有记录」。
        """
        saved = Config.get("icc_default_paths")
        if isinstance(saved, list) and saved:
            return [p for p in saved if isinstance(p, str) and p]

        paths = icc_library.baseline_paths()
        if not paths:
            current = icc_library.get_active_icc()
            paths = [current] if current else []
        if paths:
            from datetime import datetime
            Config.set("icc_default_paths", paths)
            Config.set("icc_default_captured",
                       datetime.now().strftime("%Y-%m-%d %H:%M"))
            Config.save()
        return paths

    def _refresh_default_card(self):
        """显示第一次记录下来的本机默认 ICC；没有记录就提示可重新检测。"""
        paths = self._default_paths()
        active = icc_library.get_active_icc()

        if not paths:
            self.lbl_default.setText(_("icc.default.none"))
            self.lbl_default_path.setVisible(False)
            self.btn_default_restore.setEnabled(False)
            self.btn_default_detect.setVisible(True)
            return

        names = [os.path.basename(p) for p in paths]
        captured = Config.get("icc_default_captured") or ""
        self.lbl_default.setText(_("icc.default.found").format(
            names="、".join(names), time=captured))
        self.lbl_default_path.setText("\n".join(paths))
        self.lbl_default_path.setVisible(True)

        same = bool(active) and os.path.basename(active) in names
        self.btn_default_restore.setEnabled(not same)
        self.btn_default_restore.setToolTip(
            _("icc.default.is_current") if same else "")
        self.btn_default_detect.setVisible(False)

    def _set_default_profile(self, paths):
        """把给定文件记为「本机默认 ICC」，立即持久化并刷新卡片。"""
        paths = [p for p in paths if isinstance(p, str) and p]
        if not paths:
            notify_warn(_("icc.default.pick_fail"), _("icc.default.no_current"))
            return
        from datetime import datetime
        Config.set("icc_default_paths", paths)
        Config.set("icc_default_captured",
                   datetime.now().strftime("%Y-%m-%d %H:%M"))
        Config.save()
        Logger.info(f"ICC 默认配置已更新：{'；'.join(paths)}")
        self._refresh_default_card()
        notify_info(_("icc.default.updated"), "、".join(os.path.basename(p) for p in paths))

    def _on_use_current_as_default(self):
        """把系统当前正在用的 ICC 设为默认记录。"""
        current = icc_library.get_active_icc()
        if not current:
            notify_warn(_("icc.default.use_current"), _("icc.default.no_current"))
            return
        self._set_default_profile([current])

    def _on_pick_default_file(self):
        """手动挑一个 .icc/.icm 作为默认记录（只记录，不应用）。"""
        path, _extra = QFileDialog.getOpenFileName(
            self, _("icc.default.pick"), "", _("icc.filter_icc"))
        if path:
            self._set_default_profile([path])

    def _on_detect_default(self):
        """重新读一次系统当前 ICC 并记为默认（只在没有记录时出现）。"""
        Config.set("icc_default_paths", [])
        Config.set("icc_default_captured", "")
        ok, msg = icc_library.ensure_baseline()
        (Logger.info if ok else Logger.error)(f"ICC 默认配置检测：{msg}")
        self._refresh_default_card()
        if not self.btn_default_restore.isEnabled():
            notify_warn(_("icc.default.detect"), _("icc.default.none"))

    # ── 还原 / 撤销 ──
    def _on_restore_original(self):
        """把显示器 ICC 还原成用户自己原来的配置。

        ★ 第 77 轮：基线「存在但为空」是合法状态 —— 说明这台机器原本就没给
          显示器挂任何 ICC（用户从没设过）。以前这里只判断名字列表为空就报
          「还没有记录」，导致这类机器永远无法还原，只能手动去系统里清。
          现在只要有基线文件就允许还原（空 = 还原成不加载任何 ICC）。
        """
        has_baseline = icc_library.has_baseline()
        defaults = self._default_paths()
        if not has_baseline and not defaults:
            notify_warn(
                _("icc.restore_fail"),
                _("icc.restore_none"),
            )
            return
        names = (icc_library.baseline_names() if has_baseline
                 else [os.path.basename(p) for p in defaults])
        body = (_("icc.restore_confirm").format(profiles="、".join(names))
                if names else _("icc.restore_confirm_empty"))
        if not ConfirmDialog.ask(
            self,
            _("icc.restore_orig"),
            body,
            ok_text=_("icc.restore_btn"),
            cancel_text=_("common.cancel"),
            kind=ConfirmGlyph.KIND_WARNING,
            informative=_("icc.restore_informative"),
        ):
            return
        # 有关联表基线就用它（最准确）；没有基线但记录过默认配置，就把那个
        # ICC 重新应用一次 —— 新版 Windows 的关联表经常是空的，不能因此失去还原能力。
        if has_baseline:
            ok, msg = icc_library.restore_original()
        else:
            ok, msg = icc_library.apply_icc(defaults[0])
        (Logger.info if ok else Logger.error)(f"ICC 还原原来的：{msg}")
        if ok:
            notify_info(_("common.tip"), msg)
            # 配置里的「当前 ICC 文件」也跟着回到基线的第一个
            paths = icc_library.baseline_paths() or defaults
            if paths:
                Config.set("icc_profile", paths[0])
                Config.save()
            self._load_config()
        else:
            notify_warn(_("icc.restore_fail"), msg)
        self._refresh_library()
