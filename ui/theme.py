"""设计令牌（Design Tokens）——全项目唯一的视觉常量来源。

第 198 轮界面视觉重做：六套主题（4 浅 2 深）+ 三段渐变外壳 + 玻璃三档。

结构：
- THEMES：六套色板（T1..T6），每套含背景三段渐变、卡片/侧栏/输入框底色、
  主/次/弱文字、强调色族（含 ACCENT_ON 实底上的文字色）、语义色（OK/WARN/DANGER
  及其 _ON）、玻璃 tint 与浅/深标记。
- TOKENS：QXxx 占位符表，styles.qss 通过 `$NAME` 注入；键集合与
  tests/test_theme.py 的 PX_TOKENS ∪ RAW_TOKENS 精确一致。
- apply_theme(name)：一次把模块常量 + TOKENS + 渐变/tint 全部同步为指定主题。
- apply_theme_to_app(name)：apply_theme + 重推全局 QSS + 刷新动态内联样式 +
  重绘所有自绘控件。
- apply_glass_to_app(level)：清 QSS 缓存 + 重推 QSS（含玻璃覆盖片段）+ 重绘。
- dyn_style(widget, fn) / tone(widget, ...)：把「随主题变化的内联样式」登记为
  函数，换主题时统一重算，避免旧色残留在页面上。
"""

import sys

# ── 圆角（大圆角 + 柔边是这一轮的主视觉语言） ──
R_CARD = 22        # 卡片（流光版：22 圆角，抗锯齿自绘见 ui/frost.py）
R_INNER = 14       # 卡片内的子容器 / 列表
R_BTN = 12         # 按钮
R_INPUT = 12       # 输入框 / 下拉框
R_PILL = 999       # 胶囊标签

# ── 间距 ──
PAGE_X = 26        # 页面左右留白
PAGE_Y = 24        # 页面上下留白
GAP = 18           # 卡片之间 / 主要分区之间
GAP_S = 8          # 同一分区内的元素间距
GAP_XS = 6         # 标题与副标题之间
CARD_PAD_X = 22    # 卡片内左右内边距
CARD_PAD_Y = 18    # 卡片内上下内边距

# ── 尺寸 ──
MAX_CONTENT_WIDTH = 960   # 内容列最大宽度（超宽窗口下保持居中、不被拉散）
BTN_H = 34                # 标准按钮高度
BTN_H_LARGE = 38          # 主操作按钮高度
INPUT_H = 34              # 输入控件高度
LABEL_COL_W = 92          # 表单标签列固定宽度
ICON_S = 18               # 行内图标

# ── 字体 ──
FONT_FAMILY = '"Microsoft YaHei UI", "Segoe UI Variable Text", "Segoe UI", "PingFang SC"'
FS_TITLE = 30
FS_CARD_TITLE = 15
FS_BODY = 13
FS_SMALL = 12
FS_TINY = 11


# ══════════════════════════════════════════════════════════
# 颜色工具
# ══════════════════════════════════════════════════════════
def _hex_to_rgb(color):
    c = color.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _rgb_to_hex(rgb):
    return "#%02X%02X%02X" % tuple(
        max(0, min(255, int(round(v * 255)))) for v in rgb
    )


def _mix(c1, c2, t):
    """线性混合两个 hex 色，t=0 取 c1，t=1 取 c2。"""
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    return _rgb_to_hex((r1 + (r2 - r1) * t,
                        g1 + (g2 - g1) * t,
                        b1 + (b2 - b1) * t))


def _lighten(color, amount):
    r, g, b = _hex_to_rgb(color)
    return _rgb_to_hex((r + (1 - r) * amount,
                        g + (1 - g) * amount,
                        b + (1 - b) * amount))


def _darken(color, amount):
    r, g, b = _hex_to_rgb(color)
    return _rgb_to_hex((r * (1 - amount), g * (1 - amount), b * (1 - amount)))


def _relative_luminance(color):
    def lin(v):
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_to_rgb(color)
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_ratio(c1, c2):
    l1, l2 = _relative_luminance(c1), _relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def pick_on_color(bg, light="#FFFFFF", dark="#101418"):
    """在实底 bg 上选可读文字色：白字达标用白，否则用深色。"""
    return light if contrast_ratio(light, bg) >= 4.5 else dark


def rgba(color, alpha):
    """'#RRGGBB' + 0~255 alpha -> 'rgba(r,g,b,a)'（QSS 用）。"""
    c = color.lstrip("#")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return "rgba(%d,%d,%d,%d)" % (r, g, b, int(alpha))


