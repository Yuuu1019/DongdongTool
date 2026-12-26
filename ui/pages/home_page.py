# -*- coding: utf-8 -*-
"""Home page — the Lumina command deck.

Top: the editorial hero card (date / profile / two colour tiles), without any
monitor CTA. Below: six live system-information cards for this PC. Everything
is read-only (no registry / power / service changes).
"""
import getpass
import os
import platform
import re
import shutil
import time
from datetime import datetime

import psutil
from PySide6.QtCore import Qt, QTimer, QRectF, QSize
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QSizePolicy,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QGuiApplication

from core.config import Config
from core.i18n import _, register_listener
from core.profile import ProfileManager
from ui import theme
from ui.frost import CardFrame
from ui.home_hero import HomeHero
from ui.nav_bar import paint_nav_icon
from ui.page_shell import PageShell
from ui.widgets import ElidedLabel


def _fmt_gb(num_bytes):
    return "%.1f GB" % (float(num_bytes) / (1024.0 ** 3))


def _cpu_name():
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            name, _kind = winreg.QueryValueEx(key, "ProcessorNameString")
            text = str(name).strip()
            if text:
                text = re.sub(r"^\s*\d+(?:st|nd|rd|th)\s+Gen\s+", "", text, flags=re.I)
                return (text.replace("(R)", "").replace("(TM)", "")
                        .replace("CPU", "").replace("Processor", "")
                        .replace("  ", " ").strip())
    except Exception:  # noqa: BLE001 - read-only hint, never block the page
        pass
    return (platform.processor() or "未知处理器").strip()


def _short_cpu_name(name):
    text = str(name or "").strip()
    for prefix, repl in (("Intel Core ", "Core "), ("AMD Ryzen ", "Ryzen "),
                         ("Intel ", ""), ("AMD ", "")):
        if text.lower().startswith(prefix.lower()):
            return repl + text[len(prefix):]
    return text


def _os_text():
    sysname = platform.system() or "Windows"
    release = platform.release() or ""
    version = platform.version() or ""
    try:
        build = int(version.split(".")[-1])
    except Exception:  # noqa: BLE001
        build = 0
    if sysname == "Windows":
        name = "Windows 11" if build >= 22000 else ("Windows 10" if build else "Windows")
    else:
        name = ("%s %s" % (sysname, release)).strip()
    arch = platform.machine() or ""
    arch_text = "64 位" if arch.lower() in ("amd64", "x86_64", "arm64", "aarch64") else arch
    return name, arch_text


def _format_uptime(seconds):
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%d 天 %d 小时" % (days, hours) if hours else "%d 天" % days
    if hours:
        return "%d 小时 %d 分钟" % (hours, minutes)
    return "%d 分钟" % minutes


_VIRTUAL_GPU_WORDS = ("virtual", "basic display", "remote", "parsec", "citrix",
                      "vmware", "virtualbox")


def _short_gpu_name(name):
    text = str(name or "").strip()
    text = text.replace("(R)", "").replace("(TM)", "").replace("  ", " ")
    for prefix in ("NVIDIA GeForce ", "AMD Radeon ", "Intel "):
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix):]
            break
    low = text.lower()
    for suffix in (" laptop gpu", " laptop", " mobile gpu", " mobile", " gpu"):
        if low.endswith(suffix):
            text = text[:-len(suffix)]
            low = text.lower()
            break
    return text.strip() or "显卡"


