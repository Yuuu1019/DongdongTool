# -*- coding: utf-8 -*-
"""外壳背景渲染器（第 205 轮：三段渐变 + 同色系柔光层，参考 PureTune 磨砂层次）。

每套主题的外壳背景 = 左上→右下的三段线性渐变（AMBIENT_START → MID → END）
+ 2~4 个同色系大而软的柔光/暗块（颜色从三段 AMBIENT 色与 ACCENT 低比例派生，
峰值 alpha 40~70，半径 >= 0.4×短边，边缘完整衰减到 0，第 199 轮「无角斑」不回退），
中上部偏亮、边角偏暗/柔和色晕；绝不出现多色团 / 彩虹 / 五彩斑斓，不做整体提饱和。

保留此前修复：
- 第 199 轮：直接在目标分辨率（上限 1920 宽，保持比例）生成，色斑/光晕半径不超过
  到最近边缘的距离，画布边缘只剩三段渐变本身，无裁切斑点；1/255 级极淡噪点只消色带；
  resize 由 _AmbientRoot 清旧尺寸缓存并整窗重绘。
- 第 200 轮：blur_image 平滑金字塔模糊（off 0 / standard 18 / strong 34）。
- 第 201 轮：删除 AMBIENT_BLOBS 多色云团与 boost_saturation 提饱和调用；
  _safe_blobs 只返回同色系单个极淡光晕（或空）。
"""
import math
import random
import threading

from PySide6.QtCore import Qt, QObject, Signal, QPointF
from PySide6.QtGui import (
    QImage, QPixmap, QPainter, QColor, QLinearGradient, QRadialGradient, QBrush,
)

from ui import theme

_LOCK = threading.Lock()
_ART_CACHE = {}      # (tid, w, h) -> QImage（未模糊底图）
_BLUR_CACHE = {}     # (tid, w, h, level) -> QPixmap
_PENDING = set()
_BRIDGE = None

#: 生成分辨率上限（宽）：1920 已覆盖 2K 内常见窗口；更大窗口整体缩放，仍无接缝
_MAX_BASE_W = 1920
#: 极淡颗粒噪点（黑/白 ±3/255 零均值，肉眼不可见，仅消 8bit 色带）
_DITHER_AMP = 3
_NOISE_TILES = {}