# ══════════════════════════════════════════════════════════
# 八套主题：左侧「默认浅色 / 默认深色」+ 六套风格主题
# ══════════════════════════════════════════════════════════
# 5 浅（默认浅色 + 晴岚 / 暖粉 / 暖杏 / 鸢尾）+ 3 深（默认深色 + 夜航 / 极光）。
# 第 203 轮统一质感（向用户满意的夜航 T5 学习）：一个色温体系、低饱和、
# 背景→卡片只差一级明度、卡片是带色纸而不是近白、强调色只做点睛。
# 每套只写「身份色」：三段背景渐变、卡片/侧栏/输入/悬停底、主/次/弱文字、
# 强调色族、语义色与 _ON、玻璃 tint。其余控件细节色由 _build_theme_tokens 派生，
# 保证派生后任意主题的正文/次级/强调文字对比度都 >= 4.5（test_text_contrast 锁定）。
THEMES = {
    "D1": {
        "name_zh": "默认浅色", "name_en": "Default Light", "dark": False,
        # 中性灰白：不偏暖不偏紫的默认浅色，强调色用 Windows 蓝
        "AMBIENT_START": "#E4E9F0", "AMBIENT_MID": "#EDF1F6", "AMBIENT_END": "#DDE4EC",
        "BG_APP": "#E9EDF2", "BG_SIDEBAR": "#F7F9FB", "BG_CARD": "#F2F5F8",
        "BG_CARD_HOVER": "#E8EDF3", "BG_INPUT": "#E6EBF1",
        "BORDER": "#C3CBD6", "BORDER_SOFT": "#D5DCE5",
        "TEXT": "#1B1F25", "TEXT_MUTED": "#4B535E", "TEXT_DIM": "#56606C",
        "ACCENT": "#0067C0", "ACCENT_HOVER": "#005BA8", "ACCENT_PRESS": "#004E91",
        "ACCENT_SOFT": "#D6E7F7", "ACCENT_LINE": "#9BC1E5", "ACCENT_TEXT": "#00539B",
        "ACCENT_ON": "#FFFFFF",
        "OK": "#0B6E36", "OK_ON": "#FFFFFF",
        "WARN": "#8A4E00", "WARN_ON": "#FFFFFF",
        "DANGER": "#B82828", "DANGER_ON": "#FFFFFF",
        "GLASS_TINT": "rgba(238,242,247,232)",
        "GLASS_KIND": "light_neutral",
    },
    "D2": {
        "name_zh": "默认深色", "name_en": "Default Dark", "dark": True,
        # 中性石墨灰：不偏暖梅也不偏青，强调色用 Windows 深色蓝
        "AMBIENT_START": "#2B2F36", "AMBIENT_MID": "#22262C", "AMBIENT_END": "#191C21",
        "BG_APP": "#1D2025", "BG_SIDEBAR": "#24282E", "BG_CARD": "#2C3037",
        "BG_CARD_HOVER": "#353A42", "BG_INPUT": "#16181C",
        "BORDER": "#4A505B", "BORDER_SOFT": "#333942",
        "TEXT": "#F4F7FA", "TEXT_MUTED": "#C7CDD6", "TEXT_DIM": "#A9B0BB",
        "ACCENT": "#4CC2FF", "ACCENT_HOVER": "#6FD0FF", "ACCENT_PRESS": "#38B0EE",
        "ACCENT_SOFT": "#1B3A4D", "ACCENT_LINE": "#2F6D8A", "ACCENT_TEXT": "#9AD9FF",
        "ACCENT_ON": "#04232F",
        "OK": "#6FD69A", "OK_ON": "#052012",
        "WARN": "#F0B45F", "WARN_ON": "#2A1800",
        "DANGER": "#FF8C86", "DANGER_ON": "#33100D",
        "GLASS_TINT": "rgba(44,46,52,220)",
        "GLASS_KIND": "neutral_dark",
    },
    "T1": {
        "name_zh": "晴岚", "name_en": "Zephyr", "dark": False,
        # 第 203 轮：蓝灰改柔雾纸感（向夜航学习：背景→卡片只差一级明度、卡片带蓝灰纸色、
        # 强调蓝收敛为不刺眼的钢蓝 #2361A6），不再是近白的冷纸
        "AMBIENT_START": "#D5DDE8", "AMBIENT_MID": "#DEE5EE", "AMBIENT_END": "#D1D9E4",
        "BG_APP": "#DCE2EB", "BG_SIDEBAR": "#F4F6FA", "BG_CARD": "#E8EBF1",
        "BG_CARD_HOVER": "#DFE4EB", "BG_INPUT": "#E1E6ED",
        "BORDER": "#BEC8D4", "BORDER_SOFT": "#CFD7E0",
        "TEXT": "#1C2026", "TEXT_MUTED": "#4A505A", "TEXT_DIM": "#555B66",
        "ACCENT": "#2361A6", "ACCENT_HOVER": "#1D538D", "ACCENT_PRESS": "#184575",
        "ACCENT_SOFT": "#D3DEEB", "ACCENT_LINE": "#9DB2CC", "ACCENT_TEXT": "#1A4C85",
        "ACCENT_ON": "#FFFFFF",
        "OK": "#0B6E36", "OK_ON": "#FFFFFF",
        "WARN": "#8A4E00", "WARN_ON": "#FFFFFF",
        "DANGER": "#B82828", "DANGER_ON": "#FFFFFF",
        "GLASS_TINT": "rgba(233,238,244,232)",
        "GLASS_KIND": "light_neutral",
    },
    "T2": {
        "name_zh": "暖粉", "name_en": "Rose", "dark": False,
        # 第 203 轮：改「米白粉」（用户反馈上一版太亮太粉）——低饱和奶油米白带一丝暖粉，
        # 色相 R-B 差控制在 20~30 内；卡片是暖米纸 #F2ECE7 不是粉白；玫瑰强调收敛为 #BE2748
        "AMBIENT_START": "#F3E4E0", "AMBIENT_MID": "#F1E5E1", "AMBIENT_END": "#EBDAD6",
        "BG_APP": "#EEE1DD", "BG_SIDEBAR": "#F7F3EF", "BG_CARD": "#F2ECE7",
        "BG_CARD_HOVER": "#EDE4DE", "BG_INPUT": "#EDE3DE",
        "BORDER": "#DAC5BE", "BORDER_SOFT": "#E6D5CF",
        "TEXT": "#241F1F", "TEXT_MUTED": "#5A504E", "TEXT_DIM": "#655A58",
        "ACCENT": "#BE2748", "ACCENT_HOVER": "#A6213E", "ACCENT_PRESS": "#8F1C35",
        "ACCENT_SOFT": "#F5DAE0", "ACCENT_LINE": "#E3A5B1", "ACCENT_TEXT": "#9A1D3A",
        "ACCENT_ON": "#FFFFFF",
        "OK": "#0B6E36", "OK_ON": "#FFFFFF",
        "WARN": "#8A4E00", "WARN_ON": "#FFFFFF",
        "DANGER": "#B82828", "DANGER_ON": "#FFFFFF",
        "GLASS_TINT": "rgba(238,231,223,232)",
        "GLASS_KIND": "light_warm",
    },
    "T3": {
        "name_zh": "暖杏", "name_en": "Apricot", "dark": False,
        # 第 203 轮：向夜航暖感靠拢——暖米/浅杏低饱和底，卡片暖纸色 #EFE4DA（非近白），
        # 橙棕强调收敛为 #8F4C1D；正文改暖深棕灰
        "AMBIENT_START": "#EDD9CA", "AMBIENT_MID": "#EAD8C9", "AMBIENT_END": "#E1CBB9",
        "BG_APP": "#E9D8C9", "BG_SIDEBAR": "#F7F3EF", "BG_CARD": "#EFE4DA",
        "BG_CARD_HOVER": "#E6D7CA", "BG_INPUT": "#E8DBD0",
        "BORDER": "#D5C0AE", "BORDER_SOFT": "#E1D0C0",
        "TEXT": "#231E1A", "TEXT_MUTED": "#5A5046", "TEXT_DIM": "#645A50",
        "ACCENT": "#8F4C1D", "ACCENT_HOVER": "#7A4018", "ACCENT_PRESS": "#683614",
        "ACCENT_SOFT": "#EDD5BD", "ACCENT_LINE": "#D2A679", "ACCENT_TEXT": "#7A3D14",
        "ACCENT_ON": "#FFFFFF",
        "OK": "#15602A", "OK_ON": "#FFFFFF",
        "WARN": "#7E4200", "WARN_ON": "#FFFFFF",
        "DANGER": "#A6241F", "DANGER_ON": "#FFFFFF",
        "GLASS_TINT": "rgba(238,231,223,232)",
        "GLASS_KIND": "light_warm",
    },
    "T4": {
        "name_zh": "鸢尾", "name_en": "Iris", "dark": False,
        # 第 203 轮：高饱和淡紫改灰柔雾紫纸色（卡片带紫灰 #E9E5EE 不是白），
        # 强调紫收敛为 #6350A8，整体低对比同色温
        "AMBIENT_START": "#DED8E6", "AMBIENT_MID": "#E2DCE9", "AMBIENT_END": "#D6D0DF",
        "BG_APP": "#E0DBE6", "BG_SIDEBAR": "#F4F6FA", "BG_CARD": "#E9E5EE",
        "BG_CARD_HOVER": "#E0DAE6", "BG_INPUT": "#E2DDE8",
        "BORDER": "#C4BCD2", "BORDER_SOFT": "#D3CCDF",
        "TEXT": "#1E1B24", "TEXT_MUTED": "#514C5A", "TEXT_DIM": "#5B5665",
        "ACCENT": "#6350A8", "ACCENT_HOVER": "#564592", "ACCENT_PRESS": "#493B7C",
        "ACCENT_SOFT": "#DDD7EC", "ACCENT_LINE": "#B4A8D0", "ACCENT_TEXT": "#4A3A86",
        "ACCENT_ON": "#FFFFFF",
        "OK": "#0D5F3D", "OK_ON": "#FFFFFF",
        "WARN": "#7C4300", "WARN_ON": "#FFFFFF",
        "DANGER": "#A62430", "DANGER_ON": "#FFFFFF",
        "GLASS_TINT": "rgba(233,238,244,232)",
        "GLASS_KIND": "light_neutral",
    },
    "T5": {
        "name_zh": "夜航", "name_en": "Nightflight", "dark": True,
        # 第 202 轮：改暖暗（暖棕灰 / 梅子调，按 PureTune 暗色截图取色：
        # 侧栏 ~#47383D、卡片 ~#3F2F32、背景 ~#432D30、强调 ~#FA2D48）
        "AMBIENT_START": "#46353A", "AMBIENT_MID": "#33272B", "AMBIENT_END": "#231D20",
        "BG_APP": "#231C1F", "BG_SIDEBAR": "#32282C", "BG_CARD": "#3A2E32",
        "BG_CARD_HOVER": "#45373B", "BG_INPUT": "#2E2529",
        "BORDER": "#5A464C", "BORDER_SOFT": "#3E3034",
        "TEXT": "#FFFFFF", "TEXT_MUTED": "#D6C9CC", "TEXT_DIM": "#B8A9AC",
        "ACCENT": "#FA2D48", "ACCENT_HOVER": "#FF4D63", "ACCENT_PRESS": "#ED2A45",
        "ACCENT_SOFT": "#52262E", "ACCENT_LINE": "#8A3C49", "ACCENT_TEXT": "#FFB3BC",
        "ACCENT_ON": "#140A0D",
        "OK": "#6FD48F", "OK_ON": "#052012",
        "WARN": "#F2B45C", "WARN_ON": "#2A1800",
        "DANGER": "#FF8A80", "DANGER_ON": "#33100D",
        "GLASS_TINT": "rgba(58,46,50,220)",
        "GLASS_KIND": "carbon",
    },
    "T6": {
        "name_zh": "极光", "name_en": "Aurora", "dark": True,
        # 第 205 轮：极黑（#000~#171C1C）太暗像黑屏，向夜航 T5 学层次——
        # 深青灰带绿意（不再近纯黑）、底→卡只差一级明度、卡片带青灰不是死黑、
        # 文字柔青白、强调青 #41CDB9 -> #3BC0AC 略收敛。
        "AMBIENT_START": "#16282A", "AMBIENT_MID": "#101D1F", "AMBIENT_END": "#0A1314",
        "BG_APP": "#131E20", "BG_SIDEBAR": "#1C2B2E", "BG_CARD": "#24383A",
        "BG_CARD_HOVER": "#2B4245", "BG_INPUT": "#0F1A1C",
        "BORDER": "#3B5457", "BORDER_SOFT": "#2A3D40",
        "TEXT": "#EEF6F4", "TEXT_MUTED": "#B4C8C5", "TEXT_DIM": "#9EB6B2",
        "ACCENT": "#3BC0AC", "ACCENT_HOVER": "#54D2C0", "ACCENT_PRESS": "#2EAD9A",
        "ACCENT_SOFT": "#16423F", "ACCENT_LINE": "#2B6B66", "ACCENT_TEXT": "#8EE8DB",
        "ACCENT_ON": "#032120",
        "OK": "#6FD69A", "OK_ON": "#052012",
        "WARN": "#F0B45F", "WARN_ON": "#2A1800",
        "DANGER": "#FF8C86", "DANGER_ON": "#33100D",
        "GLASS_TINT": "rgba(28,42,44,220)",
        "GLASS_KIND": "pureblack",
    },
    "T7": {
        "name_zh": "流光沉浸", "name_en": "Lumina Immersive", "dark": True,
        # 流光指挥台：低饱和雾蓝氛围 + 深炭灰卡片 + 绯红点睛；
        # 玻璃基色使用独立 flowglass，不沿用暖梅 carbon。
        "AMBIENT_START": "#42576B", "AMBIENT_MID": "#3A5068", "AMBIENT_END": "#31445D",
        "BG_APP": "#1A2432", "BG_SIDEBAR": "#243850", "BG_CARD": "#1E222D",
        "BG_CARD_HOVER": "#292D3B", "BG_INPUT": "#151A24",
        "BORDER": "#3B475C", "BORDER_SOFT": "#2B3649",
        "TEXT": "#F7F9FC", "TEXT_MUTED": "#CBD5E4", "TEXT_DIM": "#C0CCDC",
        "ACCENT": "#FA2D48", "ACCENT_HOVER": "#FF4D63", "ACCENT_PRESS": "#ED2A45",
        "ACCENT_SOFT": "#48212B", "ACCENT_LINE": "#8A3C49", "ACCENT_TEXT": "#FFB3BC",
        "ACCENT_ON": "#140A0D",
        "OK": "#72D69B", "OK_ON": "#062211",
        "WARN": "#F0B45F", "WARN_ON": "#2A1800",
        "DANGER": "#FFA099", "DANGER_ON": "#33100D",
        "GLASS_TINT": "rgba(32,42,58,226)",
        "GLASS_KIND": "flowglass",
    },
    "T8": {
        "name_zh": "石墨深灰", "name_en": "Graphite", "dark": True,
        # 石墨深灰（用户旧称石灰深灰）：中性炭灰 + 亮蓝强调
        "AMBIENT_START": "#26262A", "AMBIENT_MID": "#17171A", "AMBIENT_END": "#0E0E10",
        "BG_APP": "#1C1D21", "BG_SIDEBAR": "#24252A", "BG_CARD": "#2A2B31",
        "BG_CARD_HOVER": "#34363D", "BG_INPUT": "#16171B",
        "BORDER": "#494C56", "BORDER_SOFT": "#33353D",
        "TEXT": "#F7F9FC", "TEXT_MUTED": "#C7CEDB", "TEXT_DIM": "#B9C2D2",
        "ACCENT": "#52A1FF", "ACCENT_HOVER": "#77B7FF", "ACCENT_PRESS": "#3F91F2",
        "ACCENT_SOFT": "#1C3554", "ACCENT_LINE": "#345E90", "ACCENT_TEXT": "#A9D3FF",
        "ACCENT_ON": "#061A2E",
        "OK": "#72D69B", "OK_ON": "#062211",
        "WARN": "#F0B45F", "WARN_ON": "#2A1800",
        "DANGER": "#FFA099", "DANGER_ON": "#33100D",
        "GLASS_TINT": "rgba(38,40,46,226)",
        "GLASS_KIND": "graphiteglass",
    },
}
DEFAULT_THEME_IDS = ["D1", "D2"]
STYLE_THEME_ORDER = ["T1", "T2", "T3", "T4", "T7", "T8", "T5", "T6"]
THEME_ORDER = DEFAULT_THEME_IDS + STYLE_THEME_ORDER
DEFAULT_THEME = "T7"