def _gpu_info():
    """Read-only GPU list from the display-class registry key.

    Returns the primary discrete adapter first, its VRAM when the driver
    publishes it, and the remaining adapters for a compact secondary line.
    """
    adapters = []
    seen = set()
    try:
        import winreg
        path = (r"SYSTEM\CurrentControlSet\Control\Class"
                r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as root:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, sub) as sk:
                        vals = {}
                        for vk in ("DriverDesc", "DriverVersion",
                                   "HardwareInformation.qwMemorySize"):
                            try:
                                vals[vk] = winreg.QueryValueEx(sk, vk)[0]
                            except OSError:
                                pass
                except OSError:
                    continue
                name = str(vals.get("DriverDesc") or "").strip()
                if not name or any(w in name.lower() for w in _VIRTUAL_GPU_WORDS):
                    continue
                if name.lower() in seen:
                    continue
                seen.add(name.lower())
                try:
                    vram = float(vals.get("HardwareInformation.qwMemorySize") or 0)
                except Exception:  # noqa: BLE001
                    vram = 0.0
                adapters.append({
                    "name": name,
                    "driver": str(vals.get("DriverVersion") or "").strip(),
                    "vram_gb": (vram / (1024.0 ** 3)) if vram > 0 else None,
                })
    except Exception:  # noqa: BLE001
        pass

    def _rank(a):
        n = a["name"].lower()
        if any(k in n for k in ("nvidia", "geforce", "rtx", "gtx", "radeon", "rx ", "arc ")):
            return 0
        if "intel" in n:
            return 1
        return 2

    adapters.sort(key=_rank)
    if not adapters:
        return {"short": "未检测到显卡", "full": "", "vram_gb": None,
                "driver": "", "others": [], "tag": "—"}
    primary = adapters[0]
    others = adapters[1:]
    n = primary["name"].lower()
    if len(adapters) > 1:
        tag = "双显卡"
    elif any(k in n for k in ("nvidia", "geforce", "rtx", "gtx", "radeon", "rx ", "arc ")):
        tag = "独显"
    elif "intel" in n:
        tag = "核显"
    else:
        tag = "显卡"
    return {
        "short": _short_gpu_name(primary["name"]),
        "full": primary["name"],
        "vram_gb": primary["vram_gb"],
        "driver": primary["driver"],
        "others": [a["name"] for a in others],
        "tag": tag,
    }


class _InfoBadge(QWidget):
    """Small theme-aware vector badge for a system info card."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(30, 30)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            bg = QColor(theme.ACCENT_SOFT)
            bg.setAlpha(190 if theme.is_dark() else 155)
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(0.5, 0.5, 29.0, 29.0), 9.0, 9.0)
            edge = QColor(theme.ACCENT_LINE)
            edge.setAlpha(140)
            p.setPen(edge)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(0.5, 0.5, 29.0, 29.0), 9.0, 9.0)
            paint_nav_icon(p, self._kind, QRectF(7.0, 7.0, 16.0, 16.0),
                           QColor(theme.ACCENT_TEXT))
        finally:
            p.end()


class UsageBar(QWidget):
    """Thin rounded usage bar; value is 0..100."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = 0.0
        self.setFixedHeight(5)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, value):
        value = max(0.0, min(100.0, float(value or 0.0)))
        if abs(value - self._value) > 0.05:
            self._value = value
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            w, h = float(self.width()), float(self.height())
            track = QPainterPath()
            track.addRoundedRect(QRectF(0, 1, w, h - 2), (h - 2) / 2.0, (h - 2) / 2.0)
            p.fillPath(track, QColor(theme.BG_INPUT))
            ww = max(0.0, w * self._value / 100.0)
            if ww > 0.5:
                fill = QPainterPath()
                fill.addRoundedRect(QRectF(0, 1, ww, h - 2), (h - 2) / 2.0, (h - 2) / 2.0)
                p.fillPath(fill, QColor(theme.ACCENT))
        finally:
            p.end()