def _hex(color):
    c = color.lstrip("#")
    try:
        return QColor(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    except Exception:
        return QColor("#888888")


def _target_base_size(width, height):
    """底图分辨率 = 目标尺寸（最大宽 1920，保持比例）。不再缩到 300px 再放大。"""
    w = max(32, int(width))
    h = max(32, int(height))
    if w > _MAX_BASE_W:
        scale = _MAX_BASE_W / float(w)
        w = _MAX_BASE_W
        h = max(32, int(round(h * scale)))
    return w, h


#: 噪点幅度上限（每像素 alpha <= 6/255，满足「alpha ≤ 6/255 消色带、肉眼不可见」）
_DITHER_ALPHA_MAX = 6


def _noise_tile(seed):
    """64×64 极淡噪点 tile（预生成，平铺用）。零均值黑/白噪点，alpha ≤ 6/255。"""
    tile = _NOISE_TILES.get(seed)
    if tile is not None:
        return tile
    rng = random.Random(1000 + seed)
    n = 64
    img = QImage(n, n, QImage.Format_ARGB32)
    for y in range(n):
        for x in range(n):
            d = rng.randint(1, _DITHER_AMP)
            v = 255 if rng.getrandbits(1) else 0
            img.setPixelColor(x, y, QColor(v, v, v, d))
    _NOISE_TILES[seed] = img
    return img


#: 第 206 轮：柔光层布局 —— 3~4 个同色系、大而软的光斑/暗块，幅度比第 205 轮
#: 放大一个量级，让磨砂玻璃「有东西可透」：左上/中上提亮（lift）、右下/中下压暗
#: （shade）成对角分布，另 1~2 个同色系色晕（tint/glow）。
#: (x 比例, y 比例, 半径比例(短边), 角色, 峰值 alpha 浅/深)
#: 第 207 轮：半径先按短边比例确定（r = 短边*比例，>= 0.4×短边），再把中心
#: 夹进 [r, w-r] × [r, h-r]（中心距四边 >= 半径），保证 cx±r 在画布内、
#: 光晕在边缘完整衰减到 0（第 199 轮「无角斑」红线不回退）。旧实现用
#: r = min(短边*比例, cx, w-cx, cy, h-cy) 会把窄比例窗口的半径压到门槛以下，
#: 导致 1120×900 等窗口 4 个斑全部被跳过，只剩三段渐变。
_BLOB_LAYOUT = (
    (0.30, 0.40, 0.40, "lift",  {"light": 112, "dark": 105}),  # 左上：提亮大斑
    (0.70, 0.60, 0.40, "shade", {"light": 120, "dark": 105}),  # 右下：压暗块
    (0.70, 0.40, 0.40, "tint",  {"light": 90,  "dark": 88}),   # 右上：同色系色晕
    (0.30, 0.60, 0.40, "glow",  {"light": 86,  "dark": 84}),   # 左下：第二层柔光
)
#: 柔光半径下限（短边比例）；小于此值的布局项直接跳过（极端小画布）
_BLOB_MIN_R_RATIO = 0.4
#: 第 206 轮：柔光色明度差上限放宽到 22%（同色相、明度差 <= 22%）
_BLOB_LIGHTNESS_REL = 0.22


def _rgb_tuple(color_hex):
    c = (color_hex or "#888888").lstrip("#")
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    except Exception:
        return (136, 136, 136)


def _mix(a, b, t):
    return tuple(int(round(a[i] * (1.0 - t) + b[i] * t)) for i in range(3))


def _clamp_lightness(rgb, ref_rgb, max_rel=_BLOB_LIGHTNESS_REL):
    """把派生色按 HSV 明度（max 通道）夹到参考色 ±max_rel 比例内，保持色相与
    通道比例不变 —— 满足「同色相、明度差 <= 22%」，防止提亮/压暗过头成色团。"""
    rv = max(ref_rgb)
    v = max(rgb)
    if v <= 0 or rv <= 0:
        return (0, 0, 0)
    # lo 向上取整、hi 向下取整，保证取整后仍落在 ±max_rel 内（不因四舍五入越界）
    lo = max(1, int(math.ceil(rv * (1.0 - max_rel))))
    hi = min(255, int(math.floor(rv * (1.0 + max_rel))))
    tv = max(float(lo), min(float(hi), float(v)))
    k = tv / v
    out = [int(round(c * k)) for c in rgb]
    # 通道比例缩放后再按 max 通道复核一次，防止 round 让 max 超出 [lo, hi]
    mv = max(out)
    if mv > hi:
        out = [int(c * hi / mv) for c in out]
    elif mv < lo:
        out = [min(255, int(c * lo / max(1, mv))) for c in out]
    return tuple(out)


def _blob_rgb(spec, role):
    """柔光色派生：只从主题三段 AMBIENT 色 + ACCENT 按低比例混出（同色相，
    明度差 <= 22%），不引入彩虹/对比色。"""
    s = _rgb_tuple(spec["AMBIENT_START"])
    m = _rgb_tuple(spec["AMBIENT_MID"])
    e = _rgb_tuple(spec["AMBIENT_END"])
    acc = _rgb_tuple(spec.get("ACCENT") or spec["AMBIENT_MID"])
    dark = bool(spec.get("dark"))
    if role == "lift":      # 提亮：向白提亮一档；深色再掺一点强调色带色温
        # 第 206 轮：浅色向白提到夹紧上限附近（mid 约 238 时可到 ~255），
        # 与 shade 的暗端拉开明暗差，玻璃下才有可透的「亮区」
        base = _mix(_mix(m, s, 0.5), (255, 255, 255), 0.42 if dark else 0.85)
        rgb = _mix(base, acc, 0.08) if dark else base
        return _clamp_lightness(rgb, m)
    if role == "tint":      # 同色系色晕：中段色混少量强调色
        rgb = _mix(_mix(m, acc, 0.14), (255, 255, 255), 0.06 if dark else 0.10)
        return _clamp_lightness(rgb, m)
    if role == "shade":     # 压暗：尾段色压暗（深色向黑、浅色混一点强调色再压）
        if dark:
            # 第 206 轮：深色压暗加深到 0.70（暗区是玻璃透底的主要明暗来源）
            rgb = _mix(e, (0, 0, 0), 0.70)
        else:
            # 第 206 轮：浅色压到夹紧下限附近（end 约 228 时可到 ~178）
            rgb = _mix(_mix(e, acc, 0.16), (0, 0, 0), 0.24)
        return _clamp_lightness(rgb, e)
    # glow：起段色混少量强调色再向白提一点
    rgb = _mix(_mix(s, acc, 0.12), (255, 255, 255), 0.12)
    return _clamp_lightness(rgb, m)


def _safe_blobs(w, h, spec):
    """返回 3~4 个同色系大柔光/暗块（第 206 轮柔光层，幅度放大约一个量级）。

    半径 >= 0.4×短边、中心距四边 >= 半径（cx-r>=0 等），光晕在画布内完整
    衰减到 0，四条边与四角只剩三段渐变本身（第 199 轮「无角斑」修复不回退）。
    至少一个提亮区（lift）与一个压暗区（shade）。
    """
    short = min(w, h)
    key = "dark" if spec.get("dark") else "light"
    out = []
    for fx, fy, fr, role, alphas in _BLOB_LAYOUT:
        # r 取 min(短边*比例, w/2, h/2) 兜底；fr=0.40 时等价于 short*fr
        r = min(short * fr, w / 2.0, h / 2.0)
        if r < 8 or r < short * _BLOB_MIN_R_RATIO - 0.5:
            continue
        # 第 207 轮：先定半径，再把中心夹到画布内（中心距四边 >= r），不丢斑
        cx = min(max(w * fx, r), w - r)
        cy = min(max(h * fy, r), h - r)
        out.append((cx, cy, r, _rgb_to_hex(_blob_rgb(spec, role)), alphas[key]))
    return out


def _rgb_to_hex(rgb):
    return "#%02X%02X%02X" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _render_base(tid, w, h):
    """在目标分辨率上画未模糊底图：三段渐变 + 边缘安全柔光斑 + 极淡噪点。"""
    spec = theme.THEMES.get(tid, theme.THEMES[theme.DEFAULT_THEME])
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)

    # 1) 三段渐变（左上 -> 右下）
    g = QLinearGradient(QPointF(0, 0), QPointF(w, h))
    g.setColorAt(0.0, _hex(spec["AMBIENT_START"]))
    g.setColorAt(0.5, _hex(spec["AMBIENT_MID"]))
    g.setColorAt(1.0, _hex(spec["AMBIENT_END"]))
    p.fillRect(0, 0, w, h, QBrush(g))

    # 2) 柔光层（第 205 轮）：2~4 个同色系大而软的光斑/暗块，正弦平方衰减，
    #    边缘 alpha=0；叠加顺序按 _BLOB_LAYOUT（先提亮/色晕，再压暗，最后柔光）
    for cx, cy, r, token, alpha in _safe_blobs(w, h, spec):
        col = _hex(token)
        # 离屏绘制整圆，用径向渐变 0..1 衰减；半径已不超过到边缘距离，圆不会被裁
        p.save()
        p.setPen(Qt.NoPen)
        p.translate(cx, cy)
        p.scale(r, r)
        rg = QRadialGradient(QPointF(0.0, 0.0), 1.0)
        rgba = lambda a: QColor(col.red(), col.green(), col.blue(), int(a))
        # 正弦平方衰减：t=0 ->1, t=1 ->0 且导数 0，放大后无环状台阶
        for i in range(11):
            t = i / 10.0
            a = math.cos(t * math.pi / 2.0) ** 2
            rg.setColorAt(t, rgba(alpha * a))
        p.setBrush(QBrush(rg))
        p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)
        p.restore()

    # 3) 极淡颗粒噪点（64 平铺），肉眼不可见，只消 8bit 色带
    try:
        tile = _noise_tile(0)
        brush = QBrush(tile)
        p.fillRect(0, 0, w, h, brush)
    except Exception:
        pass
    p.end()
    return img


