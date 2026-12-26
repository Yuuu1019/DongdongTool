# -*- coding: utf-8 -*-
"""玻璃效果：三档参数 + 预烘焙模糊快照 + 卡片玻璃 QSS 覆盖（第 201 轮：抄 PureTune）。

第 201 轮纠偏（用户否定第 200 轮「高饱和多色色斑」）：
- 玻璃参数全部对照 PureTune `MainWindow.xaml.cs:10030-10310 UpdateGlassIntensityVisuals`
  （非水晶档），按四类主题风格分别取值：
    light_neutral  Porcelain / RosePaper（冷色玻璃基色 rgb(252,253,255)）
    light_warm     WarmSand 系（暖色玻璃基色 rgb(253,251,248)）
    carbon         Carbon（基色 rgb(26,26,30)）
    pureblack      PureBlack（第 205 轮改深青灰基色 rgb(28,42,44)）
  每个 profile 下四类面板的 tint alpha（off / standard / strong）：
    light_*:  侧栏 242/166/112，卡片 250/148/102（第 205 轮各降 10），子卡 245/176/128，弹窗 252/184/154
    carbon:   侧栏 236/164/118，卡片 248/172/124，子卡 240/172/124，弹窗 250/200/164
    pureblack:侧栏 236/168/124，卡片 248/176/128，子卡 240/176/130，弹窗 250/206/170
- 第 201 轮二次校正：浅色卡片基色不取 Material 原值 (253,251,248)/(252,253,255)（在无封面
  氛围底图上仍显刺白），改取 PureTune ThemeSettingsCardBrush 明度：#F2F0EB 暖纸 / #F5F5F7 冷纸。
- 面板填充照 PureTune `Material(tint, alpha)`：
    浅色 stop: (alpha+20, 通道+3)@0.00 / (alpha+2,+1)@0.28 / (alpha-8,+0)@0.68 / (alpha+10,+2)@1.00
    深色 stop: (alpha+10,+10)@0.00 / (alpha+2,+3)@0.24 / (alpha-6,+0)@0.64 / (alpha+4,+4)@1.00
  侧栏、子卡走 Material 四停点渐变；卡片与弹窗为纯色 tint（照 Queue / SettingsGlassTint）。
- 第 200 轮加入的饱和度提升（_SAT_GAIN / _DIALOG_SAT_GAIN / boost_saturation）全部删除：
  背景改为近单色柔和渐变，不再需要也不允许提饱和。
- blur_image 保留平滑金字塔模糊（整数减半 + 连续半径余量 + 逐级放大）。
- 二级弹窗：FramelessDialog 抓父窗口画面 → frost_backdrop 模糊 → _DialogSurface 在
  24px 圆角内先画模糊底图再叠 dialog_tint（alpha 按上表）。
"""
import math
import threading
from dataclasses import dataclass

from PySide6.QtCore import Qt, QObject, Signal, QRect
from PySide6.QtGui import QImage, QPixmap, QColor, QPainter, QPainterPath, QBrush

LEVELS = ("off", "standard", "strong")
DEFAULT_LEVEL = "standard"
DEFAULT_KIND = "light_neutral"

#: 背景模糊半径（px）：off 关闭；standard/strong 轻微磨砂（对齐 LiquidGlass 3/5/8@240x135 折算）
_LEVEL_RADIUS = {
    "off": 0,
    "standard": 24,   # 第 206 轮：18 -> 24（更明显的云雾磨砂）
    "strong": 48,     # 第 206 轮：34 -> 48
}
#: 二级对话框磨砂底图模糊半径（px）
_DIALOG_BLUR = {
    "off": 0,
    "standard": 30,   # 第 206 轮：26 -> 30
    "strong": 44,     # 第 206 轮：38 -> 44
}