#: 直接来自 THEMES 的颜色 token（其余细节色由派生规则生成）
_CORE_COLOR_KEYS = (
    "BG_APP", "BG_SIDEBAR", "BG_CARD", "BG_CARD_HOVER", "BG_INPUT",
    "BORDER", "BORDER_SOFT", "TEXT", "TEXT_MUTED", "TEXT_DIM",
    "ACCENT", "ACCENT_HOVER", "ACCENT_PRESS", "ACCENT_SOFT",
    "ACCENT_LINE", "ACCENT_TEXT", "ACCENT_ON",
    "OK", "OK_ON", "WARN", "WARN_ON", "DANGER", "DANGER_ON",
)

#: 派生细节色（键集合固定，值由 _derive_aux 计算）
_AUX_KEYS = (
    "BORDER_HOVER", "BORDER_FOCUS", "DIVIDER",
    "BG_BTN", "BG_BTN_HOVER", "BG_DISABLED", "TEXT_DISABLED",
    "BORDER_DISABLED", "SELECTION_BG", "BG_EDITOR",
    "SCROLL_HANDLE", "SCROLL_HANDLE_HOVER",
    "WARN_CARD_BG", "WARN_CARD_BORDER",
    "DANGER_LINE", "DANGER_HOVER_BG", "DANGER_HOVER_LINE", "DANGER_TEXT_HOVER",
)


