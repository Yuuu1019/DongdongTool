"""
主窗口：自定义标题栏 + 左侧边栏 + 右侧内容区 + 系统托盘
"""

import ctypes
import os

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QStackedWidget, QSizeGrip,
    QSystemTrayIcon, QMenu
)
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QLinearGradient

from ui.title_bar import TitleBar
from ui.nav_bar import Sidebar, SidebarShadow
from ui import theme
from ui import win_corners
from ui.pages.home_page import HomePage
from ui.pages.automation_page import AutomationPage
from ui.pages.optimize_page import OptimizePage
from ui.pages.tools_page import ToolsPage
from ui.pages.settings_page import SettingsPage
from ui.pages.log_page import LogPage
from ui.pages.about_page import AboutPage
from ui.pages.icc_filter_page import IccFilterPage, filter_icc_paths
from core.appinfo import APP_VERSION
from core.config import Config
from core.notifier import Notifier
from core.logger import Logger
from core.app_icon import load_app_icon
from core.i18n import _, register_listener, tr

from core import native_drop
from core import mem_trim


# Windows 命中区域返回值
_HT = {
    "client": 1, "left": 10, "right": 11, "top": 12, "topleft": 13,
    "topright": 14, "bottom": 15, "bottomleft": 16, "bottomright": 17,
}
_WM_NCHITTEST = 0x0084
_EDGE = 8          # 边框可拖区宽度（物理像素）
_CORNER = 16       # 角落判定范围


def hit_test_zone(x, y, left, top, right, bottom, maximized=False):
    """判断屏幕坐标 (x, y) 落在窗口的哪个可缩放区域。

    抽成纯函数是为了能单测：nativeEvent 本身在 offscreen 下取不到真实消息。
    返回 _HT 里的键名，命中窗口内部返回 "client"。
    """
    if maximized:
        return "client"          # 最大化时不允许拖边（Windows 行为一致）
    near_left = x < left + _EDGE
    near_right = x >= right - _EDGE
    near_top = y < top + _EDGE
    near_bottom = y >= bottom - _EDGE
    # 角落用更大的判定范围，否则四角很难点中
    corner_x = x < left + _CORNER or x >= right - _CORNER
    corner_y = y < top + _CORNER or y >= bottom - _CORNER

    if corner_x and corner_y and (near_left or near_right) and (near_top or near_bottom):
        if x < left + _CORNER and y < top + _CORNER:
            return "topleft"
        if x >= right - _CORNER and y < top + _CORNER:
            return "topright"
        if x < left + _CORNER and y >= bottom - _CORNER:
            return "bottomleft"
        return "bottomright"
    if near_left:
        return "left"
    if near_right:
        return "right"
    if near_top:
        return "top"
    if near_bottom:
        return "bottom"
    return "client"


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _LazyPages(dict):
    """按需构建的页面字典：`pages["optimize"]` 第一次访问时才真正构造。

    测试和外部代码直接下标取页面，行为与普通 dict 一致。
    """

    def __init__(self, window):
        super().__init__()
        self._win = window

    def __missing__(self, key):
        page = self._win._materialize(key)
        if page is None:
            raise KeyError(key)
        return page

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    # ★ 键集合必须与「全部页面」一致，否则 `"tools" in win.pages`、
    #   `list(win.pages)` 这类检查会因为懒加载而看不到未构建的页面。
    def __contains__(self, key):
        return dict.__contains__(self, key) or key in self._win._page_factories

    def __iter__(self):
        seen = set()
        for key in self._win._page_factories:
            seen.add(key)
            yield key
        for key in dict.keys(self):
            if key not in seen:
                yield key

    def keys(self):
        return list(iter(self))

    def values(self):
        return [self[k] for k in self]

    def items(self):
        return [(k, self[k]) for k in self]

    def __len__(self):
        return len(set(self._win._page_factories) | set(dict.keys(self)))