#: 四类主题的玻璃参数（抄 PureTune UpdateGlassIntensityVisuals 非水晶档）
#: base = 面板 tint 基色（Material 渐变的 RGB 底）；base_off = off 档底色；
#: dialog_tint = 弹窗磨砂底图上的 tint 颜色（RGB）；alpha = 各类面板三档 alpha。
_GLASS_PROFILES = {
    "light_neutral": {
        "dark": False,
        # 第 203 轮：冷纸白改蓝灰纸（卡片带灰蓝 #E9EEF4 级，不再近白；对齐夜航「卡片只比底亮一级」）
        "base": (233, 238, 244),
        "base_off": (236, 240, 246),
        "dialog_tint": (248, 249, 251),
        "dialog_tint_off": (247, 248, 250),
        "alpha": {
            # 第 206 轮：更透一档让背景柔光透出来 —— standard 卡 128/侧 148/子 156，
            # strong 卡 82/侧 92/子 108（对比度测试仍全绿，最低值见 verify_report）
            "off": {"card": 250, "sidebar": 242, "sub": 245, "dialog": 252},
            "standard": {"card": 128, "sidebar": 148, "sub": 156, "dialog": 184},
            "strong": {"card": 82, "sidebar": 92, "sub": 108, "dialog": 154},
        },
    },
    "light_warm": {
        "dark": False,
        # 第 203 轮：暖纸白改暖米纸（#EEE7DF 级，T2 米白粉 / T3 暖杏共用；不再刺白）
        "base": (238, 231, 223),
        "base_off": (241, 234, 227),
        "dialog_tint": (247, 243, 237),
        "dialog_tint_off": (245, 240, 234),
        "alpha": {
            # 第 206 轮：与 light_neutral 同步（standard 128/148/156，strong 82/92/108）
            "off": {"card": 250, "sidebar": 242, "sub": 245, "dialog": 252},
            "standard": {"card": 128, "sidebar": 148, "sub": 156, "dialog": 184},
            "strong": {"card": 82, "sidebar": 92, "sub": 108, "dialog": 154},
        },
    },
    "carbon": {
        "dark": True,
        # 第 202 轮：暖暗碳（暖棕灰/梅子调），不再是冷石墨 (26,26,30)
        "base": (58, 46, 50),
        "base_off": (62, 49, 53),
        "dialog_tint": (54, 43, 47),
        "dialog_tint_off": (62, 49, 53),
        "alpha": {
            # 第 206 轮：深色同步再降 15~20（卡 154/100、侧 146/98、子 154/100）
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        },
    },
    "pureblack": {
        "dark": True,
        # 第 205 轮：极光 T6 从极黑改深青灰，基色不再 (14,14,16)
        "base": (28, 42, 44),
        "base_off": (29, 44, 46),
        "dialog_tint": (28, 42, 44),
        "dialog_tint_off": (29, 44, 46),
        "alpha": {
            # 第 206 轮：深色同步再降 15~20（卡 156/102、侧 148/100、子 156/104）
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 156, "sidebar": 148, "sub": 156, "dialog": 206},
            "strong": {"card": 102, "sidebar": 100, "sub": 104, "dialog": 170},
        },
    },
    "flowglass": {
        "dark": True,
        # 流光 T7：雾蓝灰玻璃基色（保持冷调氛围，不沿用 carbon 的暖梅棕）
        "base": (36, 46, 62),
        "base_off": (40, 51, 68),
        "dialog_tint": (38, 48, 64),
        "dialog_tint_off": (41, 52, 69),
        "alpha": {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        },
    },
    "graphiteglass": {
        "dark": True,
        # 石墨深灰：中性炭灰玻璃基色
        "base": (40, 41, 46),
        "base_off": (44, 45, 50),
        "dialog_tint": (39, 40, 45),
        "dialog_tint_off": (44, 45, 50),
        "alpha": {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        },
    },
    "neutral_dark": {
        "dark": True,
        # 默认深色：中性石墨灰（不偏暖梅也不偏青绿），alpha 沿用深色档位
        "base": (46, 47, 51),
        "base_off": (50, 51, 55),
        "dialog_tint": (44, 45, 49),
        "dialog_tint_off": (50, 51, 55),
        "alpha": {
            "off": {"card": 248, "sidebar": 236, "sub": 240, "dialog": 250},
            "standard": {"card": 154, "sidebar": 146, "sub": 154, "dialog": 200},
            "strong": {"card": 100, "sidebar": 98, "sub": 100, "dialog": 164},
        },
    },
}
#: 卡片上亮下淡的渐变「高光」混合比例（保留给兼容字段）
_CARD_TOP_LIFT = {"off": 0.42, "standard": 0.34, "strong": 0.30}


@dataclass
class GlassSnapshot:
    level: str
    blur: QPixmap        # 已模糊的背景（供卡片底绘制）
    card_alpha: int      # 卡片叠加的 alpha
    width: int
    height: int