class InfoCard(CardFrame):
    """Theme-aware system info card: badge, title, tag, value, bar, meta."""

    def __init__(self, title_key, glyph, parent=None):
        super().__init__(parent, panel_kind="card")
        self.setObjectName("InfoCard")
        self.setMinimumWidth(190)
        self.setFixedHeight(128)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.title_key = title_key

        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(4)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 2)
        head.setSpacing(8)
        head.addWidget(_InfoBadge(glyph, self), 0, Qt.AlignVCenter)
        self._title = QLabel(_(title_key))
        self._title.setObjectName("InfoCardTitle")
        head.addWidget(self._title)
        head.addStretch(1)
        self._tag = QLabel("")
        self._tag.setObjectName("InfoTag")
        self._tag.setAlignment(Qt.AlignCenter)
        self._tag.hide()
        head.addWidget(self._tag, 0, Qt.AlignVCenter)
        v.addLayout(head)

        self._value = ElidedLabel("—", self)
        self._value.setObjectName("InfoValue")
        v.addWidget(self._value)

        self._sub = ElidedLabel("", self)
        self._sub.setObjectName("InfoSub")
        v.addWidget(self._sub)

        self._bar = UsageBar(self)
        self._bar.hide()
        v.addWidget(self._bar)

        self._meta = ElidedLabel("", self)
        self._meta.setObjectName("InfoMeta")
        v.addWidget(self._meta)

    def set_data(self, value, sub="", pct=None, meta="", tag="", tip=None):
        self._value.setText(str(value))
        if tip:
            self._value.setToolTip(str(tip))
        self._sub.setText(str(sub))
        self._meta.setText(str(meta))
        if pct is None:
            self._bar.hide()
        else:
            self._bar.set_value(pct)
            self._bar.show()
        if tag:
            self._tag.setText(str(tag))
            self._tag.show()
        else:
            self._tag.hide()

    def retranslate(self):
        self._title.setText(_(self.title_key))


