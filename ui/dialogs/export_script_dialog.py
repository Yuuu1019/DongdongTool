"""
导出自动化脚本向导

把现有档案的「监控目标 + 触发条件 + 动作」导出成一套可双击运行的文件：
    启动器 .bat + 轻量运行器 + 规则文件

设计原则：
- 配置项全部复用现有档案（不另设一套互相独立的配置）。
- 独立运行器能完整执行的动作才允许导出；不支持的先列出来并拦住导出，
  绝不悄悄替换成空操作。
- 含「ICC 滤镜」动作时诚实告知：会切换显示器色彩配置、原值由运行器
  自动记录、可配「恢复 ICC 滤镜」动作还原（第 32 轮接线）。
- 复用导出目录绝不静默覆写（第 36 轮）：检测到已有一套导出文件时
  显著告知将覆盖/清理的内容，导出前再请用户确认一次；监控正在运行
  （实例锁里是活进程）时直接拦住并指路 /stop。
- 记住上次成功导出的目录（第 38 轮）：下次打开向导直接定位过去，
  不用从桌面开始层层点进去；目录已不存在（U 盘拔出等）则回落桌面。
- 向导里不做任何执行、不改任何系统设置，只写文件。
"""

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request

from PySide6.QtCore import Qt, QUrl
from ui.frost import CardFrame
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
    QSpinBox, QVBoxLayout,
)

from core import actions as action_impl
from core import runner_export
from core.config import Config
from ui import theme
from core.i18n import _, register_listener, tr
from ui.dialog_frame import FramelessDialog, ConfirmDialog
from ui.notify import notify_info, notify_warn
from core.profile import get_action_display_param, get_action_name

# ── ICC 导出提示（第 32 轮接线）──
# icc 已放行进导出运行器（第 31 轮），但「切换显示器色彩配置」必须在
# 向导里诚实展示：原值由运行器自动记录、可配「恢复 ICC 滤镜」动作还原。
# ★ 第 47 轮：界面渲染改用 _("exp.icc_notice") / _("exp.icc_tooltip")，
#   下面两个常量保留为中文原文（对外契约 + 既有测试直接引用），
#   两者 zh 文案必须逐字一致。
ICC_EXPORT_NOTICE = (
    "注意：这条规则含有「ICC 滤镜」动作，运行时会切换显示器色彩配置。\n"
    "运行器会在应用前自动记录当前的原值；如需还原，请在动作列表里"
    "再加一个「恢复 ICC 滤镜」动作。"
)
ICC_ROW_TOOLTIP = (
    "会切换显示器色彩配置。运行器会自动记录应用前的原值，"
    "可用「恢复 ICC 滤镜」动作还原。"
)

# ── 上次导出目录记忆（第 38 轮）──
# Config 键名单一事实来源：只有导出成功后才写入，避免把用户随手
# 浏览过但没导出的目录也当成「上次导出目录」。
LAST_EXPORT_DIR_KEY = "last_export_dir"