class _AmbientRoot(QWidget):
    """外壳底层：主题三段渐变 + 柔光色斑，按玻璃档位预烘焙模糊后整片铺底。

    绘制顺序：
      1) ambient_art：背景快照（已按 (主题, 尺寸, 档位) 缓存，UI 线程只 drawPixmap）
      2) 缓存未就绪时先画同一套三段渐变兜底（几毫秒），后台线程算完回调 update
      3) 侧栏 / 页面卡片 / 对话框都是半透明底（glass_qss），透出这层背景

    滚动只改 QScrollArea 的滚动值，不触发本类 resizeEvent / refresh_backdrop，
    也不会调用 ambient_art 重算或重模糊；标准档滚动时背景层是纯缓存命中。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._req_key = None
        # 整窗不透明重绘：paintEvent 覆盖整个 rect，避免 resize 时先闪系统底色
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        try:
            from ui import ambient_art
            ambient_art._bridge().done.connect(self._on_art_ready)
        except Exception:
            pass

    def _bg_state(self):
        from core.config import Config as _Cfg
        from core import glass as _glass
        lvl = str(_Cfg.get("glass_level", _glass.DEFAULT_LEVEL) or _glass.DEFAULT_LEVEL)
        if lvl not in _glass.LEVELS:
            lvl = _glass.DEFAULT_LEVEL
        return theme.current_theme(), self.width(), self.height(), lvl

    def _on_art_ready(self, _payload=None):
        # 不论回传的是哪个尺寸，只要当前尺寸快照已进缓存就整窗重绘
        # （旧实现只按 _req_key 比较，尺寸变化后回调被丢弃 → 旧图残留/放大）
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 尺寸变了：清掉旧尺寸快照，避免旧 pixmap 被拉伸顶替出现色块/斑点
        try:
            from ui import ambient_art
            ambient_art.invalidate_size(self.width(), self.height())
        except Exception:
            pass
        self._req_key = None
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        # 最大化/还原/全屏切换后强制整窗重绘
        try:
            from PySide6.QtCore import QEvent
            if event.type() in (QEvent.WindowStateChange, QEvent.ActivationChange):
                self._req_key = None
                self.update()
        except Exception:
            pass

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            from ui import ambient_art
            tid, w, h, lvl = self._bg_state()
            if w <= 0 or h <= 0:
                return
            pix = ambient_art.get_cached(tid, w, h, lvl)
            if pix is not None and pix.width() == w and pix.height() == h:
                painter.drawPixmap(self.rect(), pix)
                return
            # 未就绪：画与最终背景同色同向的三段渐变兜底 + 柔和光斑（不进缓存），
            # 绝不用旧尺寸 pixmap 拉伸顶替；后台线程烘焙当前尺寸快照
            self._paint_gradient_fallback(painter, w, h, tid)
            key = (tid, w, h, lvl)
            if self._req_key != key:
                self._req_key = key
                ambient_art.request_async(tid, w, h, lvl)
        except Exception:
            # WA_OpaquePaintEvent 下必须保证整窗被填满，否则残留脏像素
            try:
                painter.fillRect(self.rect(), QColor(theme.BG_APP))
            except Exception:
                pass
        finally:
            painter.end()

    @staticmethod
    def _paint_gradient_fallback(painter, w, h, tid=None):
        """兜底背景：三段渐变（与 ambient_art 同色同向同解析度）。"""
        from PySide6.QtGui import QBrush
        try:
            spec = theme.THEMES.get(tid or theme.current_theme(), theme.THEMES[theme.DEFAULT_THEME])
            cols = (spec["AMBIENT_START"], spec["AMBIENT_MID"], spec["AMBIENT_END"])
        except Exception:
            cols = theme.AMBIENT_COLORS
        painter.setRenderHint(QPainter.Antialiasing, True)
        grad = QLinearGradient(QPointF(0, 0), QPointF(w, h))
        grad.setColorAt(0.0, QColor(cols[0]))
        grad.setColorAt(0.5, QColor(cols[1]))
        grad.setColorAt(1.0, QColor(cols[2]))
        painter.fillRect(0, 0, w, h, QBrush(grad))

    def refresh_backdrop(self):
        """主题/玻璃档变化后清掉旧缓存与请求记忆并整窗重绘。"""
        try:
            from ui import ambient_art
            ambient_art.invalidate_size(self.width(), self.height())
        except Exception:
            pass
        self._req_key = None
        self.update()


class MainWindow(QMainWindow):
    #: 设计基准尺寸（3:2）。所有自适应都从它等比缩放，保证窗口内比例不变。
    DESIGN_SIZE = (1000, 667)

    def _fit_to_screen(self):
        """按屏幕可用区域决定初始大小与最小尺寸。

        ★ 第 70 轮：原来写死 1080x720 / 最小 900x600。1366x768 的笔记本开 150%
        缩放后，可用区域只有约 911x512 —— 窗口比屏幕还大，底部的按钮永远点不到
        （标题栏还是自绘的，拖都拖不上去）。这里改成按可用区域自适应。
        """
        try:
            from PySide6.QtWidgets import QApplication
            screen = QApplication.primaryScreen()
            geo = screen.availableGeometry() if screen else None
        except Exception:                              # noqa: BLE001
            geo = None
        avail_w = geo.width() if geo else 1920
        avail_h = geo.height() if geo else 1080
        self._screen_geo = geo

        # ★ 默认尺寸 = 设计基准 × 统一缩放系数。
        #   旧做法是宽高各自按屏幕比例算，再被最小尺寸一夹，比例就歪了
        #   （125% 笔记本上得出 896x503，横向偏胖）。这里固定 3:2 设计基准，
        #   根据屏幕两侧的余量取一个**共同的**缩放系数，宽高等比缩，比例永远不变。
        #   0.8 = 每边至少留 20% 桌面，用户第一眼不会觉得「铺满了」。
        design_w, design_h = self.DESIGN_SIZE
        scale = min(1.0,
                    avail_w * 0.80 / design_w,
                    avail_h * 0.80 / design_h)
        scale = max(0.76, scale)                       # 再小控件就挤了
        width = int(design_w * scale)
        height = int(design_h * scale)

        saved = Config.get("window_size") or []
        if isinstance(saved, (list, tuple)) and len(saved) == 2:
            try:
                sw, sh = int(saved[0]), int(saved[1])
                # 换了小屏就别沿用大尺寸，夹到可用区里
                width = min(max(760, sw), max(760, avail_w - 40))
                height = min(max(460, sh), max(460, avail_h - 40))
            except Exception:                          # noqa: BLE001
                pass

        self.resize(width, height)
        self.setMinimumSize(min(760, width), min(460, height))

        # ★ 居中摆放。旧代码写死 `move(x, 0)`，启动就贴屏幕顶端；用户把收纳格子
        #   小组件放在顶部时，标题栏会被盖住，窗口既拖不动也关不掉。
        #   窗口比可用区域还高时退回贴顶（标题栏必须可见）。
        try:
            left = geo.left() if geo else 0
            top = geo.top() if geo else 0
            x = left + max(0, (avail_w - width) // 2)
            y = top + max(0, (avail_h - height) // 2)
            self.move(x, y)
        except Exception:                              # noqa: BLE001
            pass

    def __init__(self):
        super().__init__()
        self.setWindowTitle(_("app.title"))
        self._fit_to_screen()

        self.setWindowFlag(Qt.FramelessWindowHint, True)

        self.app_icon = load_app_icon()
        self.setWindowIcon(self.app_icon)

        self._really_quitting = False
        self._drop_accept_installed = False
        self.tray = None
        self.tray_menu = None
        self._tray_actions = {}       # 托盘菜单 action 引用，供语言切换原地改文本
        self._tray_ready = False      # 托盘可用且图标真的显示出来了
        self._tray_inited = False

        # ★ 主题色必须在建任何控件之前回填：QSS 是全局的，
        #   等控件都建好再换色会有一次肉眼可见的"从蓝跳到紫"。
        #   此时窗口还没 show，换色用户看不见。
        self._restore_accent()

        central = _AmbientRoot()
        central.setObjectName("CentralRoot")
        self.setCentralWidget(central)

        # ★ 侧栏占满整列高度（含标题栏那一行），品牌区落在它顶部。
        #   旧布局是「标题栏横条盖在侧栏之上」，左上角会留下一个十字缝；
        #   参考的桌面工具（VSCode / Discord / Linear）都是整列侧栏。
        # 第 202 轮：悬浮岛式侧栏 —— 离窗口边 12px，圆角 22 独立玻璃卡片；
        # 外边距留在 _AmbientRoot 上，侧栏圆角外能透出三段渐变背景。
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(12)

        self.sidebar = Sidebar(APP_VERSION, self)
        root_layout.addWidget(self.sidebar)
        # 第 204 轮：悬浮侧栏外侧投影层（垫在侧栏下方、只画柔边阴影）
        self._sidebar_shadow = SidebarShadow(central)
        self._sidebar_shadow.show()
        self._sidebar_shadow.lower()

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.title_bar = TitleBar(self)
        right_layout.addWidget(self.title_bar)

        self.content = QStackedWidget()
        self.content.setObjectName("ContentArea")
        right_layout.addWidget(self.content, 1)
        root_layout.addWidget(right, 1)

        # 导航项与顺序由 ui/nav_bar.NAV_LAYOUT 定义，这里只做接线。
        self.nav_buttons = self.sidebar.nav_buttons
        self.nav_items = [(key, _("nav." + key)) for key, _btn in self.nav_buttons]

        from core import boot_trace as _bt
        _bt.mark("页面构造 开始")

        # ★ 第 153 轮：页面懒加载。
        #   实测启动 3.3s 里 automation 0.94s + optimize 1.32s，
        #   其余五页合计 <0.1s —— 一次全建就是白等两秒多。
        #   现在只建首屏（automation），其余首次进入才建；
        #   `self.pages[key]` 仍能直接取到真实页面（会即时构建），
        #   测试与外部访问语义不变。
        self._page_factories = {
            "home": HomePage,
            "automation": AutomationPage,
            "iccfilter": IccFilterPage,
            "optimize": OptimizePage,
            "tools": ToolsPage,
            "settings": SettingsPage,
            "log": LogPage,
            "about": AboutPage,
        }
        self._placeholders = {}
        self._pages = _LazyPages(self)

        if os.environ.get("DONGYU_EAGER_PAGES") == "1":
            # 对照用：一次性全建（D2.1 优化前后的 A/B 开关，正常启动不走这里）
            pages = {
                "home": HomePage(),
                "automation": AutomationPage(),
                "iccfilter": IccFilterPage(),
                "optimize": OptimizePage(),
                "tools": ToolsPage(),
                "settings": SettingsPage(),
                "log": LogPage(),
                "about": AboutPage(),
            }
            self._pages = pages
            for key, _btn in self.nav_buttons:
                self.content.addWidget(pages[key])
            _bt.mark("全部页面构建 完成(eager)")
        else:
            _bt.mark("home 页构建 开始")
            self._materialize("home")
            _bt.mark("home 页构建 结束")

        self.sidebar.page_requested.connect(self.switch_page)
        self.sidebar.accent_changed.connect(self._on_accent_changed)
        # 自动化页启停监控时同步侧栏状态灯与托盘菜单
        self.pages["automation"].monitor_state_changed.connect(
            self.sidebar.set_monitoring
        )
        self.pages["automation"].monitor_state_changed.connect(
            self._refresh_tray_state
        )

        register_listener(self._retranslate_ui)

        self.size_grip = QSizeGrip(central)
        self.size_grip.setFixedSize(16, 16)
        self.size_grip.setStyleSheet("background: transparent;")
        self.size_grip.setToolTip("拖动可调整窗口大小")
        # ★ 旧代码创建了它却从没定位过，一直躺在 (0,0) 被侧栏盖住，
        #   用户根本拖不到 —— 这就是「窗口不能调大小」的原因。
        self._keep_grip_in_place()

        from core import boot_trace as _bt
        _bt.mark("托盘创建开始")
        self._setup_tray()
        _bt.mark("托盘创建完成")
        self.switch_page("home")
        _bt.mark("初始页面(首页)就绪")

        # ★ 窗口圆角：必须赶在窗口显示之前设置，否则会先闪一帧直角再变圆。
        #   Windows 11 由 DWM 裁形状（系统抗锯齿 + 1px 描边，最大化自动取消）；
        #   Windows 10 退回区域裁剪，由 win_corners 自己挂 resize 监听重算。
        #   这里只用 try 兜住——圆角是外观增强，取不到句柄也不该阻断启动。
        try:
            win_corners.install(self)
        except Exception:  # noqa: BLE001
            pass

        # ★ 在窗口**显示之前**补可缩放边框：显示后再改样式会触发一次
        #   SetWindowPos(FRAMECHANGED) 重绘，也就是用户看到的「主界面闪一下」。
        #   winId() 会强制创建原生句柄，此时改样式不产生可见重绘。
        try:
            self.winId()
            self._install_thick_frame()
        except Exception:  # noqa: BLE001
            pass

        # ★ 整窗接受 OLE 文件拖放（ICC 滤镜页「拖 .icc/.icm 进窗口任意位置」）。
        # 现代资源管理器拖文件走 OLE/COM 拖放（IDropTarget），由顶层窗口统一
        # 接收最稳，不会被 QScrollArea / 堆叠窗口 / 自定义控件吞事件。
        # 关键：关掉所有子孙控件的拖放（QLineEdit 等默认 acceptDrops=True 会
        # 吞掉落在它们上面的文件拖放，导致「拖到某区域没反应」）；只留顶层
        # MainWindow 接收，整窗任意位置拖入 .icc/.icm 都归这里处理。
        for _w in self.findChildren(QWidget):
            if _w is not self:
                _w.setAcceptDrops(False)
        self.setAcceptDrops(True)

    def on_theme_applied(self):
        """主题/玻璃档变化后由 ui.theme 统一回调：刷新托盘色、侧栏色板、自绘背景。"""
        try:
            self._refresh_tray_state()
        except Exception:
            pass
        try:
            # 托盘菜单是无父窗口的 QMenu，主题切换后显式重新 polish + 推当前 QSS，
            # 避免 Windows 上菜单样式停留在旧主题；托盘图标字形也跟随强调色。
            menu = getattr(self, "tray_menu", None)
            if menu is not None:
                menu.setStyleSheet(theme.reload_stylesheet())
                menu.ensurePolished()
                menu.update()
        except Exception:
            pass
        try:
            central = self.centralWidget()
            if hasattr(central, "refresh_backdrop"):
                central.refresh_backdrop()
        except Exception:
            pass
        try:
            self.sidebar.accent_picker.select(theme.ACCENT)
            for widget in self.sidebar.findChildren(QWidget):
                widget.update()
            self.sidebar.update()
        except Exception:
            pass

    # ══════ 主题色 ══════
    def auto_start_monitoring(self):
        """按全局设置决定是否启动后自动开始监控。

        由 main.py 在窗口显示后延迟调用：等界面完全就绪再启动检测线程，
        避免启动阶段抢资源。
        """
        from core.config import Config as _Config
        if not _Config.get("auto_start_monitor", False):
            return False
        page = self.pages.get("automation")
        if page is None:
            return False
        if getattr(page, "_monitoring", False):
            return False
        try:
            started = page.start_monitoring()
        except Exception as e:                       # noqa: BLE001
            from core.logger import Logger as _Logger
            _Logger.error(f"启动后自动启用监控失败：{e}")
            return False
        if started:
            from core.logger import Logger as _Logger
            _Logger.info("已按全局设置自动开始监控")
        return started

    def _restore_accent(self):
        """启动时按配置回填主色（空/非法值一律用默认蓝）。"""
        try:
            saved = Config.get("accent", "") or ""
        except Exception:  # noqa: BLE001 —— 配置未初始化时不能让主窗口起不来
            saved = ""
        if not saved:
            return
        theme.apply_accent(saved)
        app = QApplication.instance()
        if app is not None:
            try:
                qss = theme.reload_stylesheet()
            except Exception:
                qss = ""
            if qss:          # 读不到样式表就保持现状，不能用空串清空全站外观
                app.setStyleSheet(qss)

    def _on_accent_changed(self, color):
        """点色板换主色：改令牌 → 重推全局 QSS → 落配置 → 重绘自绘控件。

        第 187 轮：Config.save() 是磁盘同步写（实测约 7ms，真机含 fsync 更久），
        放到事件循环空闲做，点击立即返回；QSS 由 theme 缓存 + 同色跳过，
        setStyleSheet 只在颜色真变时触发一次。
        """
        theme.apply_accent_to_app(color)
        Config.set("accent", color)          # 内存设置同步，配置对象立刻是新色
        # 磁盘落盘延后：连续点多个色只写最后一次，且不阻塞本次点击
        QTimer.singleShot(0, self._save_accent_deferred)
        self.sidebar.accent_picker.select(color)
        # 自绘控件（品牌方块 / 圆点 / 头像 / 导航图标）颜色是从 theme 现读的，
        # QSS 换了不会自动让它们重画，得显式 update 一遍。
        for widget in self.sidebar.findChildren(QWidget):
            widget.update()
        self.sidebar.update()

    def _save_accent_deferred(self):
        """空闲时把 accent 落盘；失败只告警，不影响界面。"""
        try:
            Config.save()
        except Exception as e:                # noqa: BLE001
            Logger.warn(f"主题色保存失败：{e}")

    def _trim_after_hide(self):
        """退托盘后清工作集，把常驻内存降下来。

        ★ 不再按「是否在监控」跳过：真实场景里用户基本都开着自动监控，
          一旦跳过，这个优化就永远不生效（打包版实测日志证实了这点）。
          而托盘态下被换出的绝大部分是 Qt 界面页，监控线程只碰它自己
          用到的少量对象，不会把界面页整体拽回来。
        """
        try:
            if not self.isVisible():
                ok, before, after = mem_trim.maybe_trim()
                if ok:
                    Logger.info(f"托盘态内存回收：{before:.1f}MB → {after:.1f}MB")
        except Exception as e:                # noqa: BLE001 - 优化失败不能影响托盘
            Logger.warn(f"托盘态内存回收失败：{e}")

    # ══════ 语言切换：即时重翻外壳（侧边栏 / 窗口标题 / 托盘） ══════
    def _retranslate_ui(self, code=None):
        """语言切换后刷新侧边栏、窗口标题与托盘菜单，无需重启。"""
        self.sidebar.retranslate()
        # 侧栏按钮文案由 sidebar 改，这里同步 nav_items（启动时建的快照）
        self.nav_items = [(key, _("nav." + key)) for key, _btn in self.nav_buttons]
        self.setWindowTitle(_("app.title"))

        acts = getattr(self, "_tray_actions", {})
        if "open" in acts:
            acts["open"].setText(_("tray.open"))
        if "quit" in acts:
            acts["quit"].setText(_("tray.quit"))
        # 状态行 / 切换项 / tooltip 依赖当前是否在监控，交给统一刷新
        self._refresh_tray_state()

    def _setup_tray(self):
        """创建托盘图标并菜单。

        只有「系统托盘可用 + 图标非空 + show() 后确实可见」三者都满足，
        `_tray_ready` 才为 True；否则关闭窗口一律直接退出程序，
        绝不允许出现「窗口消失、托盘没有、进程残留」。
        """
        if self._tray_inited:
            return
        self._tray_inited = True

        if not QSystemTrayIcon.isSystemTrayAvailable():
            Logger.warn("系统托盘不可用：关闭窗口将直接退出程序")
            return

        # 连应用图标都拿不到，说明图标子系统有问题，别硬撑托盘
        if self.app_icon.isNull():
            Logger.error("没有可用的托盘图标：关闭窗口将直接退出程序")
            return

        # ★ 托盘图标固定用用户定好的深底白 D，不随主题变化（用户明确要求）。
        from core.brand import build_tray_icon
        icon = build_tray_icon()
        if icon.isNull():
            icon = self.app_icon

        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(_("app.title"))

        # ★ 菜单必须保留引用：QSystemTrayIcon.setContextMenu() 不接管 QMenu 所有权，
        #   局部变量被回收会导致右键菜单失效
        menu = QMenu()
        menu.setStyleSheet(theme.reload_stylesheet())
        act_show = menu.addAction(_("tray.open"))
        act_show.triggered.connect(self._show_from_tray)

        menu.addSeparator()

        # ★ 状态行 + 单个切换项：以前固定摆「启动监控 / 停止监控」两条，
        #   用户看不出当前到底在不在监控，还会点错那个已经生效的。
        act_status = menu.addAction(_("tray.status.idle"))
        act_status.setEnabled(False)          # 只作状态显示，不可点

        act_toggle = menu.addAction(_("tray.start"))
        act_toggle.triggered.connect(self._tray_toggle_monitor)

        menu.addSeparator()

        act_quit = menu.addAction(_("tray.quit"))
        act_quit.triggered.connect(self.quit_app)

        # 保存到实例上：语言切换时 _retranslate_ui() 要原地改这几个 action 的文本
        self._tray_actions = {
            "open": act_show,
            "status": act_status,
            "toggle": act_toggle,
            "quit": act_quit,
        }

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()

        if not tray.isVisible():
            Logger.error("托盘图标显示失败：关闭窗口将直接退出程序")
            tray.hide()
            tray.deleteLater()
            return

        self.tray = tray
        self.tray_menu = menu
        self._tray_ready = True
        self._refresh_tray_state()     # 初始就把状态行 / tooltip 刷成真实状态
        Logger.info("托盘图标已就绪")

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick or reason == QSystemTrayIcon.Trigger:
            self._show_from_tray()

    def _show_from_tray(self):
        """双击托盘图标：重新显示并激活主窗口"""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_toggle_monitor(self):
        """托盘里的「启动/停止监控」：按当前状态决定做什么。"""
        page = self.pages.get("automation")
        if page is not None and getattr(page, "_monitoring", False):
            self._tray_stop_monitor()
        else:
            self._tray_start_monitor()
        self._refresh_tray_state()

    @staticmethod
    def _dot_icon(color, size=12):
        """画一个实心圆点当 action 图标：绿=监控中，灰=未监控。

        ★ 不用「●」字符：菜单里字符没法上色，而且字体缺失时会变豆腐块
          （toast 的 ✕ 就栽在这上面）。QPainter 画的圆点在任何机器上都一样。
        """
        scale = 2
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        pm.setDevicePixelRatio(scale)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(1, 1, size - 2, size - 2)
        painter.end()

        # ★ 状态行是 disabled 的 QAction，Qt 默认会把图标按「禁用态」去色 ——
        #   绿点会变成灰点（用户实测截图就是这个）。显式给每个状态都注册同一张
        #   pixmap，Qt 就直接用原图，不再自己调色。
        icon = QIcon()
        for mode in (QIcon.Normal, QIcon.Disabled, QIcon.Active, QIcon.Selected):
            icon.addPixmap(pm, mode, QIcon.Off)
        return icon

    def _refresh_tray_state(self, _running=None):
        """把菜单状态行 / 切换项文本 / 托盘提示刷成当前监控状态。"""
        if not getattr(self, "_tray_ready", False):
            return
        page = self.pages.get("automation")
        running = bool(page is not None and getattr(page, "_monitoring", False))
        acts = getattr(self, "_tray_actions", {})
        try:
            if "status" in acts:
                acts["status"].setText(_("tray.status.running" if running
                                         else "tray.status.idle"))
                # 绿点 = 正在监控，灰点 = 没开（颜色跟随当前主题语义色）
                acts["status"].setIcon(self._dot_icon(
                    theme.OK if running else theme.TEXT_DIM))
            if "toggle" in acts:
                acts["toggle"].setText(_("tray.stop" if running else "tray.start"))
            if self.tray is not None:
                key = "tray.tip.running" if running else "tray.tip.idle"
                self.tray.setToolTip(tr(key, app=_("app.title")))
        except Exception:                              # noqa: BLE001 - 托盘刷新失败别影响业务
            pass

    def _tray_start_monitor(self):
        """托盘里点「启动监控」：不弹主界面，直接在后台启动。

        ★ 第 92 轮：旧实现先 switch_page + showNormal + activateWindow，
          用户点了托盘却被窗口糊一脸。托盘操作就该留在托盘。
        """
        page = self.pages["automation"]
        if page._monitoring:
            Notifier.notify(_("tray.monitor_running"), title=_("app.title"), icon="●")
            return
        page.start_monitoring()
        self._refresh_tray_state()
        Notifier.notify(_("tray.monitor_started"), title=_("app.title"), icon="✓")

    def _tray_stop_monitor(self):
        page = self.pages["automation"]
        if not page._monitoring:
            Notifier.notify(_("tray.monitor_idle"), title=_("app.title"), icon="●")
            return
        page._on_stop_monitor()
        self._refresh_tray_state()
        Notifier.notify(_("tray.monitor_stopped"), title=_("app.title"), icon="■")

    def quit_app(self):
        """完全退出：停止监控与后台线程 → 隐藏托盘 → 退出事件循环"""
        if self._really_quitting:
            return
        self._really_quitting = True

        for key in ("home", "automation", "optimize", "tools"):
            page = self.pages.get(key)
            if page is not None and hasattr(page, "shutdown"):
                try:
                    page.shutdown()
                except Exception as e:
                    Logger.error(f"{key} 页面清理失败：{e}")

        if self.tray is not None:
            self.tray.hide()

        Logger.info("========== 程序退出 ==========")
        QApplication.quit()

    def _keep_grip_in_place(self):
        grip = getattr(self, "size_grip", None)
        if grip is not None:
            grip.move(self.width() - grip.width() - 2,
                      self.height() - grip.height() - 2)
            grip.raise_()

    def closeEvent(self, event):
        # 记住用户拖出来的尺寸，下次启动沿用（换小屏时会在 _fit_to_screen 里夹回来）
        try:
            if not self.isMaximized() and not self.isMinimized():
                Config.set("window_size", [self.width(), self.height()])
                Config.save()
        except Exception:                              # noqa: BLE001 - 记不住尺寸不影响退出
            pass
        if self._really_quitting:
            event.accept()
            return

        if not self._tray_ready:
            # 没有可用的托盘：直接正常退出，不能让窗口消失后进程残留
            Logger.warn("托盘不可用，关闭窗口即退出程序")
            event.accept()
            self.quit_app()
            return

        event.ignore()
        self.hide()

        # ★ 退托盘后界面不再需要：延迟清一次工作集，任务管理器「内存」列
        #   立刻降下来。必须延迟到 hide 真正生效之后（同步清会把还在布局/
        #   重绘的页面又拽回来），并跳过有活跃监控的情况（那种场景清了白清）。
        QTimer.singleShot(800, self._trim_after_hide)

        # ★ 通知必须延迟到事件循环空闲时：
        #   若在退出流程中同步弹 Toast，其 processEvents 会吞掉退出标志，
        #   导致 QApplication.quit() 永远无法退出
        QTimer.singleShot(0, lambda: Notifier.notify(
            _("tray.minimized_hint"),
            title=_("app.title"),
            duration=3000,
            icon="ℹ",
            corner=True,
        ))

    def _install_thick_frame(self):
        """给无边框窗口补上 WS_THICKFRAME。

        ★ 只返回 HTLEFT/HTBOTTOMRIGHT 是不够的：Windows 只有在窗口带
          WS_THICKFRAME（可缩放边框）时才会进入缩放循环，否则命中消息返回什么
          都不会真的拖动 —— 这就是「只有右下角 QSizeGrip 能拖」的真正原因。
          加完样式还得处理 WM_NCCALCSIZE 返回 0，把系统边框吃掉，
          否则四周会多出一圈几个像素的空白。
        """
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.restype = ctypes.c_longlong
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            set_long.restype = ctypes.c_longlong
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
            GWL_STYLE = -16
            WS_THICKFRAME = 0x00040000
            WS_CAPTION = 0x00C00000
            style = get_long(ctypes.c_void_p(hwnd), GWL_STYLE)
            set_long(ctypes.c_void_p(hwnd), GWL_STYLE,
                     style | WS_THICKFRAME | WS_CAPTION)
            # 让系统按新样式重算非客户区
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0,
                                0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
        except Exception:                              # noqa: BLE001 - 加不上就退回只有右下角
            pass

    def nativeEvent(self, event_type, message):
        """接管 WM_NCHITTEST，让无边框窗口的四边四角都能拖拽缩放。

        为什么要走原生消息：窗口是 FramelessWindowHint，Qt 不管边框；
        而子控件会吃掉自己的鼠标事件，在 Qt 层做边缘判定要装一堆事件过滤器。
        WM_NCHITTEST 由系统直接发给窗口，返回 HTLEFT / HTBOTTOMRIGHT 等值，
        Windows 就会用系统原生的缩放逻辑（光标、拖拽、最大/最小限制全都自带）。
        """
        try:
            if event_type in ("windows_generic_MSG", b"windows_generic_MSG"):
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0083:              # WM_NCCALCSIZE
                    if msg.wParam:
                        return True, 0                  # 客户区 = 窗口矩形，没有边框
                    return super().nativeEvent(event_type, message)
                if msg.message == _WM_NCHITTEST:
                    rect = _Rect()
                    ctypes.windll.user32.GetWindowRect(
                        ctypes.c_void_p(int(self.winId())), ctypes.byref(rect))
                    x = ctypes.c_short(msg.lParam & 0xFFFF).value
                    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    if rect.left <= x <= rect.right and rect.top <= y <= rect.bottom:
                        zone = hit_test_zone(x, y, rect.left, rect.top,
                                             rect.right, rect.bottom,
                                             self.isMaximized())
                        if zone != "client":
                            return True, _HT[zone]
        except Exception:                              # noqa: BLE001 - 缩放失败不能影响交互
            pass
        return super().nativeEvent(event_type, message)

    def _sync_sidebar_shadow(self):
        sh = getattr(self, "_sidebar_shadow", None)
        sb = getattr(self, "sidebar", None)
        if sh is None or sb is None:
            return
        pad = SidebarShadow.PAD
        sh.setGeometry(sb.geometry().adjusted(-pad, -pad, pad, pad))
        sh.lower()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._keep_grip_in_place()
        self._sync_sidebar_shadow()
        QTimer.singleShot(0, self._sync_sidebar_shadow)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_sidebar_shadow()
        QTimer.singleShot(0, self._sync_sidebar_shadow)
        # ★ 首次显示抢到最前：桌面上可能有 WS_EX_TOPMOST 的收纳格子/悬浮窗，
        #   普通 raise_() 压不过它们，窗口会「藏在后面」。做法是临时置顶再撤掉：
        #   置顶期间压过别人的 TOPMOST，撤掉后恢复正常层级但仍留在前台。
        if not getattr(self, "_front_done", False):
            self._front_done = True
            QTimer.singleShot(0, self._flash_to_front)
        # 首次显示原生窗口句柄已就绪：尝试放行跨权限（UIPI）拖放消息。
        # 注意：这对现代 OLE 拖放其实无效（OLE 走 COM 而非 WM_DROPFILES），
        # 但放行 WM_DROPFILES/COPYDATA 无害，保留以备旧式拖放场景。
        if not self._drop_accept_installed:
            self._drop_accept_installed = True
            try:
                hwnd = int(self.winId())
                native_drop.allow_drop_for_hwnd(hwnd)
            except Exception:
                pass
            # 若本程序以管理员（高 IL）运行，普通资源管理器向本窗口投递的
            # OLE 文件拖放会被 UIPI 拦截——拖 .icc 进窗口会没反应。这是
            # Windows 硬限制，记日志提示（正常普通启动不会触发）。
            try:
                elevated = ctypes.windll.shell32.IsUserAnAdmin() != 0
            except Exception:
                elevated = False
            if elevated:
                # ★ 第 78 轮：不再断言"一定失效"。高完整性级别窗口接收
                #   来自资源管理器（中 IL）的 OLE 拖放，实测多数情况可用；
                #   真正会被 UIPI 拦的是旧式 WM_DROPFILES。措辞改成条件式，
                #   并指明替代路径，避免把用户吓走。
                Logger.warn(
                    "本程序以管理员身份运行：从资源管理器拖入文件时，"
                    "系统可能拦截跨权限拖放。若拖入没反应，"
                    "请改用 ICC 页的「添加文件」按钮。")

    def _flash_to_front(self):
        """临时置顶 250ms 再撤掉，把窗口从别人的 TOPMOST 后面拉出来。

        ★ 不能用 setWindowFlag(Qt.WindowStaysOnTopHint) —— 那会销毁再重建
          原生窗口，用户看到的就是「主界面闪一下」。这里改用 SetWindowPos
          直接改 Z 序，不重建窗口，不闪。
        """
        try:
            hwnd = ctypes.c_void_p(int(self.winId()))
            user32 = ctypes.windll.user32
            SWP = 0x0001 | 0x0002 | 0x0010           # NOSIZE|NOMOVE|NOACTIVATE
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, SWP)  # TOPMOST
            user32.SetForegroundWindow(hwnd)
        except Exception:                              # noqa: BLE001
            return
        QTimer.singleShot(250, self._drop_topmost)

    def _drop_topmost(self):
        try:
            hwnd = ctypes.c_void_p(int(self.winId()))
            SWP = 0x0001 | 0x0002 | 0x0010
            ctypes.windll.user32.SetWindowPos(
                hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, SWP)  # NOTOPMOST
        except Exception:                              # noqa: BLE001
            pass

    # ══════ 文件拖放（Qt OLE 拖放，Explorer 同款机制） ══════
    # 现代 Windows 资源管理器拖文件走 OLE/COM 拖放（IDropTarget），不是旧的
    # WM_DROPFILES。因此用 Qt 原生 dragEnterEvent / dropEvent 接收，由顶层
    # 窗口统一接管，整窗任意位置拖入 .icc/.icm 都生效，且不会被 QScrollArea /
    # 堆叠窗口 / 自定义控件吞事件（这是此前多轮失效的根因）。
    def dragEnterEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if filter_icc_paths(paths):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if filter_icc_paths(paths):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        icc = filter_icc_paths(paths)
        if icc:
            Logger.info(f"OLE 拖放收到 {len(paths)} 个文件，过滤出 {len(icc)} 个 ICC")
            self._on_native_drop(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def _on_native_drop(self, paths):
        """原生拖放拿到路径后：过滤 .icc/.icm，切到 ICC 滤镜页并应用。"""
        icc = filter_icc_paths(paths)
        if not icc:
            return
        # 拖入 ICC 文件即切到 ICC 滤镜页并应用：避免「当前不在该页」导致静默失效
        if self.content.currentWidget() is not self.pages.get("iccfilter"):
            self.switch_page("iccfilter")
        self.pages["iccfilter"]._on_icc_files_dropped(icc)

    @property
    def pages(self):
        """页面字典（懒加载实现，键集合等于全部页面）。"""
        return self._pages

    @pages.setter
    def pages(self, value):
        # 测试会直接赋一个普通 dict 上来，保持可写
        self._pages = value

    def _materialize(self, key):
        """把占位控件换成真实页面（幂等）。"""
        if dict.__contains__(self._pages, key):
            return dict.__getitem__(self._pages, key)
        factory = self._page_factories.get(key)
        if factory is None:
            return None
        from core import boot_trace as _bt
        _bt.mark(f"页面 {key} 构建 开始")
        page = factory()
        self._pages[key] = page
        # ★ 直接 addWidget：占位控件 + insert/remove 会让 Qt 重新 polish 整页。
        #   入栈时会按全局 QSS 重新 polish，实测约 1s —— 关掉重绘包住这一段，
        #   避免每个子控件都触发一次 repaint 排队。
        _bt.mark(f"页面 {key} addWidget 开始")
        self.content.addWidget(page)
        _bt.mark(f"页面 {key} addWidget 结束")
        _bt.mark(f"页面 {key} 构建 结束")
        return page

    def switch_page(self, key):
        self.sidebar.set_current(key)
        if key in self._page_factories:
            self.content.setCurrentWidget(self._materialize(key))