def _base_image(tid, width, height):
    """底图（缓存 by (tid, w, h)）。工作分辨率为原生目标分辨率；第 201 轮不再提饱和。"""
    tid = tid or theme.current_theme()
    w, h = _target_base_size(width, height)
    key = (tid, w, h)
    with _LOCK:
        hit = _ART_CACHE.get(key)
        if hit is not None:
            return hit, w, h
    img = _render_base(tid, w, h)
    with _LOCK:
        _ART_CACHE[key] = img
        # 同主题只留最新 3 个尺寸，避免拖拽窗口缓存无限增长
        keys = [k for k in _ART_CACHE if k[0] == tid and k != key]
        for k in keys[:-2]:
            _ART_CACHE.pop(k, None)
    return img, w, h


def make_art(tid=None, width=640, height=360):
    """同步生成清晰背景 QPixmap（供缩略图/测试）。"""
    from core import glass as _glass
    return QPixmap.fromImage(blurred_image(tid, width, height, "off", _glass))


def blurred_image(tid, width, height, level, glass_mod=None):
    """返回目标尺寸的 QImage（level=off 清晰；standard/strong 为平滑模糊）。"""
    from core import glass as _glass
    glass_mod = glass_mod or _glass
    tid = tid or theme.current_theme()
    if level not in glass_mod.LEVELS:
        level = glass_mod.DEFAULT_LEVEL
    tw, th = max(1, int(width)), max(1, int(height))
    base, bw, bh = _base_image(tid, tw, th)
    radius = glass_mod.level_radius(level)
    if radius <= 0:
        out = base
    else:
        # 底图是原生分辨率（或等比上限），半径按底图/目标比例换算，保证观感一致
        r = max(1.0, radius * (bw / float(tw)))
        blurred = glass_mod.blur_image(base, r)
        out = blurred
    if out.width() != tw or out.height() != th:
        out = out.scaled(tw, th, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    if out.format() != QImage.Format_ARGB32:
        out = out.convertToFormat(QImage.Format_ARGB32)
    else:
        out = out.copy()
    return out


def blurred_art(tid=None, width=1280, height=720, level="standard"):
    """同步返回模糊后的背景 QPixmap（缓存 by (tid,w,h,level)）。"""
    tid = tid or theme.current_theme()
    key = (tid, int(width), int(height), level)
    with _LOCK:
        hit = _BLUR_CACHE.get(key)
        if hit is not None:
            return hit
    img = blurred_image(tid, width, height, level)
    pix = QPixmap.fromImage(img)
    with _LOCK:
        _BLUR_CACHE[key] = pix
        for k in [k for k in _BLUR_CACHE
                  if k[0] == tid and k[3] == level and k[1:3] != key[1:3]]:
            _BLUR_CACHE.pop(k, None)
    return pix


def get_cached(tid, width, height, level):
    """只查缓存，不触发计算；未命中返回 None。"""
    key = (tid, int(width), int(height), level)
    with _LOCK:
        return _BLUR_CACHE.get(key)


def invalidate_size(width, height):
    """清掉指定尺寸（或全部其它尺寸）的模糊缓存 —— resize/全屏切换时调用，
    避免旧尺寸 pixmap 被拉伸顶替。"""
    with _LOCK:
        if width is None or height is None:
            _BLUR_CACHE.clear()
        else:
            w, h = int(width), int(height)
            for k in [k for k in _BLUR_CACHE if (k[1], k[2]) != (w, h)]:
                _BLUR_CACHE.pop(k, None)


class _Bridge(QObject):
    """后台线程 → UI 线程的快照回传桥。"""

    done = Signal(object)


def _bridge():
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = _Bridge()
        _BRIDGE.done.connect(_on_done)
    return _BRIDGE


def _on_done(payload):
    key, img = payload
    with _LOCK:
        _PENDING.discard(key)
        if img is not None:
            _BLUR_CACHE[key] = QPixmap.fromImage(img)
            for k in [k for k in _BLUR_CACHE
                      if k[0] == key[0] and k[3] == key[3] and k[1:3] != key[1:3]]:
                _BLUR_CACHE.pop(k, None)


def request_async(tid, width, height, level):
    """后台线程预烘焙并存入缓存；完成后通过 done 信号通知 UI 线程。"""
    tid = tid or theme.current_theme()
    key = (tid, int(width), int(height), level)
    with _LOCK:
        if key in _BLUR_CACHE or key in _PENDING:
            return False
        _PENDING.add(key)

    def work():
        img = None
        try:
            img = blurred_image(tid, width, height, level)
        except Exception:
            img = None
        try:
            _bridge().done.emit((key, img))
        except Exception:
            pass

    threading.Thread(target=work, daemon=True).start()
    return True


def clear_blur_cache():
    with _LOCK:
        _BLUR_CACHE.clear()
        _ART_CACHE.clear()
        _PENDING.clear()


class ArtCache(QObject):
    """兼容旧接口：后台生成纹理，ready 信号回 UI 线程。"""

    ready = Signal(object)  # (tid, QPixmap)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._size = (640, 360)
        self._bridge = _bridge()
        self._bridge.done.connect(self._relay)

    def set_size(self, w, h):
        self._size = (int(w), int(h))

    def request(self, tid=None, level="off"):
        tid = tid or theme.current_theme()
        p = blurred_art(tid, self._size[0], self._size[1], level)
        self.ready.emit((tid, p))

    def _relay(self, payload):
        key, img = payload
        if img is not None:
            self.ready.emit((key[0], QPixmap.fromImage(img)))

    def get(self, tid=None):
        tid = tid or theme.current_theme()
        return get_cached(tid, self._size[0], self._size[1], "off")

    def clear(self):
        clear_blur_cache()