def _derive_aux(spec):
    """从主题身份色派生控件细节色（浅/深两套混合比例）。"""
    dark = bool(spec["dark"])
    card = spec["BG_CARD"]
    text = spec["TEXT"]
    if not dark:
        return {
            "BORDER_HOVER": _mix(spec["BORDER"], text, 0.18),
            "BORDER_FOCUS": spec["ACCENT"],
            "DIVIDER": _mix(card, text, 0.07),
            "BG_BTN": _mix(card, text, 0.045),
            "BG_BTN_HOVER": _mix(card, text, 0.09),
            "BG_DISABLED": _mix(card, spec["BG_INPUT"], 0.6),
            "TEXT_DISABLED": _mix(spec["TEXT_DIM"], card, 0.5),
            "BORDER_DISABLED": spec["BORDER_SOFT"],
            "SELECTION_BG": spec["ACCENT_SOFT"],
            "BG_EDITOR": spec["BG_INPUT"],
            "SCROLL_HANDLE": _mix(card, text, 0.16),
            "SCROLL_HANDLE_HOVER": _mix(card, text, 0.28),
            "WARN_CARD_BG": _mix(card, spec["WARN"], 0.08),
            "WARN_CARD_BORDER": _mix(card, spec["WARN"], 0.28),
            "DANGER_LINE": _mix(card, spec["DANGER"], 0.34),
            "DANGER_HOVER_BG": _mix(card, spec["DANGER"], 0.10),
            "DANGER_HOVER_LINE": _mix(card, spec["DANGER"], 0.55),
            "DANGER_TEXT_HOVER": _darken(spec["DANGER"], 0.08),
        }
    return {
        "BORDER_HOVER": _mix(spec["BORDER"], text, 0.18),
        "BORDER_FOCUS": spec["ACCENT"],
        "DIVIDER": _mix(card, text, 0.10),
        "BG_BTN": _mix(card, text, 0.05),
        "BG_BTN_HOVER": _mix(card, text, 0.10),
        "BG_DISABLED": spec["BG_INPUT"],
        "TEXT_DISABLED": _mix(spec["TEXT_DIM"], card, 0.45),
        "BORDER_DISABLED": spec["BORDER_SOFT"],
        "SELECTION_BG": spec["ACCENT_SOFT"],
        "BG_EDITOR": spec["BG_INPUT"],
        "SCROLL_HANDLE": _mix(card, text, 0.18),
        "SCROLL_HANDLE_HOVER": _mix(card, text, 0.30),
        "WARN_CARD_BG": _mix(card, spec["WARN"], 0.12),
        "WARN_CARD_BORDER": _mix(card, spec["WARN"], 0.35),
        "DANGER_LINE": _mix(card, spec["DANGER"], 0.40),
        "DANGER_HOVER_BG": _mix(card, spec["DANGER"], 0.14),
        "DANGER_HOVER_LINE": _mix(card, spec["DANGER"], 0.60),
        "DANGER_TEXT_HOVER": spec["DANGER"],
    }