class HomePage(QWidget):
    """Lumina home: hero card + live read-only system information cards."""

    def __init__(self):
        super().__init__()
        self._cols = 0
        self._cpu_model = _cpu_name()
        self._os_name, self._arch = _os_text()
        self._gpu = _gpu_info()
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self.refresh)
        # prime psutil's delta-based CPU counter, then compute once
        try:
            psutil.cpu_percent(interval=None)
        except Exception:  # noqa: BLE001
            pass
        self._sync_profile()
        self.refresh()
        register_listener(self._retranslate)

    def _build_ui(self):
        shell = PageShell(self)
        self.shell = shell
        shell.add_header(_("home.title"), _("home.subtitle"))
        self._title_label = shell.title_label
        self._subtitle_label = shell.subtitle_label

        self.hero = HomeHero(self)
        shell.layout.addWidget(self.hero)

        sec = QHBoxLayout()
        sec.setContentsMargins(2, 0, 2, 0)
        sec.setSpacing(8)
        self._section_title = QLabel(_("home.section.device"))
        self._section_title.setObjectName("HomeSectionTitle")
        sec.addWidget(self._section_title)
        sec.addStretch(1)
        self._section_note = QLabel(_("home.section.refresh"))
        self._section_note.setObjectName("HomeSectionNote")
        sec.addWidget(self._section_note)
        shell.layout.addLayout(sec)

        self._grid_host = QWidget()
        self._grid_host.setObjectName("HomeInfoGrid")
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(12)
        self._grid.setAlignment(Qt.AlignTop)
        self.cards = [
            InfoCard("home.info.os", "grid", self),
            InfoCard("home.info.cpu", "bolt", self),
            InfoCard("home.info.gpu", "contrast", self),
            InfoCard("home.info.memory", "activity", self),
            InfoCard("home.info.disk", "doc", self),
            InfoCard("home.info.display", "info", self),
        ]
        shell.layout.addWidget(self._grid_host)
        shell.layout.addStretch(1)
        self._apply_cols(4)

    def _apply_cols(self, cols):
        if cols == self._cols:
            return
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        for column in range(4):
            self._grid.setColumnStretch(column, 0)
        if cols == 4:
            # 首行 4 张：系统 / CPU / 显卡 / 内存；次行 2 张各跨两列：存储 / 显示
            for idx, card in enumerate(self.cards[:4]):
                self._grid.addWidget(card, 0, idx, 1, 1)
            for j, card in enumerate(self.cards[4:]):
                self._grid.addWidget(card, 1, j * 2, 1, 2)
            for column in range(4):
                self._grid.setColumnStretch(column, 1)
        else:
            for idx, card in enumerate(self.cards):
                self._grid.addWidget(card, idx // 2, idx % 2, 1, 1)
            for column in range(2):
                self._grid.setColumnStretch(column, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_cols(4 if self.width() >= 840 else 2)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()
        self._sync_profile()
        self.refresh()

    def hideEvent(self, event):
        # 离开首页就停表：隐藏期间不做 CPU/内存/磁盘采样
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().hideEvent(event)

    def _sync_profile(self):
        try:
            profile = ProfileManager.get_current()
            self.hero.set_profile(profile.name if profile else "")
        except Exception:  # noqa: BLE001
            self.hero.set_profile("")

    def refresh(self):
        try:
            vm = psutil.virtual_memory()
            cpu_pct = float(psutil.cpu_percent(interval=None))
            logical = psutil.cpu_count(logical=True) or os.cpu_count() or 0
            physical = psutil.cpu_count(logical=False) or 0
            cores = ("%d 核 · %d 线程" % (physical, logical)) if physical and logical and physical != logical else ("%d 线程" % logical)

            drive = (os.environ.get("SystemDrive", "C:") or "C:").rstrip("\\/") + "\\"
            du = shutil.disk_usage(drive)
            du_used = du.total - du.free
            du_pct = (100.0 * du_used / du.total) if du.total else 0.0

            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                dpr = float(screen.devicePixelRatio() or 1.0)
                geo = screen.geometry()
                res_w = int(round(geo.width() * dpr))
                res_h = int(round(geo.height() * dpr))
                try:
                    hz = float(screen.refreshRate() or 0.0)
                except Exception:  # noqa: BLE001
                    hz = 0.0
                display_val = "%d × %d" % (res_w, res_h)
                display_sub = "主显示器 · %.0f%% 缩放" % (dpr * 100.0)
                display_meta = ("刷新率 %.0f Hz" % hz) if hz > 0 else "主显示器"
            else:
                display_val, display_sub, display_meta = "—", "主显示器", ""

            user = getpass.getuser()
            node = platform.node() or socket_hostname()
            self.cards[0].set_data(
                "%s · %s" % (self._os_name, self._arch),
                "%s · 用户 %s" % (node, user), None,
                "系统版本 %s" % (platform.version() or "—"), "在线",
            )
            self.cards[1].set_data(
                _short_cpu_name(self._cpu_model), cores, cpu_pct,
                "实时占用 · 每 3 秒刷新", "%.0f%%" % cpu_pct, self._cpu_model,
            )
            gpu = self._gpu
            if gpu.get("others"):
                gpu_meta = "另有 " + " / ".join(_short_gpu_name(x) for x in gpu["others"])
            elif gpu.get("driver"):
                gpu_meta = "驱动 " + gpu["driver"]
            else:
                gpu_meta = gpu.get("full") or "显卡适配器"
            gpu_sub = ("显存 %.1f GB" % gpu["vram_gb"]) if gpu.get("vram_gb") else "图形显示适配器"
            self.cards[2].set_data(
                gpu.get("short") or "未检测到显卡", gpu_sub, None,
                gpu_meta, gpu.get("tag") or "—", gpu.get("full") or "",
            )
            self.cards[3].set_data(
                "%s / %s" % (_fmt_gb(vm.used), _fmt_gb(vm.total)),
                "可用 %s" % _fmt_gb(vm.available), vm.percent,
                "物理内存使用率", "%.0f%%" % vm.percent,
            )
            self.cards[4].set_data(
                "%s / %s" % (_fmt_gb(du_used), _fmt_gb(du.total)),
                "%s 可用 %s" % (drive.rstrip("\\/"), _fmt_gb(du.free)), du_pct,
                "系统盘使用率", "%.0f%%" % du_pct,
            )
            self.cards[5].set_data(
                display_val, display_sub, None, display_meta, "主屏",
            )
        except Exception:  # noqa: BLE001 - info cards must never crash the app
            pass

    def _retranslate(self):
        if getattr(self, "_title_label", None) is not None:
            self._title_label.setText(_("home.title"))
        if getattr(self, "_subtitle_label", None) is not None:
            self._subtitle_label.setText(_("home.subtitle"))
        self.hero.retranslate()
        self._section_title.setText(_("home.section.device"))
        self._section_note.setText(_("home.section.refresh"))
        for card in self.cards:
            card.retranslate()
        self.refresh()

    def shutdown(self):
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass


def socket_hostname():
    try:
        import socket
        return socket.gethostname()
    except Exception:  # noqa: BLE001
        return "此电脑"