def profile_kind(tokens=None):
    """从 tokens 解析玻璃 profile：优先 _GLASS_KIND，退化为 _DARK 推断。"""
    if isinstance(tokens, str) and tokens in _GLASS_PROFILES:
        return tokens
    kind = None
    if isinstance(tokens, dict):
        kind = tokens.get("_GLASS_KIND")
        if kind not in _GLASS_PROFILES:
            kind = "carbon" if tokens.get("_DARK") else DEFAULT_KIND
    return kind if kind in _GLASS_PROFILES else DEFAULT_KIND


def glass_profile(tokens=None):
    return _GLASS_PROFILES[profile_kind(tokens)]


def glass_alpha(panel, level, kind=DEFAULT_KIND):
    """某 profile / 档位 / 面板（card/sidebar/sub/dialog）的 tint alpha。"""
    if kind not in _GLASS_PROFILES:
        kind = DEFAULT_KIND
    if level not in _LEVEL_RADIUS:
        level = DEFAULT_LEVEL
    return int(_GLASS_PROFILES[kind]["alpha"][level][panel])


def blur_image(img, radius, passes=3):
    """平滑金字塔模糊（整数减半 + 连续半径余量 + 逐级放大，近似高斯）。

    复杂度 O(w*h)，每步都走 Qt SmoothTransformation（双线性/面积平均），
    无逐像素 Python 循环，1000x667 约 3~5ms。radius<=0 原样返回。
    passes 参数保留以兼容旧调用。
    """
    if radius <= 0:
        return img.copy()
    w, h = img.width(), img.height()
    if w < 2 or h < 2:
        return img.copy()
    r = float(radius)
    k = int(math.floor(math.log2(max(2.0, r))))
    cur = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    for _ in range(k):
        nw, nh = max(1, cur.width() // 2), max(1, cur.height() // 2)
        if nw < 2 or nh < 2:
            break
        cur = cur.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    # 连续半径余量：1.0~2.0 倍再缩一次（26px -> 16 * 1.625，38px -> 32 * 1.1875）
    frac = max(1.0, r / float(2 ** k))
    if frac > 1.05:
        nw = max(1, int(round(cur.width() / frac)))
        nh = max(1, int(round(cur.height() / frac)))
        if nw >= 2 and nh >= 2 and (nw != cur.width() or nh != cur.height()):
            cur = cur.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    # 逐级平滑放大回原尺寸（每级最多 x2，比一步放大更平滑、无块状）
    while cur.width() * 2 <= w or cur.height() * 2 <= h:
        nw = min(w, cur.width() * 2)
        nh = min(h, cur.height() * 2)
        if nw == cur.width() and nh == cur.height():
            break
        cur = cur.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    if cur.width() != w or cur.height() != h:
        cur = cur.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return cur.convertToFormat(QImage.Format_ARGB32)


def frost_backdrop(source, src_rect, target_w, target_h, level, dark=False,
                   fallback="#101418"):
    """把父窗口画面裁成弹窗区域的「磨砂玻璃底图」（第 200 轮引入，第 201 轮去掉提饱和）。

    - source：父窗口当前画面（QImage）；src_rect：弹窗在父窗口坐标系里的矩形；
    - 裁出后做全分辨率金字塔模糊（standard 26px / strong 38px），把底下的标题、
      按钮文字糊成柔和的色块；不再提饱和（背景已是近单色）；
    - 返回 target_w×target_h 的 ARGB32 图；off 档或无有效源返回 None。
    """
    if level not in _DIALOG_BLUR or level == "off":
        return None
    tw, th = max(1, int(target_w)), max(1, int(target_h))
    if source is None or source.isNull() or tw < 8 or th < 8:
        return None
    if not isinstance(src_rect, QRect):
        src_rect = QRect(src_rect)
    canvas = QImage(tw, th, QImage.Format_ARGB32)
    canvas.fill(QColor(fallback if isinstance(fallback, str) else "#101418"))
    p = QPainter(canvas)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.drawImage(QRect(0, 0, tw, th), source, src_rect)
    p.end()
    blurred = blur_image(canvas, _DIALOG_BLUR[level])
    return blurred.convertToFormat(QImage.Format_ARGB32)


def make_snapshot(background, level):
    """给定背景 QImage 与档位，生成 GlassSnapshot（含模糊底图 + 卡片 alpha）。"""
    if level not in _LEVEL_RADIUS:
        level = DEFAULT_LEVEL
    radius = _LEVEL_RADIUS[level]
    alpha = glass_alpha("card", level, DEFAULT_KIND)
    w, h = background.width(), background.height()
    if level == "off" or radius <= 0:
        blurred = QPixmap.fromImage(background.convertToFormat(QImage.Format_ARGB32))
    else:
        blurred = QPixmap.fromImage(
            blur_image(background, radius).convertToFormat(QImage.Format_ARGB32))
    return GlassSnapshot(level, blurred, alpha, w, h)


class GlassCache(QObject):
    """按 (宽, 高, 档位) 缓存快照；后台线程生成，ready 信号回 UI 线程。"""

    ready = Signal(object)  # GlassSnapshot

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache = {}
        self._lock = threading.Lock()
        self._building = set()

    def get(self, width, height, level):
        key = (int(width), int(height), level)
        with self._lock:
            return self._cache.get(key)

    def request(self, background, level):
        w, h = background.width(), background.height()
        key = (w, h, level)
        hit = self.get(w, h, level)
        if hit is not None:
            self.ready.emit(hit)
            return
        with self._lock:
            if key in self._building:
                return
            self._building.add(key)
        snap = background.copy()
        threading.Thread(target=self._build, args=(snap, level, key), daemon=True).start()

    def _build(self, img, level, key):
        try:
            result = make_snapshot(img, level)
        except Exception:
            result = None
        with self._lock:
            self._building.discard(key)
            if result is not None:
                self._cache[key] = result
        if result is not None:
            self.ready.emit(result)

    def invalidate_size(self):
        with self._lock:
            self._cache.clear()


def drawGlassCard(painter, rect, snapshot, card_color, radius=18):
    """UI 线程绘制玻璃卡片：圆角路径裁剪 + 模糊底 + 半透明卡片（无实线描边）。"""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setClipPath(path)
    if snapshot is not None and snapshot.level != "off":
        painter.drawPixmap(rect.toRect(), snapshot.blur)
    base = QColor(card_color)
    base.setAlpha(snapshot.card_alpha if snapshot is not None else 255)
    painter.fillPath(path, QBrush(base))
    painter.restore()


def level_alpha(level, kind=DEFAULT_KIND):
    """某档卡片 alpha（用于测试/UI 查询）。"""
    return glass_alpha("card", level, kind)


def level_radius(level):
    """某档背景模糊半径（px）。"""
    return _LEVEL_RADIUS.get(level, _LEVEL_RADIUS[DEFAULT_LEVEL])


def dialog_alpha(level, kind=DEFAULT_KIND):
    """某档二级对话框玻璃 tint alpha。"""
    return glass_alpha("dialog", level, kind)


def dialog_blur_radius(level):
    """某档二级对话框磨砂底图模糊半径（px）。"""
    return _DIALOG_BLUR.get(level, _DIALOG_BLUR[DEFAULT_LEVEL])


def _hex_to_rgb(color):
    c = color.lstrip("#")
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return (255, 255, 255)


def _rgb_css(rgb, alpha):
    r, g, b = (max(0, min(255, int(round(v)))) for v in rgb[:3])
    if alpha >= 255:
        return "rgb(%d,%d,%d)" % (r, g, b)
    return "rgba(%d,%d,%d,%d)" % (r, g, b, int(alpha))


def _material_stops(base_rgb, alpha, dark):
    """PureTune Material(tint, alpha) 的四停点（返回 [(pos, alpha, rgb), ...]）。"""
    if dark:
        spec = ((10, 10, 0.00), (2, 3, 0.24), (-6, 0, 0.64), (4, 4, 1.00))
    else:
        spec = ((20, 3, 0.00), (2, 1, 0.28), (-8, 0, 0.68), (10, 2, 1.00))
    out = []
    for da, lift, pos in spec:
        a = max(0, min(255, int(alpha) + da))
        rgb = tuple(max(0, min(255, int(c) + lift)) for c in base_rgb[:3])
        out.append((pos, a, rgb))
    return out


def _material_gradient(base_rgb, alpha, dark):
    stops = _material_stops(base_rgb, alpha, dark)
    if dark:
        direction = "x1:0,y1:0,x2:0,y2:1"
    else:
        direction = "x1:0,y1:0,x2:0.85,y2:1"
    parts = ["stop:%.2f %s" % (pos, _rgb_css(rgb, a)) for pos, a, rgb in stops]
    return "qlineargradient(%s, %s)" % (direction, ", ".join(parts))


def dialog_tint(level, tokens, ambient=None, dark=None):
    """对话框磨砂底图上的玻璃 tint -> (r, g, b, alpha)。

    照 PureTune SettingsGlassTint：
      light_neutral  off (255,255,255)/252  standard (252,253,255)/184  strong /154
      light_warm     off (250,249,246)/252  standard (253,251,248)/184  strong /154
      carbon         off (30,30,33)/250     standard (24,24,28)/200     strong /164
      pureblack      off (14,14,16)/250     standard (14,14,16)/206     strong /170
    ambient/dark 参数保留以兼容旧调用（颜色由 profile 决定）。
    """
    kind = profile_kind(tokens)
    prof = _GLASS_PROFILES[kind]
    lv = level if level in _LEVEL_RADIUS else DEFAULT_LEVEL
    rgb = prof["dialog_tint_off"] if lv == "off" else prof["dialog_tint"]
    a = prof["alpha"][lv]["dialog"]
    return tuple(rgb) + (int(a),)


def glass_qss(level, tokens, tint=None, ambient=None):
    """玻璃档位覆盖 QSS，追加到主题 QSS 末尾生效（第 201 轮抄 PureTune 参数）。

    - 面板一律无实线边框（border: none）；卡片为纯色 tint，侧栏/子卡为 Material 四停点渐变；
    - 三档差异靠 tint alpha（浅色侧栏 166/112、卡片 158/112、子卡 176/128；深色 Carbon
      164/118、172/124、172/124；PureBlack 168/124、176/128、176/130）；
    - 弹窗表面（#DialogSurface）圆角 24px，tint alpha 184/154（浅）、200/164（Carbon）、
      206/170（PureBlack），真实磨砂由 ui/dialog_frame.py 的 _DialogSurface 画。
    """
    kind = profile_kind(tokens)
    prof = _GLASS_PROFILES[kind]
    dark = bool(prof["dark"])
    lv = level if level in _LEVEL_RADIUS else DEFAULT_LEVEL
    base_off = prof["base_off"]
    base = prof["base"]
    a_card = prof["alpha"][lv]["card"]
    a_sub = prof["alpha"][lv]["sub"]

    if lv == "off":
        card_bg = _rgb_css(base_off, a_card)
        card_hover_bg = _rgb_css(base_off, a_card)
        sub_bg = _rgb_css(base_off, a_sub)
        sub_hover_bg = _rgb_css(base_off, a_sub)
    else:
        card_bg = _rgb_css(base, a_card)
        card_hover_bg = _rgb_css(base, min(255, a_card + 16))
        sub_bg = _material_gradient(base, a_sub, dark)
        sub_hover_bg = _rgb_css(base, min(255, a_sub + 14))

    dlg_tint = dialog_tint(lv, tokens)
    dlg_bg = _rgb_css(dlg_tint[:3], dlg_tint[3])

    return f"""
/* ── 玻璃效果 {level}（{kind}，无实线边框，{'off 实色档' if lv == 'off' else '半透明玻璃'}）── */
QFrame#Card {{
    background-color: {card_bg};
    border: none;
    border-radius: 20px;
}}
QFrame#ToolCard {{
    background-color: {card_bg};
    border: none;
    border-radius: 20px;
}}
QFrame#ToolCard:hover {{
    background-color: {card_hover_bg};
    border: none;
}}
QFrame#SubCard {{
    background-color: {sub_bg};
    border: none;
    border-radius: 14px;
}}
QFrame#SubCard:hover {{
    background-color: {sub_hover_bg};
    border: none;
}}
#Sidebar {{
    /* 第 203 轮：侧栏圆角玻璃由 ui/nav_bar.py Sidebar.paintEvent 抗锯齿自绘，
       QSS 这里绝不能再给 background（方角矩形会盖掉自绘圆角，off 档最明显） */
    background: transparent;
    border: none;
}}
QFrame#DialogSurface {{
    background-color: {dlg_bg};
    border: none;
    border-radius: 24px;
}}
"""