def _build_theme_tokens(name):
    """把一套主题展开成完整颜色 token 字典，并返回 (tokens, ambient, dark, tint)。"""
    spec = THEMES.get(name)
    if spec is None:
        spec = THEMES[DEFAULT_THEME]
        name = DEFAULT_THEME
    spec = THEMES[name]
    out = {k: spec[k] for k in _CORE_COLOR_KEYS}
    out.update(_derive_aux(spec))
    # 卡片顶部高光色（上亮下淡渐变）：浅色向白提亮 42%，深色向白提亮 6%
    out["CARD_TOP"] = _lighten(spec["BG_CARD"], 0.42 if not spec["dark"] else 0.06)
    # 实心对话框表面（不透明合成色）：卡片色与背景终色/玻璃 tint 混合，绝不透底
    if spec["dark"]:
        out["DIALOG_SOLID"] = _mix(spec["BG_CARD"], "#FFFFFF", 0.05)
    else:
        out["DIALOG_SOLID"] = _mix(spec["BG_CARD"], spec["AMBIENT_END"], 0.10)
    ambient = (spec["AMBIENT_START"], spec["AMBIENT_MID"], spec["AMBIENT_END"])
    return out, ambient, bool(spec["dark"]), spec["GLASS_TINT"]


# 初始化为默认主题的模块常量（TOKENS 在下面引用这些名字）
_BOOT = _build_theme_tokens(DEFAULT_THEME)[0]
globals().update(_BOOT)