class ExportScriptDialog(FramelessDialog):
    def __init__(self, profile, parent=None):
        super().__init__(parent, _("exp.title"))
        self.profile = profile
        self.exported = None       # build_bundle 的结果
        self._reuse_stale = []     # 复用目录时将被清理的旧文件（第 36 轮）
        self.targets = self._collect_targets(profile)
        self.actions = list(profile.actions or [])
        self.condition = "close" if profile.trigger_mode == "close" else "start"

        # 标题栏挂应用名，内容区大标题才是「导出自动化脚本」
        self.title_bar.set_title(_("app.title"))
        self.setMinimumSize(600, 560)
        self.fit_to_screen(668, 1210)

        # 分区标题标签与 i18n key 的对应，供 _retranslate 统一重翻
        self._section_labels = []
        self.python_version = None
        self.python_exe = None

        self._build_ui()
        self._refresh_state()

        # 订阅语言切换：全局设置改语言后已打开的向导立即重翻
        register_listener(self._on_language_changed)

    # ────────────────────────── 数据 ──────────────────────────
    @staticmethod
    def _collect_targets(profile):
        targets = []
        if profile.launcher_process:
            targets.append(profile.launcher_process)
        if profile.game_process:
            targets.append(profile.game_process)
        for name in (profile.extra_processes or "").split(";"):
            name = name.strip()
            if name:
                targets.append(name)
        return targets

    def _default_dir(self):
        """默认导出目录：上次成功导出的目录（仍存在），否则桌面。

        上次目录被删除/卸载（U 盘拔出、目录被清理）时静默回落，
        不留一个失效路径让用户下次打开就撞「导出目录不存在」。
        配置损坏（值不是字符串）同样回落，不炸。
        """
        last = Config.get(LAST_EXPORT_DIR_KEY, "")
        if isinstance(last, str) and last.strip() and os.path.isdir(last):
            return last
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        return desktop if os.path.isdir(desktop) else os.path.expanduser("~")

    # ────────────────────────── UI ──────────────────────────
    def _build_ui(self):
        content = self.content_layout

        # ── 页头：大标题 + 一句说明 ──
        self.set_heading(_("exp.title"), _("exp.subtitle"))
        # 测试与切语言都按这两个属性名取标签，不另起新名
        self._title_label = self.head_title
        self._subtitle_label = self.head_subtitle

        content.addWidget(self._build_env_card())
        content.addWidget(self._build_target_card())
        content.addWidget(self._build_mode_card())
        content.addWidget(self._build_action_card())
        content.addWidget(self._build_output_card())

        # ── 底部按钮（固定在滚动区外，内容再长也够得着） ──
        self.footer_layout.addStretch(1)

        self.btn_cancel = QPushButton(_("exp.cancel"))
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.clicked.connect(self.reject)
        self.footer_layout.addWidget(self.btn_cancel)

        self.btn_export = QPushButton(_("exp.export"))
        self.btn_export.setObjectName("PrimaryButton")
        self.btn_export.setMinimumWidth(110)
        self.btn_export.setDefault(True)
        self.btn_export.clicked.connect(self._on_export)
        self.footer_layout.addWidget(self.btn_export)

    # ── 卡片骨架：标题 + 一条淡分隔线，子内容统一缩进 ──
    def _new_card(self, title_key):
        card = CardFrame()
        card.setObjectName("Card")
        box = QVBoxLayout(card)
        box.setContentsMargins(18, 12, 18, 14)
        box.setSpacing(10)
        box.addWidget(self._section(title_key))

        rule = QFrame()
        rule.setObjectName("CardRule")
        rule.setFixedHeight(1)
        box.addWidget(rule)
        return card, box

    def _build_env_card(self):
        card, box = self._new_card("exp.sec_python")

        self.label_env = QLabel(_("exp.env_checking"))
        self.label_env.setWordWrap(True)
        box.addWidget(self.label_env)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.btn_install_python = QPushButton(_("exp.btn_install"))
        self.btn_install_python.setObjectName("DialogAction")
        self.btn_install_python.clicked.connect(self._on_install_python)
        row.addWidget(self.btn_install_python)
        row.addStretch(1)
        box.addLayout(row)

        self._env_hint = QLabel(_("exp.env_hint"))
        self._env_hint.setObjectName("HintText")
        self._env_hint.setWordWrap(True)
        box.addWidget(self._env_hint)

        # 环境检测：控件建好后立刻跑一次（只读，不装任何东西）
        self._check_python_env()
        return card

    def _build_target_card(self):
        card, box = self._new_card("exp.sec_target")

        top = QHBoxLayout()
        top.setSpacing(12)
        t_text = QVBoxLayout()
        t_text.setSpacing(3)

        self._target_title = QLabel(_("exp.target_title"))
        self._target_title.setObjectName("FieldLabel")
        t_text.addWidget(self._target_title)

        self.label_targets = QLabel(self._targets_text())
        self.label_targets.setObjectName("AdviceText")
        self.label_targets.setWordWrap(True)
        t_text.addWidget(self.label_targets)
        top.addLayout(t_text, 1)

        self.label_target_ok = QLabel("✓")
        self.label_target_ok.setFixedWidth(20)
        theme.tone(self.label_target_ok, "ok", 17, bold=True)
        top.addWidget(self.label_target_ok, 0, Qt.AlignRight)
        box.addLayout(top)

        # 目标与间隔是两件事，中间补一条淡线，别让人读成一整段
        rule = QFrame()
        rule.setObjectName("CardRule")
        rule.setFixedHeight(1)
        box.addWidget(rule)

        # ── 扫描间隔：一行放下「标签 + 数字 + 说明」 ──
        int_row = QHBoxLayout()
        int_row.setSpacing(10)
        self._interval_title = self._section("exp.sec_interval", "CardSubHeading")
        self._interval_title.setProperty("role", "inline")
        int_row.addWidget(self._interval_title)

        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(runner_export.INTERVAL_MIN,
                                    runner_export.INTERVAL_MAX)
        self.spin_interval.setSuffix(_("exp.interval_suffix"))
        self.spin_interval.setValue(self._default_interval())
        self.spin_interval.setFixedWidth(104)
        self.spin_interval.valueChanged.connect(lambda _v: self._refresh_state())
        int_row.addWidget(self.spin_interval)

        self._interval_hint = QLabel(_("exp.interval_hint"))
        self._interval_hint.setObjectName("HintText")
        self._interval_hint.setWordWrap(True)
        int_row.addWidget(self._interval_hint, 1)
        box.addLayout(int_row)
        return card

    def _build_mode_card(self):
        card, box = self._new_card("exp.sec_mode")

        radios = QVBoxLayout()
        radios.setContentsMargins(2, 0, 0, 0)
        radios.setSpacing(8)
        self.radio_once = QRadioButton(_("exp.mode_once"))
        self.radio_loop = QRadioButton(_("exp.mode_loop"))
        self.radio_tray = QRadioButton(_("exp.mode_tray"))
        self.radio_tray.setChecked(True)
        self.mode_group = QButtonGroup(self)
        for btn in (self.radio_once, self.radio_loop, self.radio_tray):
            btn.toggled.connect(lambda _c: self._refresh_state())
            self.mode_group.addButton(btn)
            radios.addWidget(btn)
        box.addLayout(radios)

        self._mode_hint = QLabel(_("exp.mode_hint"))
        self._mode_hint.setObjectName("HintText")
        self._mode_hint.setWordWrap(True)
        box.addWidget(self._mode_hint)

        # ── 日志：同卡内换段，中间一条淡线 ──
        rule = QFrame()
        rule.setObjectName("CardRule")
        rule.setFixedHeight(1)
        box.addWidget(rule)

        log_row = QHBoxLayout()
        log_row.setSpacing(10)
        self._log_title = self._section("exp.sec_log", "CardSubHeading")
        self._log_title.setProperty("role", "inline")
        log_row.addWidget(self._log_title)

        self.combo_log = QComboBox()
        self._fill_log_items()
        # 200 而不是 180：「Errors only (recommended)」在 12px 下会被截成
        # "Errors only (recommen"，用户看不出推荐的是哪一档
        self.combo_log.setFixedWidth(200)
        self.combo_log.currentIndexChanged.connect(lambda _i: self._refresh_state())
        log_row.addWidget(self.combo_log)

        self._log_hint = QLabel(_("exp.log_hint"))
        self._log_hint.setObjectName("HintText")
        self._log_hint.setWordWrap(True)
        log_row.addWidget(self._log_hint, 1)
        box.addLayout(log_row)
        return card

    def _build_action_card(self):
        card, box = self._new_card("exp.sec_actions")

        self.action_box = QFrame()
        self.action_box.setObjectName("CardInset")
        self.action_layout = QVBoxLayout(self.action_box)
        self.action_layout.setContentsMargins(12, 8, 12, 8)
        self.action_layout.setSpacing(5)
        box.addWidget(self.action_box)

        # ICC 动作诚实提示（含 icc 动作时才显示）
        self.label_icc_notice = QLabel(_("exp.icc_notice"))
        self.label_icc_notice.setObjectName("HintText")
        self.label_icc_notice.setWordWrap(True)
        theme.tone(self.label_icc_notice, "warn", 12)
        self.label_icc_notice.hide()
        box.addWidget(self.label_icc_notice)
        return card

    def _build_output_card(self):
        card, box = self._new_card("exp.sec_output")

        out_row = QHBoxLayout()
        out_row.setSpacing(10)
        self.edit_dir = QLineEdit(self._default_dir())
        self.edit_dir.textChanged.connect(self._refresh_state)
        out_row.addWidget(self.edit_dir, 1)

        self.btn_browse = QPushButton(_("exp.browse"))
        self.btn_browse.setObjectName("DialogAction")
        self.btn_browse.setMinimumWidth(84)
        self.btn_browse.clicked.connect(self._on_browse)
        out_row.addWidget(self.btn_browse)
        box.addLayout(out_row)

        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        self.edit_name = QLineEdit(self._default_name())
        self.edit_name.setPlaceholderText(_("exp.name_placeholder"))
        self.edit_name.textChanged.connect(self._refresh_state)
        name_row.addWidget(self.edit_name, 1)

        suffix = QLabel(".bat")
        suffix.setObjectName("FieldSuffix")
        suffix.setFixedWidth(30)
        name_row.addWidget(suffix)
        box.addLayout(name_row)

        # ── 复用目录警告（检测到已有一套导出文件时才显示） ──
        self.label_reuse_notice = QLabel("")
        self.label_reuse_notice.setObjectName("HintText")
        self.label_reuse_notice.setWordWrap(True)
        theme.tone(self.label_reuse_notice, "warn", 12)
        self.label_reuse_notice.hide()
        box.addWidget(self.label_reuse_notice)

        self.label_summary = QLabel("")
        self.label_summary.setObjectName("HintText")
        self.label_summary.setWordWrap(True)
        box.addWidget(self.label_summary)

        self.label_error = QLabel("")
        self.label_error.setWordWrap(True)
        theme.tone(self.label_error, "danger", 12)
        self.label_error.hide()
        box.addWidget(self.label_error)
        return card

    def _section(self, key, kind="CardHeading"):
        """小节标题：传 i18n key，标签引用记下来供 _retranslate 重翻。

        kind="CardHeading" 是卡片标题，"CardSubHeading" 是卡片内的二级分组
        （扫描间隔 / 日志），比卡片标题低一级，避免一张卡里两级标题同字号。
        """
        label = QLabel(_(key))
        label.setObjectName(kind)
        self._section_labels.append((label, key))
        return label


    def _targets_text(self):
        return _("exp.target_sep").join(self.targets) or _("exp.targets_none")

    def _fill_log_items(self):
        """（重新）填日志级别下拉，尽量保留当前选择。"""
        current = self.combo_log.currentData() if self.combo_log.count() else None
        if current is None:
            current = "error"
        self.combo_log.blockSignals(True)
        self.combo_log.clear()
        for key, value in (("exp.log_error", "error"),
                           ("exp.log_full", "full"),
                           ("exp.log_off", "off")):
            self.combo_log.addItem(_(key), value)
        idx = self.combo_log.findData(current)
        if idx >= 0:
            self.combo_log.setCurrentIndex(idx)
        self.combo_log.blockSignals(False)

    # ──────────────────── 语言切换 ────────────────────
    def _on_language_changed(self, code=None):
        self._retranslate()

    def _retranslate(self):
        """重翻向导静态文案（只改文字，不落盘、不动用户已填内容）。"""
        self.setWindowTitle(_("exp.title"))
        self.title_bar.set_title(_("app.title"))
        self._title_label.setText(_("exp.title"))
        self._subtitle_label.setText(_("exp.subtitle"))
        for label, key in self._section_labels:
            label.setText(_(key))
        self._env_hint.setText(_("exp.env_hint"))
        self._update_env_labels()
        self._target_title.setText(_("exp.target_title"))
        self.label_targets.setText(self._targets_text())
        self.spin_interval.setSuffix(_("exp.interval_suffix"))
        self._interval_hint.setText(_("exp.interval_hint"))
        self.radio_once.setText(_("exp.mode_once"))
        self.radio_loop.setText(_("exp.mode_loop"))
        self.radio_tray.setText(_("exp.mode_tray"))
        self._mode_hint.setText(_("exp.mode_hint"))
        self._fill_log_items()                 # 保留已选日志级别（currentData）
        self._log_hint.setText(_("exp.log_hint"))
        self.label_icc_notice.setText(_("exp.icc_notice"))
        self.btn_browse.setText(_("exp.browse"))
        self.edit_name.setPlaceholderText(_("exp.name_placeholder"))
        self.btn_cancel.setText(_("exp.cancel"))
        self.btn_export.setText(_("exp.export"))
        # 动作预览行 / 条件摘要 / 错误与复用提示都在 _refresh_state 里生成，
        # 重跑一遍即可整体换语言（保留用户已填目录/文件名/间隔/模式）
        self._refresh_state()

    def _update_env_labels(self):
        """按已检测到的 Python 状态刷新环境提示（不重新探测，供语言切换复用）。"""
        if self.python_version:
            self.label_env.setText(
                tr("exp.env_found", version=self.python_version,
                   exe=self.python_exe)
            )
            theme.tone(self.label_env, "ok", 12)
            self.btn_install_python.setText(_("exp.btn_reinstall"))
        else:
            self.label_env.setText(_("exp.env_missing"))
            theme.tone(self.label_env, "danger", 12)
            self.btn_install_python.setText(_("exp.btn_install"))

    def _default_interval(self):
        try:
            value = int(Config.get("check_interval", 5))
        except Exception:
            value = 5
        return max(runner_export.INTERVAL_MIN,
                   min(runner_export.INTERVAL_MAX, value))

    def _default_name(self):
        return runner_export.sanitize_base_name(
            f"{self.profile.name}{_('exp.default_name_suffix')}")

    def _on_browse(self):
        # 起始目录：当前填写的是有效目录就直接用它；用户手打了
        # 失效路径时回落默认（上次导出目录/桌面），不让 QFileDialog
        # 落到不可预期的位置。
        current = self.edit_dir.text().strip()
        start = current if os.path.isdir(current) else self._default_dir()
        path = QFileDialog.getExistingDirectory(self, _("exp.choose_dir"), start)
        if path:
            self.edit_dir.setText(path)

    # ──────────────────── Python 环境依赖 ────────────────────
    def _check_python_env(self):
        """检测本机是否已安装 Python，并更新提示与按钮文案。"""
        version, exe = self._detect_python()
        self.python_version = version
        self.python_exe = exe
        self._update_env_labels()

    def _detect_python(self):
        """返回 (版本号, 可执行路径) 或 (None, None)。"""
        # 1. py 启动器
        py = shutil.which("py")
        if py:
            ver = self._probe_version([py, "--version"])
            if ver:
                return ver, py
        # 2. python 命令
        py_exe = shutil.which("python")
        if py_exe:
            ver = self._probe_version([py_exe, "--version"])
            if ver:
                return ver, py_exe
        # 3. 常见安装路径（含高版本优先）
        patterns = [
            os.path.expanduser(r"~\AppData\Local\Programs\Python\Python3*\python.exe"),
            r"C:\Program Files\Python3*\python.exe",
            r"C:\Program Files (x86)\Python3*\python.exe",
        ]
        found = []
        for pat in patterns:
            found.extend(glob.glob(pat))
        for p in sorted(found, reverse=True):
            if os.path.isfile(p):
                ver = self._probe_version([p, "--version"])
                if ver:
                    return ver, p
        return None, None

    @staticmethod
    def _probe_version(cmd):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5,
                                 creationflags=0)
            m = re.search(r"Python (\d+\.\d+\.\d+)", out.stdout + out.stderr)
            return m.group(1) if m else None
        except Exception:
            return None

    def _on_install_python(self):
        """一键下载最新版 Python 安装包并启动官方安装程序。"""
        url = self._latest_windows_installer_url()
        if not url:
            QDesktopServices.openUrl(QUrl("https://www.python.org/downloads/windows/"))
            notify_info(
                 _("exp.open_page_title"), _("exp.open_page_body")
            )
            return

        try:
            fd, tmp = tempfile.mkstemp(suffix=".exe", prefix="python-install-")
            os.close(fd)
            self._download_with_progress(url, tmp)
            if not os.path.getsize(tmp):
                raise RuntimeError(_("exp.empty_download"))
        except Exception as e:  # noqa: BLE001
            notify_warn(
                 _("exp.download_failed_title"),
                tr("exp.download_failed_body", error=e)
            )
            return

        try:
            os.startfile(tmp)  # 启动官方安装程序（图形界面，由用户完成安装）
            notify_info(
                 _("exp.install_started_title"), _("exp.install_started_body")
            )
        except Exception as e:  # noqa: BLE001
            notify_warn(
                 _("exp.install_failed_title"),
                tr("exp.install_failed_body", error=e, path=tmp)
            )

    @staticmethod
    def _fetch_json(url, retries=2):
        last = None
        for _attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "DongyuTool"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except Exception as e:  # noqa: BLE001
                last = e
        return None

    @classmethod
    def _latest_windows_installer_url(cls):
        """从 python.org 官方 API 获取最新稳定版 Windows 64 位安装包地址。

        失败时返回 None（调用方会退化为打开官方下载页）。
        """
        releases = cls._fetch_json("https://www.python.org/api/v2/downloads/release/")
        if not isinstance(releases, list):
            return None

        # 选最新的稳定 3.x 正式版（is_latest 不可靠，按版本号取最大）
        best = None
        best_ver = None
        for rel in releases:
            v = str(rel.get("version", ""))
            if not re.match(r"^3\.\d+\.\d+$", v):
                continue
            if rel.get("pre_release") or not rel.get("is_published"):
                continue
            try:
                t = tuple(int(x) for x in v.split("."))
            except Exception:
                continue
            if best_ver is None or t > best_ver:
                best_ver = t
                best = rel
        if not best:
            return None

        # 需要再取一次发布详情才能拿到 files
        uri = best.get("resource_uri", "")
        if not uri.startswith("http"):
            uri = "https://www.python.org" + uri
        detail = cls._fetch_json(uri)
        if not isinstance(detail, dict):
            return None

        for f in (detail.get("files") or []):
            name = (f.get("name") or "").lower()
            if f.get("os") == "windows" and name.endswith(".exe") and "amd64" in name:
                return f.get("url")
        return None

    def _download_with_progress(self, url, dest):
        """带进度对话框下载文件（模态，可取消）。"""
        from PySide6.QtWidgets import QProgressDialog

        prog = QProgressDialog(_("exp.downloading"), _("exp.cancel"), 0, 100, self)
        prog.setWindowTitle(_("exp.download_title"))
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.show()

        def reporthook(block_num, bs, total):
            if prog.wasCanceled():
                raise InterruptedError(_("exp.download_cancelled"))
            if total and total > 0:
                prog.setValue(min(int(block_num * bs * 100 / total), 100))
            QApplication.processEvents()

        try:
            urllib.request.urlretrieve(url, dest, reporthook)
        finally:
            prog.close()

    # ────────────────────────── 状态 ──────────────────────────
    def current_mode(self):
        if self.radio_once.isChecked():
            return runner_export.MODE_ONCE
        if self.radio_loop.isChecked():
            return runner_export.MODE_LOOP
        return runner_export.MODE_TRAY

    def _refresh_state(self):
        blocked = action_impl.runner_unsupported(self.actions)

        # ICC 动作诚实提示：含 icc 动作才显示（旧 on/off 会被下面拦下，
        # 提示与错误各司其职，不重复啰嗦）
        has_icc = any(
            isinstance(a, dict) and a.get("type") == "icc" for a in self.actions
        )
        self.label_icc_notice.setVisible(has_icc)

        # 动作预览
        while self.action_layout.count():
            item = self.action_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if not self.actions:
            empty = QLabel(_("exp.no_actions_row"))
            theme.tone(empty, "warn", 12)
            self.action_layout.addWidget(empty)
        else:
            for i, action in enumerate(self.actions, 1):
                action_type = action.get("type", "")
                cap = action_impl.ACTION_CAPABILITIES.get(action_type)
                supported = bool(cap and cap["runner"])
                mark = "✓" if supported else "✗"
                color = "ok" if supported else "danger"
                name = get_action_name(action_type)
                param = get_action_display_param(action)
                row = QLabel(f"{mark}  {i}. {name}    {param}")
                theme.tone(row, color, 12)
                if action_type == "icc":
                    row.setToolTip(_("exp.icc_tooltip"))
                elif not supported:
                    row.setToolTip(cap["reason"] if cap else _("exp.unknown_action"))
                self.action_layout.addWidget(row)

        # 条件说明
        condition_text = (_("exp.cond_start") if self.condition == "start"
                          else _("exp.cond_close"))
        mode = self.current_mode()
        self.label_summary.setText(
            tr(
                "exp.summary",
                condition=condition_text,
                mode=runner_export.MODE_TEXT[mode],
                content=runner_export.bundle_summary(
                    mode, self.combo_log.currentData()),
            )
        )

        # 错误收集
        errors = []
        if self.profile.trigger_mode == "manual":
            errors.append(_("exp.err_manual"))
        if not self.targets:
            errors.append(_("exp.err_no_target"))
        errors.extend(
            tr("exp.err_action_blocked",
               name=get_action_name(b["type"]), reason=b["reason"])
            for b in blocked
        )
        # 旧 on/off 参数的 icc 动作：UI 侧提前拦截（与 runner_export
        # .validate_settings 同源），不让用户点完导出才在 build_bundle 报错
        if runner_export.legacy_icc_actions(self.actions):
            errors.append(runner_export.ICC_LEGACY_PARAM_ERROR)
        if not self.actions:
            errors.append(_("exp.err_no_actions"))

        name = self.edit_name.text().strip()
        if not name:
            errors.append(_("exp.err_no_name"))
        dir_text = self.edit_dir.text().strip()
        if not dir_text or not os.path.isdir(dir_text):
            errors.append(_("exp.err_dir_missing"))

        # 复用已存在 bundle 的目录（第 36 轮）：允许替换，但不是错误——
        # 显著告知将覆盖/清理的内容；监控正在运行则拦住并指路 /stop。
        self._reuse_stale = []
        self.label_reuse_notice.hide()
        if dir_text and os.path.isdir(dir_text):
            if runner_export.bundle_running(dir_text):
                errors.append(runner_export.RUNNING_BUNDLE_ERROR)
            elif runner_export.has_existing_bundle(dir_text):
                self._reuse_stale = runner_export.stale_bundle_files(dir_text)
                lines = [
                    _("exp.reuse_head"),
                    _("exp.reuse_overwrite"),
                ]
                if self._reuse_stale:
                    lines.append(_("exp.reuse_clean_header"))
                    lines.extend("  · " + os.path.relpath(p, dir_text)
                                 for p in self._reuse_stale)
                lines.append(_("exp.reuse_confirm_later"))
                self.label_reuse_notice.setText("\n".join(lines))
                self.label_reuse_notice.show()

        if errors:
            self.label_error.setText("· " + "\n· ".join(errors))
            self.label_error.show()
        else:
            self.label_error.hide()

        self.label_target_ok.setText("✓" if self.targets else "!")
        theme.tone(self.label_target_ok, "ok" if self.targets else "danger", 17, bold=True)
        self.btn_export.setEnabled(not errors)
        return errors

    # ────────────────────────── 导出 ──────────────────────────
    def _remember_export_dir(self, out_dir):
        """记住上次成功导出的目录，下次打开向导直接定位过去。

        只是便利记忆，不是导出动作的一部分：Config.save 内部已有
        失败日志，这里不再重复打扰用户；记忆丢了最坏退回桌面。
        """
        Config.set(LAST_EXPORT_DIR_KEY, out_dir)
        Config.save()

    def _on_export(self):
        if self._refresh_state():
            return

        mode = self.current_mode()
        rule = runner_export.build_rule(
            name=self.profile.name,
            targets=self.targets,
            condition=self.condition,
            actions=self.actions,
            interval=self.spin_interval.value(),
            mode=mode,
            log_level=self.combo_log.currentData(),
        )
        base_name = runner_export.sanitize_base_name(self.edit_name.text())
        out_dir = self.edit_dir.text().strip()

        # 复用目录替换（第 36 轮）：列出将覆盖/清理的内容，拿到用户
        # 明确确认才继续；服务层默认也会拒绝静默覆写，双保险。
        replace_existing = False
        if runner_export.has_existing_bundle(out_dir):
            lines = [
                _("exp.confirm_body_head"),
                "",
                _("exp.confirm_overwrite_line"),
            ]
            if self._reuse_stale:
                lines.append(_("exp.confirm_clean_header"))
                lines.extend("    " + os.path.relpath(p, out_dir)
                             for p in self._reuse_stale)
            lines.append("")
            lines.append(_("exp.confirm_ask"))
            if not ConfirmDialog.ask(
                self, _("exp.confirm_title"), "\n".join(lines),
                ok_text=_("common.replace"),
                cancel_text=_("common.cancel"),
                danger=True,
            ):
                return
            replace_existing = True

        result = runner_export.build_bundle(
            out_dir, rule, base_name=base_name,
            replace_existing=replace_existing,
        )
        if not result["ok"]:
            notify_warn( _("exp.fail_title"), "\n".join(result["errors"]))
            return

        self.exported = result
        self._remember_export_dir(out_dir)
        icc_note = (
            _("exp.done_icc_note")
            if any(isinstance(a, dict) and a.get("type") == "icc"
                   for a in self.actions) else ""
        )
        cleaned_note = ""
        cleaned = result.get("cleaned") or []
        if cleaned:
            cleaned_note = tr(
                "exp.done_cleaned",
                list="\n".join("  " + os.path.relpath(p, out_dir) for p in cleaned),
            )
        notify_info(
            
            _("exp.done_title"),
            tr(
                "exp.done_body",
                files="\n".join(os.path.basename(p) for p in result["files"]),
                dir=out_dir,
                name=base_name,
            ) + icc_note + cleaned_note,
        )
        self.accept()