def _project_root():
    # 本文件位于 ui/ 下，根目录为上一级
    import os
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# 复选框勾选标记（16px 白色对勾，随主题色底一起显示）
# ★ 路径必须转成正斜杠并加引号：项目路径含空格/中文时 QSS 的 url() 会解析失败
_CHECK_PNG = _project_root().replace("\\", "/") + "/res/check_16.png"
CHECK_ICON = f'"{_CHECK_PNG}"'

# QSS 占位符表：value 会被 string.Template 注入 styles.qss
_INIT_COLORS = dict(_BOOT)
TOKENS = {
    "CHECK_ICON": CHECK_ICON,
    "FONT_FAMILY": FONT_FAMILY,
    "R_CARD": f"{R_CARD}px",
    "R_INNER": f"{R_INNER}px",
    "R_BTN": f"{R_BTN}px",
    "R_INPUT": f"{R_INPUT}px",
    "R_PILL": f"{R_PILL}px",
    "GAP_S": f"{GAP_S}px",
    "CARD_PAD_X": f"{CARD_PAD_X}px",
    "CARD_PAD_Y": f"{CARD_PAD_Y}px",
    "BTN_H": f"{BTN_H}px",
    "INPUT_H": f"{INPUT_H}px",
    "FS_TITLE": f"{FS_TITLE}px",
    "FS_CARD_TITLE": f"{FS_CARD_TITLE}px",
    "FS_BODY": f"{FS_BODY}px",
    "FS_SMALL": f"{FS_SMALL}px",
    "FS_TINY": f"{FS_TINY}px",
}
TOKENS.update(_INIT_COLORS)


def load_stylesheet(path):
    """读取 QSS 并用 TOKENS 填充 `$NAME` 占位符。

    用 string.Template 而不是 str.format：QSS 里全是 `{}`，
    format 会把每条规则都当成占位符而炸掉。`safe_substitute` 保证
    未知变量原样保留（不会因为漏一个 token 整个皮肤失效）。
    """
    from string import Template
    with open(path, "r", encoding="utf-8") as f:
        return Template(f.read()).safe_substitute(TOKENS)


# ══════════════════════════════════════════════════════════
# 强调色（侧栏色板）——保留，派生随主题明暗自适应
# ══════════════════════════════════════════════════════════
ACCENT_PRESETS = [
    ("#0A84FF", "nav.accent.blue"),
    ("#8B5CF6", "nav.accent.purple"),
    ("#0FB9A6", "nav.accent.teal"),
    ("#34C759", "nav.accent.green"),
    ("#FF9F0A", "nav.accent.orange"),
    ("#FF375F", "nav.accent.pink"),
]
DEFAULT_ACCENT = THEMES[DEFAULT_THEME]["ACCENT"]


def _is_dark():
    return bool(THEMES.get(_CURRENT_THEME, THEMES[DEFAULT_THEME])["dark"])


def _ensure_contrast(fg, bg, lighten_first=False, min_ratio=4.5):
    """在保持色相的前提下，逐步drift fg 直到与 bg 对比度 >= min_ratio。"""
    cur = fg
    for i in range(1, 8):
        if contrast_ratio(cur, bg) >= min_ratio:
            return cur
        if lighten_first:
            cur = _lighten(fg, 0.08 * i)
        else:
            cur = _darken(fg, 0.06 * i)
    return cur


def accent_tokens(base):
    """从主色派生整个 accent 家族，返回 {token 名: 颜色}。

    浅色主题：SOFT 是淡底、TEXT 是深色强调、ON 按亮度选白/深；
    深色主题：SOFT 是暗底、TEXT 是提亮强调、ON 选深/白。
    """
    dark = _is_dark()
    card = THEMES.get(_CURRENT_THEME, THEMES[DEFAULT_THEME])["BG_CARD"]
    if dark:
        soft = _mix(base, card, 0.78)
        line = _mix(base, card, 0.52)
        accent_text = _ensure_contrast(_lighten(base, 0.42), soft, lighten_first=True)
        hover = _lighten(base, 0.16)
        press = _darken(base, 0.14)
    else:
        soft = _mix(base, card, 0.86)
        line = _mix(base, card, 0.50)
        accent_text = _ensure_contrast(base, soft, lighten_first=False)
        hover = _darken(base, 0.08)
        press = _darken(base, 0.18)
    return {
        "ACCENT": base,
        "ACCENT_HOVER": hover,
        "ACCENT_PRESS": press,
        "ACCENT_SOFT": soft,
        "ACCENT_LINE": line,
        "ACCENT_TEXT": accent_text,
        "ACCENT_ON": pick_on_color(base, "#FFFFFF", "#101418"),
    }


def apply_accent(base):
    """切换主色：同步模块常量与 QSS 令牌表，返回派生出的 token 字典。"""
    global ACCENT, ACCENT_HOVER, ACCENT_PRESS, ACCENT_SOFT, ACCENT_LINE
    global ACCENT_TEXT, ACCENT_ON
    if not base or not isinstance(base, str) or len(base) != 7 or not base.startswith("#"):
        base = DEFAULT_ACCENT
    tokens = accent_tokens(base)
    for key, val in tokens.items():
        globals()[key] = val
    TOKENS.update(tokens)
    return tokens


#: QSS 按 (主题, 玻璃档, accent 族) 组合缓存。
_QSS_CACHE = {}


def _current_glass_level():
    try:
        from core import glass as _glass
        from core.config import Config as _Config
        lvl = str(_Config.get("glass_level", _glass.DEFAULT_LEVEL) or _glass.DEFAULT_LEVEL)
        return lvl if lvl in _glass.LEVELS else _glass.DEFAULT_LEVEL
    except Exception:
        return "standard"


def reload_stylesheet(use_cache=True):
    """重新读 styles.qss + 当前 TOKENS + 玻璃覆盖片段；换色/换玻璃档后调用。"""
    import os
    key = (
        _CURRENT_THEME,
        _current_glass_level(),
        TOKENS.get("ACCENT", ""), TOKENS.get("ACCENT_HOVER", ""),
        TOKENS.get("ACCENT_PRESS", ""), TOKENS.get("ACCENT_SOFT", ""),
        TOKENS.get("ACCENT_LINE", ""), TOKENS.get("ACCENT_TEXT", ""),
        TOKENS.get("ACCENT_ON", ""),
    )
    if use_cache and key in _QSS_CACHE:
        return _QSS_CACHE[key]
    path = os.path.join(_project_root(), "styles.qss")
    if not os.path.exists(path):
        return ""
    qss = load_stylesheet(path)
    try:
        from core import glass as _glass
        _level = _current_glass_level()
        _tk = dict(TOKENS)
        _tk["GLASS_TINT"] = GLASS_TINT
        _tk["_DARK"] = THEMES.get(_CURRENT_THEME, THEMES[DEFAULT_THEME])["dark"]
        _tk["_GLASS_KIND"] = current_glass_kind()
        _extra = _glass.glass_qss(_level, _tk, tint=GLASS_TINT, ambient=AMBIENT_COLORS)
        if _extra:
            qss = qss + "\n" + _extra
    except Exception:
        pass
    if use_cache:
        _QSS_CACHE[key] = qss
    return qss


#: 上一次真正推给 QApplication 的 QSS。同 QSS 跳过 setStyleSheet。
_LAST_APPLIED_QSS = None


def _push_qss(app=None):
    """把当前样式表推给 QApplication；读不到 qss 时保持原样不清空。"""
    global _LAST_APPLIED_QSS
    from PySide6.QtWidgets import QApplication
    app = app or QApplication.instance()
    if app is None:
        return
    try:
        qss = reload_stylesheet()
    except Exception:
        qss = ""
    if qss and qss != _LAST_APPLIED_QSS:
        app.setStyleSheet(qss)
        _LAST_APPLIED_QSS = qss


def apply_accent_to_app(base, app=None):
    """换主色并立即把新样式表推给 QApplication（全站即时生效）。"""
    tokens = apply_accent(base)
    _push_qss(app)
    _repaint_all(app)
    return tokens


# ══════════════════════════════════════════════════════════
# 动态内联样式 + 主题监听（换主题时统一重算/重绘）
# ══════════════════════════════════════════════════════════
import weakref as _weakref

_DYN_STYLES = _weakref.WeakKeyDictionary()   # widget -> fn() -> qss str
_THEME_LISTENERS = []                        # [(owner_weakref, fn)]


def dyn_style(widget, fn):
    """登记一个「随主题变化」的内联样式函数，并立即应用。

    fn 里用 theme.XXX 现读当前令牌；切主题时 refresh_dynamic_styles() 会重算。
    """
    try:
        _DYN_STYLES[widget] = fn
    except TypeError:
        pass
    widget.setStyleSheet(fn())
    return widget


def refresh_dynamic_styles():
    """重算所有登记过的动态内联样式（失效控件自动跳过）。"""
    for widget, fn in list(_DYN_STYLES.items()):
        try:
            widget.setStyleSheet(fn())
        except RuntimeError:
            pass


_TONE_DEFAULTS = {
    "text": ("TEXT", 13, False),
    "muted": ("TEXT_MUTED", 13, False),
    "dim": ("TEXT_DIM", 12, False),
    "accent": ("ACCENT", 13, False),
    "accent_text": ("ACCENT_TEXT", 13, False),
    "ok": ("OK", 13, False),
    "warn": ("WARN", 13, False),
    "danger": ("DANGER", 13, False),
}


def tone(widget, kind, size=None, bold=False, extra=""):
    """给 QLabel 之类设置语义色内联样式（随主题自动刷新）。

    kind: text/muted/dim/accent/accent_text/ok/warn/danger
    size: 像素字号（None 取该语义默认字号）；bold: 是否加粗。
    """
    token, def_size, def_bold = _TONE_DEFAULTS.get(kind, _TONE_DEFAULTS["muted"])
    px = def_size if size is None else size
    is_bold = def_bold or bool(bold)

    def _fn():
        mod = sys.modules[__name__]
        val = getattr(mod, token)
        # 第 202 轮：ACCENT 作文字色时若在卡片底上不达标（如 T5 暖暗 #FA2D48），
        # 自动换用同色系可读的 ACCENT_TEXT；浅色 T1/T3/T4 达标时仍用原 ACCENT。
        if token == "ACCENT":
            try:
                if contrast_ratio(val, mod.BG_CARD) < 4.5:
                    val = mod.ACCENT_TEXT
            except Exception:
                pass
        css = "color: %s; font-size: %dpx;" % (val, px)
        if is_bold:
            css += " font-weight: bold;"
        if extra:
            css += " " + extra
        return css

    return dyn_style(widget, _fn)


def register_listener(fn):
    """登记主题变化回调（如关于页链接色、托盘图标）。"""
    _THEME_LISTENERS.append(fn)


def _notify_listeners():
    for fn in list(_THEME_LISTENERS):
        try:
            fn()
        except Exception:
            pass


def _repaint_all(app=None):
    """主题/玻璃变化后刷新所有顶层窗口与自绘子控件。"""
    from PySide6.QtWidgets import QApplication, QWidget
    app = app or QApplication.instance()
    if app is None:
        return
    refresh_dynamic_styles()
    for top in app.topLevelWidgets():
        hook = getattr(top, "on_theme_applied", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                pass
        top.update()
        try:
            for child in top.findChildren(QWidget):
                child.update()
        except Exception:
            pass


# ══════════════════════════════════════════════════════════
# 主题切换
# ══════════════════════════════════════════════════════════
# 当前主题（仅进程内；持久化由 Config["theme"] 负责）
_CURRENT_THEME = DEFAULT_THEME
AMBIENT_COLORS = ("#E1ECFE", "#F8FAFF", "#E5E6F6")
GLASS_TINT = THEMES[DEFAULT_THEME]["GLASS_TINT"]
APP_GRADIENT = AMBIENT_COLORS


def current_theme():
    """返回当前主题 id（T1..T6）。"""
    return _CURRENT_THEME


def is_dark():
    """当前主题是否深色。"""
    return _is_dark()


def current_glass_kind():
    """当前主题的玻璃风格档（light_neutral / light_warm / carbon / pureblack）。"""
    spec = THEMES.get(_CURRENT_THEME, THEMES[DEFAULT_THEME])
    kind = spec.get("GLASS_KIND")
    if kind:
        return kind
    return "carbon" if spec.get("dark") else "light_neutral"


def theme_names():
    """返回 [(id, 中文名, 英文名, 是否暗色), ...] 供设置页建卡片。"""
    return [(tid, THEMES[tid]["name_zh"], THEMES[tid]["name_en"], THEMES[tid]["dark"])
            for tid in THEME_ORDER]


def apply_theme(name):
    """切到指定主题：全量覆盖颜色模块常量与 TOKENS，设置渐变/tint。

    只改内存，不写配置——持久化由调用方 Config.set("theme", ...) 负责。
    """
    global _CURRENT_THEME, APP_GRADIENT, AMBIENT_COLORS, GLASS_TINT
    global _LAST_APPLIED_QSS
    if name not in THEMES:
        name = DEFAULT_THEME
    tokens, gradient, _dark, tint = _build_theme_tokens(name)
    for key, val in tokens.items():
        if key in globals():
            globals()[key] = val
    TOKENS.update({k: v for k, v in tokens.items() if k in TOKENS})
    _CURRENT_THEME = name
    AMBIENT_COLORS = gradient
    APP_GRADIENT = gradient
    GLASS_TINT = tint
    _QSS_CACHE.clear()
    _LAST_APPLIED_QSS = None
    # 动态内联样式（theme.tone / dyn_style 登记）立即按新令牌重算
    try:
        refresh_dynamic_styles()
    except Exception:
        pass
    return tokens


def apply_theme_to_app(name, app=None):
    """切主题：同步令牌 + 推 QSS + 刷新动态内联样式 + 重绘全部窗口/自绘控件。"""
    tokens = apply_theme(name)
    from PySide6.QtWidgets import QApplication
    app = app or QApplication.instance()
    _push_qss(app)
    _repaint_all(app)
    _notify_listeners()
    return tokens


def apply_glass_to_app(level, app=None):
    """切玻璃档：清缓存 + 重推 QSS（含玻璃覆盖）+ 重绘全部窗口。"""
    from core import glass as _glass
    if level not in _glass.LEVELS:
        level = _glass.DEFAULT_LEVEL
    _QSS_CACHE.clear()
    global _LAST_APPLIED_QSS
    _LAST_APPLIED_QSS = None
    from PySide6.QtWidgets import QApplication
    app = app or QApplication.instance()
    _push_qss(app)
    _repaint_all(app)
    return level
