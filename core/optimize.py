"""
一键优化引擎

- 优化项目注册表 + 扫描 / 应用 / 恢复，界面与未来的自动化动作共用这一层
- 项目分两类：游戏性能（核心）、实用工具；原「显示设置」下的 ICC 项已迁入独立「ICC滤镜」页
- 只复用已有能力：sys_settings（分辨率 / ICC）、win_settings（游戏相关注册表设置）、
  SnapshotStore（原值快照与恢复）、clean_memory（「清理内存」动作的同一实现）
- 扫描阶段纯只读；应用前必须先成功写入原值快照，写不进去就不改系统
- 快照归属为 "optimize:<项目>"，与自动化档案共用同一套恢复引擎和 LIFO 语义
"""

import ctypes
import os

from core.workers import Event, Worker

from core.config import Config
from core.logger import Logger
from core.snapshot import SnapshotStore
from core import sys_settings
from core import win_settings
from core import vbs_control
from core import vbs_status


# ══════ 分类 ══════
CATEGORY_GAME = "game"        # 游戏性能（面向游戏运行的系统设置）
CATEGORY_DISPLAY = "display"  # 显示设置（不属于游戏性能）
CATEGORY_UTILITY = "utility"  # 实用工具

CATEGORY_TEXT = {
    CATEGORY_GAME: "游戏优化",
    CATEGORY_DISPLAY: "显示设置",
    CATEGORY_UTILITY: "实用工具",
}

CATEGORY_ORDER = (CATEGORY_GAME, CATEGORY_DISPLAY, CATEGORY_UTILITY)

# ══════ 重启提示（统一「需重启生效」文案，参考 WinHance 的 RequiresRestart 字段建模） ══════
RESTART_NOTE = "需重启生效"


def restart_note(source):
    """返回「需重启生效」提示（若该优化项需要系统重启），否则返回空串。

    source 可以是 OptimizeItem 或 ScanResult（二者都有 requires_restart 属性）。
    确认弹窗与行内状态共用这一单一事实来源，避免各页面手写、易遗漏。
    """
    return RESTART_NOTE if getattr(source, "requires_restart", False) else ""


# ══════ 扫描状态 ══════
STATE_UNCHECKED = "unchecked"      # 未检测（仅界面初始占位，scan_all 不会返回）
STATE_OPTIMIZED = "optimized"      # 已优化
STATE_RECOMMEND = "recommend"      # 建议优化
STATE_UNSUPPORTED = "unsupported"  # 暂不支持
STATE_NEED_ACTION = "need_action"  # 需先设置（前置条件未满足）
STATE_ERROR = "error"              # 检测失败
# 安全开关类项目（如内存完整性）的两种当前状态：由用户自主选择，
# 既不构成「建议优化」（不诱导关闭安全功能），也不是错误。
STATE_ENABLED = "enabled"          # 已开启（如内存完整性开启，防护生效中）
STATE_DISABLED = "disabled"        # 已关闭（如内存完整性关闭，属用户选择）

STATE_TEXT = {
    STATE_UNCHECKED: "未检测",
    STATE_OPTIMIZED: "已优化",
    STATE_RECOMMEND: "建议优化",
    STATE_UNSUPPORTED: "暂不支持",
    STATE_NEED_ACTION: "需先设置",
    STATE_ERROR: "检测失败",
    STATE_ENABLED: "已开启",
    STATE_DISABLED: "已关闭",
}

# ══════ 执行结果 ══════
RESULT_OK = "ok"
RESULT_FAIL = "fail"
RESULT_SKIP = "skip"
RESULT_UNSUPPORTED = "unsupported"

RESULT_TEXT = {
    RESULT_OK: "成功",
    RESULT_FAIL: "失败",
    RESULT_SKIP: "跳过",
    RESULT_UNSUPPORTED: "不支持",
}


def short_risk(risk):
    """把完整风险说明压缩成确认框里的一小段（如「低风险」或首要风险句）。"""
    text = (risk or "").strip()
    if not text:
        return ""
    head = text.split("：", 1)[0]
    if head and len(head) <= 16:
        return head
    return text.split("；", 1)[0].split("。", 1)[0][:24]


class ScanResult:
    """单个项目的检测结果（供界面展示，不含任何真实写入）"""

    def __init__(self, item_id, name, desc, risk, state, detail, hint="",
                 restore_supported=False, restore_ready=False,
                 category=CATEGORY_UTILITY, applies="", desc_short="",
                 requires_restart=False, toggle=False,
                 user_decide=False, advice=None):
        self.item_id = item_id
        self.name = name
        self.desc = desc
        self.desc_short = desc_short or desc
        self.risk = risk
        self.state = state
        self.detail = detail
        self.hint = hint
        self.restore_supported = restore_supported
        self.restore_ready = restore_ready
        self.category = category
        self.applies = applies
        self.requires_restart = requires_restart
        # 是否为「安全开关」类项目：行内提供明确「开关」入口（开启 / 关闭
        # 二选一，均经确认对话框），不参与批量「应用所选优化」。
        self.toggle = toggle
        self.user_decide = user_decide
        self.advice = advice or {}

    @property
    def state_text(self):
        return STATE_TEXT.get(self.state, self.state)

    @property
    def can_apply(self):
        return self.state == STATE_RECOMMEND

    @property
    def auto_select(self):
        """扫描完成后复选框是否默认勾上。

        与 can_apply 刻意解耦：按配置自行决定的项目（内核隔离 / 游戏模式）
        即使「有优化空间」也不自动勾选，避免一键批量替用户关掉安全功能或
        打开不一定合适的设置；用户手动勾上后 can_apply 仍然生效。
        """
        return self.can_apply and not self.user_decide


class ItemResult:
    """单个项目的执行结果"""

    def __init__(self, item_id, name, status, msg):
        self.item_id = item_id
        self.name = name
        self.status = status
        self.msg = msg

    @property
    def ok(self):
        return self.status == RESULT_OK

    @property
    def status_text(self):
        return RESULT_TEXT.get(self.status, self.status)


# ══════ 内存工作集回收（与「清理内存」动作共用） ══════
def clean_memory(should_stop=None):
    """请求系统回收各进程工作集；不结束进程、不改任何持久设置"""
    import psutil
    count = 0
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_QUERY_INFORMATION = 0x0400

    for proc in psutil.process_iter(["pid"]):
        if should_stop and should_stop():
            break
        pid = proc.info["pid"]
        if pid == 0:
            continue
        try:
            h = ctypes.windll.kernel32.OpenProcess(
                PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION, False, pid
            )
            if h:
                ctypes.windll.kernel32.SetProcessWorkingSetSizeEx(h, -1, -1, 0)
                ctypes.windll.kernel32.CloseHandle(h)
                count += 1
        except Exception:
            pass
    return True, f"已清理 {count} 个进程"


# ══════ 优化项目 ══════
class OptimizeItem:
    """优化项目基类

    scan() 只读；apply() 必须在成功记录原值快照后才修改系统。
    snapshot_kind 为空表示该项目不修改持久设置（无需恢复）。
    """
    id = ""
    name = ""
    desc = ""
    risk = ""
    applies = ""
    category = CATEGORY_UTILITY
    snapshot_kind = None
    # 是否需要重启系统才生效（参考 WinHance 的 RequiresRestart 字段建模）。
    # 默认 False：本工具当前的优化改动大多即时生效或仅需在游戏内重启，
    # 只有确实需要系统重启的项才置 True，UI 据此统一标注「需重启生效」。
    requires_restart = False
    # 是否为「安全开关」类项目（如内存完整性）：行内提供明确的「开关」入口，
    # 开启 / 关闭都由用户主动选择并经确认对话框后执行；此类项目不参与
    # 批量「应用所选优化」（见 apply_items 的跳过分支）。
    toggle = False
    # 该项是否「取决于本机配置与用途」：扫描只如实报当前状态，不自动勾选、
    # 不替用户下结论。具体什么配置该开 / 该关写在 advice 里，由用户自己决定。
    # 注意：can_apply 的语义不变（用户手动勾选后仍可正常应用 / 恢复），
    # 只由 ScanResult.auto_select 单独控制「扫描后是否默认勾上」。
    user_decide = False
    # 配置化建议，仅在 user_decide=True 时展示。结构：
    #   {"principle": str, "on": [str], "off": [str],
    #    "default": str, "requirement": str}
    # core 中文数据保持不翻译（与 MODE_TEXT / ACTION_TYPES 同一边界）。
    advice = None

    def snapshot_id(self):
        return f"optimize:{self.id}"

    @property
    def desc_short(self):
        """一句简短作用说明：取完整说明的第一句（页面每行只显示这个）"""
        head = (self.desc or "").split("。", 1)[0].strip()
        return head + "。" if head else (self.desc or "")

    def scan(self):
        raise NotImplementedError

    def apply(self):
        return False, "该项暂不支持自动优化"


# ══════ 注册表类项目共用逻辑 ══════
def read_registry_values(values):
    """读取一组 (path, name, target, label)。

    返回 (specs, 是否全部已是目标值)；任一项读取失败返回 (None, None)。
    """
    specs = []
    for path, name, target, _label in values:
        spec = win_settings.read_value(path, name)
        if spec is None:
            return None, None
        specs.append(spec)
    all_set = all(
        spec["exists"] and spec["value"] == target
        for spec, (_p, _n, target, _l) in zip(specs, values)
    )
    return specs, all_set


def registry_scan(item, values):
    """注册表类项目的通用扫描：返回 (state, detail, hint)"""
    specs, all_set = read_registry_values(values)
    if specs is None:
        return (STATE_ERROR, f"无法读取{item.name}的当前设置",
                "注册表读取失败，已禁止修改")
    if all_set:
        return STATE_OPTIMIZED, item.describe(specs, pending_only=False), ""
    return STATE_RECOMMEND, item.describe(specs, pending_only=True), ""


def registry_apply(item, values):
    """注册表类项目的通用应用：先记录全部原值，再写入并读回校验"""
    specs, all_set = read_registry_values(values)
    if specs is None:
        return False, "读取当前设置失败，已取消（未修改系统）"
    if all_set:
        return True, "已是建议状态，无需修改"

    for spec in specs:
        if not SnapshotStore.capture(
            item.snapshot_id(), f"一键优化·{item.name}", "registry", spec
        ):
            return False, "原值快照保存失败，已取消（未修改系统）"

    for (path, name, target, _label), spec in zip(values, specs):
        if spec["exists"] and spec["value"] == target:
            continue
        ok, msg = win_settings.write_value(path, name, target)
        if not ok:
            return False, f"{msg}（原值已记录，可在本页恢复）"

    check, check_ok = read_registry_values(values)
    if check is None or not check_ok:
        return False, "写入后读回校验未通过（原值已记录，可在本页恢复）"
    return True, item.done_msg


# ══════ 游戏性能：鼠标加速度 ══════
class MouseAccelItem(OptimizeItem):
    id = "mouse_accel"
    name = "关闭鼠标加速度（Windows：提高指针精确度）"
    desc = ("关闭 Windows 鼠标指针加速度，帮助部分玩家获得更一致的鼠标移动手感。"
            "部分游戏使用 Raw Input 原始输入时可能不受此设置影响，"
            "不保证提升所有游戏的瞄准表现或 FPS。")
    applies = "Win10/11 · 仅当前用户"
    risk = ("低风险：只关闭「提高指针精确度」这一项，不改你现有的鼠标速度 / 灵敏度；"
            "修改前会记录完整的原参数，可随时恢复")
    category = CATEGORY_GAME
    snapshot_kind = "mouse"
    done_msg = "已关闭鼠标加速度（提高指针精确度）"

    def scan(self):
        params = win_settings.read_mouse_params()
        if params is None:
            return (STATE_ERROR, "无法检测当前鼠标加速度状态",
                    "系统未返回鼠标参数，已禁止修改")
        if params[2] == 0:
            return STATE_OPTIMIZED, "当前：加速度已关闭（指针精确度未启用）", ""
        return STATE_RECOMMEND, "当前：加速度已开启（提高指针精确度已启用）→ 建议关闭", ""

    def apply(self):
        params = win_settings.read_mouse_params()
        if params is None:
            return False, "读取当前鼠标参数失败，已取消（未修改系统）"
        if params[2] == 0:
            return True, "鼠标加速度已关闭，无需修改"

        before = {"params": list(params)}
        if not SnapshotStore.capture(
            self.snapshot_id(), f"一键优化·{self.name}", "mouse", before
        ):
            return False, "原值快照保存失败，已取消（未修改系统）"

        # 只把速度（加速度开关）置 0，阈值 1/2 保留用户原值
        ok, msg = win_settings.write_mouse_params(
            [params[0], params[1], 0]
        )
        if not ok:
            return False, f"{msg}（原值已记录，可在本页恢复）"

        check = win_settings.read_mouse_params()
        if check is None or check[2] != 0:
            return False, "写入后读回校验未通过（原值已记录，可在本页恢复）"
        return True, self.done_msg


# ══════ 游戏性能：Windows 游戏模式 ══════
# 按配置自行决定：本项是否该开取决于后台负载、CPU 核心数、覆盖层与游戏类型，
# 不能给一个统一「建议开启」。扫描只报当前状态，完整判断依据见下方 advice。
GAME_MODE_ADVICE = {
    "principle": (
        "游戏模式在系统识别到游戏运行时，优先给前台游戏分配 CPU / GPU，"
        "推迟 Windows 更新、抑制后台活动，并允许 Game Bar 录制。"
        "它不改硬件频率、不超频；收益取决于后台负载和游戏是否全屏独占。"
    ),
    "on": [
        "主流台式机 / 游戏本，全屏独占跑 3A 大作，后台常驻浏览器、聊天、下载、网盘同步。",
        "CPU 核心偏少（4C / 6C）或后台程序多，容易被抢资源导致掉帧。",
        "Win10 / 11 默认环境、显卡驱动较新，且没有出现过覆盖层冲突。",
        "需要 Game Bar 快捷录屏、截图与性能叠层。",
    ],
    "off": [
        "高核心数 CPU（8C 以上、大小核调度成熟）且后台干净，本来就跑满帧，开启收益接近 0。",
        "竞技类游戏（CS2 / Valorant / LoL / Apex）追求最低输入延迟：部分版本的调度与后台抑制会带来帧生成时间波动、偶发卡顿。",
        "使用 RTSS 帧率限制、MSI Afterburner、Discord / GeForce 覆盖层：与 Game Bar 叠加容易出现卡顿、黑屏、快捷键冲突。",
        "OBS 直播 / 推流：系统可能把 OBS 判成后台进程并限制它，导致推流掉帧。",
        "窗口化 / 无边框窗口游玩，或跑模拟器、老游戏、CAD / 剪辑预览等非游戏全屏 3D 程序（游戏识别率差）。",
        "已实测开启后帧率不稳、Alt-Tab 卡顿、麦克风或录音异常。",
    ],
    "default": (
        "默认倾向：不确定就保持现状。本工具扫描后不会自动勾选本项，"
        "行内「应用」只会把它开启；若你的机器属于上面「建议关闭」的情形，"
        "请不要勾选，关闭请到 Windows 设置 → 游戏 → 游戏模式。"
        "切换只改当前用户的开关，可在本页恢复。"
    ),
    "requirement": (
        "作用范围：仅当前用户（HKCU），不改组策略；改完重启游戏更容易观察到差异。"
    ),
}


class GameModeItem(OptimizeItem):
    id = "game_mode"
    name = "Windows 游戏模式"
    desc = ("让系统在检测到游戏运行时优先分配资源、减少后台活动。"
            "是否该开取决于后台负载、CPU 核心数与覆盖层软件，点「说明」对照配置后再决定。")
    applies = "Win10/11 · 仅当前用户 · 视配置自行决定"
    risk = "低风险：仅切换当前用户的游戏模式开关，可在本页恢复"
    category = CATEGORY_GAME
    snapshot_kind = "registry"
    done_msg = "已开启 Windows 游戏模式"
    user_decide = True
    advice = GAME_MODE_ADVICE

    values = [(win_settings.GAME_MODE_PATH, win_settings.GAME_MODE_VALUE, 1, "")]

    def describe(self, specs, pending_only):
        # 中性描述当前状态，不再写死「→ 建议开启」：这一项没有统一答案。
        spec = specs[0]
        if not spec["exists"]:
            return "当前：未设置（系统默认为关闭）· 开 / 关请点「说明」对照配置"
        if spec["value"] == 1:
            return "当前：已开启 · 是否保留请点「说明」对照配置"
        return "当前：已关闭 · 是否开启请点「说明」对照配置"

    def scan(self):
        return registry_scan(self, self.values)

    def apply(self):
        return registry_apply(self, self.values)


# ══════ 游戏性能：后台录制与捕获 ══════
class GameDvrItem(OptimizeItem):
    id = "game_dvr"
    name = "后台录制与捕获"
    desc = "关闭 Xbox Game Bar 的后台录制 / 捕获，减少游戏过程中的后台开销"
    applies = "Win10/11 · 仅当前用户 · 仍可手动录屏"
    risk = "低风险：只关闭后台录制开关，需要时可在 Windows 设置或本页恢复"
    category = CATEGORY_GAME
    snapshot_kind = "registry"
    done_msg = "已关闭后台录制与捕获"

    values = [
        (win_settings.GAMEDVR_STORE_PATH, win_settings.GAMEDVR_STORE_VALUE, 0,
         "GameDVR"),
        (win_settings.GAMEDVR_PATH, win_settings.GAMEDVR_CAPTURE_VALUE, 0,
         "捕获"),
        (win_settings.GAMEDVR_PATH, win_settings.GAMEDVR_HISTORY_VALUE, 0,
         "后台录制"),
    ]

    def describe(self, specs, pending_only):
        opened = [label for spec, (_p, _n, _t, label) in zip(specs, self.values)
                  if not (spec["exists"] and spec["value"] == 0)]
        if not opened:
            return "当前：后台录制、捕获均已关闭"
        return "当前：" + "、".join(opened) + " 仍开启 → 建议关闭"

    def scan(self):
        return registry_scan(self, self.values)

    def apply(self):
        return registry_apply(self, self.values)


class MemoryItem(OptimizeItem):
    id = "memory"
    name = "内存工作集回收"
    desc = "请求系统回收各进程占用的工作集（不结束进程、不改系统设置，不承诺提升帧率）"
    applies = "全部 Windows"
    risk = "低风险：仅回收内存，个别程序可能短暂卡顿后自行恢复"
    category = CATEGORY_UTILITY
    snapshot_kind = None   # 不修改持久设置，没有需要恢复的原值

    def scan(self):
        try:
            import psutil
            percent = psutil.virtual_memory().percent
        except Exception as e:
            return STATE_ERROR, "无法读取内存占用", str(e)
        return STATE_RECOMMEND, f"当前内存占用 {percent}%，可执行回收", ""

    def apply(self):
        return clean_memory()


class MonitorItem(OptimizeItem):
    id = "monitor"
    name = "监视器设备开关"
    desc = "启用 / 禁用监视器设备（自动化模块的「监视器」动作仍可单独使用）"
    applies = "需管理员权限"
    risk = "高风险：可能直接导致黑屏，且没有可靠的原状态可读回"
    category = CATEGORY_UTILITY
    snapshot_kind = None

    def scan(self):
        return (STATE_UNSUPPORTED, "无法读回设备原状态，恢复不可验证",
                "为安全起见未纳入一键优化")


# ══════ 游戏性能：内存完整性（内核隔离）开关 ══════
# 这一项没有统一答案：同一台机器，游戏优先和防护优先的结论相反。
# 用户要求「详细写清什么电脑什么配置该开 / 该关」，下面按场景列全，
# 并给出「以游戏为主的机器默认建议关闭」的明确倾向 —— 只是文字建议，
# 扫描后绝不自动勾选、绝不自动执行，开 / 关都由行内「开关」决定。
MEMORY_INTEGRITY_ADVICE = {
    "principle": (
        "VBS 借助 CPU 硬件虚拟化把内核与驱动隔离，HVCI 会校验内核态代码签名，"
        "拦住内存里的恶意代码。代价是多一层虚拟化与驱动兼容性检查："
        "CPU / 内存 / I/O 有额外开销，部分老驱动、超频与硬件监控工具、"
        "第三方反作弊会失效或无法加载。"
    ),
    "off": [
        "纯游戏机 / 竞技主机：追求最低输入延迟与最高帧率，尤其 1080p 240Hz+ 这类 CPU 受限场景。",
        "老平台（Intel 6 代及以前、AMD Zen1 及以前）或内存 ≤ 8GB：虚拟化开销占比明显。",
        "装了 VirtualBox / VMware 等虚拟机：开启后系统强制套 Hyper-V 层，虚拟机性能下降。",
        "依赖老驱动的外设（采集卡、旧声卡、RGB 控制器、旧显卡）开启后可能直接无法加载驱动。",
        "使用超频 / 电压温度监控 / 内核级调试工具，或某款游戏的反作弊与之冲突。",
        "已实测开启后帧率下降、偶发卡顿，且这台机器不处理敏感数据。",
    ],
    "on": [
        "办公 / 学习 / 日常主力机：存有账号、网银、证件、工作资料。",
        "经常运行来源不明的程序、第三方驱动、破解补丁，需要防内核级恶意代码。",
        "笔记本经常连公共 Wi-Fi、外出携带，丢失与入侵风险更高。",
        "机器配置足够：≥ 16GB 内存、Intel 8 代 / AMD Zen2 以后、NVMe，开销体感可忽略。",
        "启用了 BitLocker、Windows Hello、Credential Guard 等依赖 VBS 的安全功能。",
        "企业 / 域环境有安全基线要求（此时通常已被组策略锁定，本工具改不了）。",
    ],
    "default": (
        "默认倾向：这台机器若以游戏 / 竞技为主（本软件的主要用途），建议关闭内核隔离；"
        "办公、存敏感数据或配置足够强的机器，建议保持开启。"
        "扫描后本项不会自动勾选，也不代你执行——请点行内「开关」自行选择方向，"
        "系统会弹 UAC 提权确认，重启后生效。"
    ),
    "requirement": (
        "硬件前提：CPU 支持 VT-x / AMD-V 与 SLAT、UEFI + Secure Boot；"
        "不满足时 Windows 安全中心里该项本身不可用，扫描会显示「暂不支持」。"
    ),
}


class MemoryIntegrityItem(OptimizeItem):
    """内存完整性（HVCI）应用内开关项（T29，应用户图五要求回归「游戏优化」列表）。

    ★ 设计约束（诚实优先，绝不伪支持）：
      1. 这是系统安全功能的开关，不是普通优化项：本工具不默认关闭、不批量应用。
         扫描只回答「当前开 / 关 / 能否操作」；开启 / 关闭必须由用户在行内
         「开关」入口明确选择方向，并经 VBSControlDialog 的警告与确认后才执行。
      2. 执行统一委托 core.vbs_control.apply_memory_integrity（权限检查 +
         用户确认 + 组策略锁定检查 + 写后重测），绝不在此直接写注册表 / HKLM。
      3. 扫描经注入的 backend 读状态（测试用 InMemoryBackend，不碰真实系统）；
         生产默认 RealVBSBackend（只读探测；写入仅在确认后发生）。
      4. 不走快照恢复：安全开关没有「原值可恢复」语义（snapshot_kind=None），
         恢复时如实告知无需恢复。
    """

    id = "memory_integrity"
    name = "内存完整性（内核隔离）"
    desc = ("内存完整性（基于虚拟化的代码完整性）用来拦截内存里的恶意代码，属于系统安全功能。"
            "开启后防护更强；关闭可降低虚拟化开销、提升部分游戏表现，但会削弱防护。"
            "以游戏 / 竞技为主的机器默认建议关闭，办公与存敏感数据的机器建议保持开启——"
            "具体判断依据点「说明」逐条对照。扫描后不会自动勾选，由你用行内「开关」决定。")
    applies = "Win10 1703 及以上 · 视配置自行决定 · 自动申请 UAC 提权 · 重启后生效"
    risk = ("安全相关：关闭会降低系统防护；修改时自动申请 UAC 提权；"
            "被组策略锁定时无法修改；写入后需重启电脑才真正生效")
    category = CATEGORY_GAME
    snapshot_kind = None       # 安全开关不走快照引擎，没有「原值可恢复」语义
    requires_restart = True    # 内核隔离变更固有特性：重启后才生效
    toggle = True              # 行内提供明确「开关」入口（开启 / 关闭二选一，均有确认）
    user_decide = True         # 扫描只报状态，不替用户决定开 / 关
    advice = MEMORY_INTEGRITY_ADVICE

    def __init__(self, backend=None):
        # 依赖注入：测试传 InMemoryBackend；生产默认 RealVBSBackend
        # （只读探测 + 经权限与确认后才写 HKLM，护栏见 core/vbs_control.py）。
        self.backend = backend or vbs_control.RealVBSBackend()

    def scan(self):
        """只读检测当前状态与可操作性（绝不写入任何系统设置）。"""
        try:
            info = self.backend.read_state() or {}
            state = info.get("state")
            detail = info.get("detail") or ""

            if state == vbs_status.ST_UNSUPPORTED:
                return (STATE_UNSUPPORTED,
                        detail or "当前系统不支持内存完整性（需 Windows 10 1703 及以上）",
                        "")
            if state == vbs_status.ST_UNKNOWN:
                # 把探测层给的真实原因透出来。旧实现一律写「请以管理员身份
                # 运行本软件后重新检测」，实际根因常是注册表键不存在、
                # WMI 也没读到，与权限无关，属于误导。
                reason = f"：{detail}" if detail else ""
                return (STATE_ERROR, f"无法读取内存完整性的当前状态{reason}",
                        "可重新扫描；也可到 Windows 安全中心 → 设备安全性 → 内核隔离查看")

            # 可操作性检查先行：做不到就诚实说「需先设置」，不假装可执行。
            # 生产后端会按需 UAC 提权，因此只有「既非管理员又不能提权」才拦。
            if not self.backend.is_admin() and not self.backend.can_elevate():
                return (STATE_NEED_ACTION, "当前进程没有管理员权限，无法修改内存完整性",
                        "正常执行时会自动申请管理员权限（UAC 弹窗）；若提权不可用，"
                        "请右键以管理员身份运行本软件，再用行内「开关」修改")
            if self.backend.policy_locked():
                return (STATE_NEED_ACTION, "该设置已被组策略锁定，无法通过本软件修改",
                        "组策略已接管该设置，请改由管理员 / 域策略处理（gpedit.msc）")

            if state == vbs_status.ST_ON:
                return (STATE_ENABLED,
                        "当前：已开启（防护生效中）· 游戏 / 竞技优先的机器建议关闭，"
                        "点「说明」看配置依据；开 / 关用行内「开关」", "")
            if state == vbs_status.ST_OFF:
                return (STATE_DISABLED,
                        "当前：已关闭 · 办公 / 存敏感数据的机器建议开启，"
                        "点「说明」看配置依据；开 / 关用行内「开关」", "")
            return STATE_ERROR, f"读到的状态无法识别：{state!r}", ""
        except Exception as e:
            return STATE_ERROR, f"检测异常：{e}", "已禁止修改"

    def apply(self):
        """批量「应用所选优化」不代管安全开关：明确拒绝并指路行内「开关」。

        绝不在这里默认关闭安全功能。真实写入只发生在用户经行内「开关」
        明确选择方向、并通过 VBSControlDialog 确认之后，由
        core.vbs_control.apply_memory_integrity 统一执行。
        """
        return (False,
                "内存完整性是安全开关，需你先在行内点「开关」明确选择开启或关闭，"
                "并在确认框里知晓风险后才会执行；未做任何修改。")


ITEMS = [
    # ── 游戏性能：面向游戏运行的系统设置 ──
    MouseAccelItem(),
    GameModeItem(),
    GameDvrItem(),
    # T29：内存完整性开关回归「游戏优化」列表（用户可选开 / 关，均有确认与警告）
    MemoryIntegrityItem(),
    # ── 实用工具 ──
    # 注：原「显示设置」分类下的 ICC 项（icc）已迁入独立的「ICC滤镜」页（T27），
    #     不再作为一键优化项；CATEGORY_DISPLAY 常量保留供其他模块引用。
    MemoryItem(),
    MonitorItem(),
]


def get_item(item_id):
    for item in ITEMS:
        if item.id == item_id:
            return item
    return None


def preview_item(res):
    """返回单项的预览信息（只读，不修改系统）。

    说明本次如果应用会做什么、目标状态、主要风险与是否可恢复，
    供应用前确认框与详情展示使用。
    """
    if res.state == STATE_RECOMMEND:
        target = "优化为建议状态"
    elif res.state == STATE_OPTIMIZED:
        target = "已是最佳状态，本次不修改"
    elif res.state == STATE_ENABLED:
        target = "当前已开启，本次不修改"
    elif res.state == STATE_DISABLED:
        target = "当前已关闭，本次不修改（如需调整请用行内「开关」）"
    elif res.state == STATE_UNSUPPORTED:
        target = "暂不支持，本次不修改"
    elif res.state == STATE_NEED_ACTION:
        target = "需先完成前置设置，本次不修改"
    elif res.state == STATE_ERROR:
        target = "状态无法确认，本次不修改"
    else:
        target = "尚未检测"
    return {
        "item_id": res.item_id,
        "name": res.name,
        "current": res.state_text,
        "target": target,
        "desc": res.desc_short,
        "risk": res.risk,
        "restore_supported": res.restore_supported,
    }


# ══════ 扫描（只读） ══════
def scan_all(on_progress=None):
    """检测全部项目；只读，不产生任何系统写入"""
    total = len(ITEMS)
    results = []

    for i, item in enumerate(ITEMS):
        if on_progress:
            on_progress(f"正在检测 ({i+1}/{total})：{item.name}")
        try:
            state, detail, hint = item.scan()
        except Exception as e:
            state, detail, hint = STATE_ERROR, f"检测异常：{e}", "已禁止修改"

        restore_supported = item.snapshot_kind is not None
        restore_ready = (
            restore_supported
            and SnapshotStore.profile_has_pending(item.snapshot_id())
        )
        results.append(ScanResult(
            item.id, item.name, item.desc, item.risk, state, detail, hint,
            restore_supported, restore_ready,
            category=item.category, applies=item.applies,
            desc_short=item.desc_short,
            requires_restart=item.requires_restart,
            toggle=item.toggle,
            user_decide=item.user_decide,
            advice=item.advice,
        ))
    return results


# ══════ 应用（会修改系统，逐项记录结果） ══════
def apply_items(item_ids, on_progress=None):
    """按给定顺序应用项目；每项独立检测、独立记录，失败不影响其他项"""
    ids = [i for i in item_ids]
    total = len(ids)
    results = []

    for i, item_id in enumerate(ids):
        item = get_item(item_id)
        if item is None:
            results.append(ItemResult(item_id, item_id, RESULT_UNSUPPORTED, "未知项目"))
            continue

        if on_progress:
            on_progress(f"正在优化 ({i+1}/{total})：{item.name}")

        # 执行前重新确认状态：界面上的检测结果可能已经过期
        try:
            state, _, _ = item.scan()
        except Exception as e:
            results.append(ItemResult(
                item.id, item.name, RESULT_FAIL, f"状态检测异常，未做任何修改：{e}"
            ))
            continue

        if state == STATE_UNSUPPORTED:
            results.append(ItemResult(
                item.id, item.name, RESULT_UNSUPPORTED, "该项暂不支持自动优化，未做任何修改"
            ))
            continue
        if state == STATE_NEED_ACTION:
            results.append(ItemResult(
                item.id, item.name, RESULT_UNSUPPORTED,
                "该项需要先完成前置设置，本软件未做任何修改"
            ))
            continue
        if state == STATE_ERROR:
            results.append(ItemResult(
                item.id, item.name, RESULT_SKIP, "状态无法确认，未做任何修改"
            ))
            continue
        if state == STATE_OPTIMIZED:
            results.append(ItemResult(
                item.id, item.name, RESULT_SKIP, "已是优化状态，无需修改"
            ))
            continue
        if state in (STATE_ENABLED, STATE_DISABLED):
            # 安全开关（如内存完整性）：一键优化不代管，必须经行内「开关」
            # 明确选择方向并确认后才执行；这里如实跳过，不写任何系统设置。
            results.append(ItemResult(
                item.id, item.name, RESULT_SKIP,
                "安全开关请使用行内「开关」按钮明确选择并确认，未做任何修改"
            ))
            continue

        try:
            ok, msg = item.apply()
        except Exception as e:
            ok, msg = False, f"执行异常：{e}"

        status = RESULT_OK if ok else RESULT_FAIL
        results.append(ItemResult(item.id, item.name, status, msg))

        if ok:
            Logger.info(f"[一键优化] {item.name}：{msg}")
        else:
            Logger.error(f"[一键优化] {item.name} 失败：{msg}")

    return results


# ══════ 恢复（只恢复本软件记录过的原值） ══════
def restore_items(item_ids, on_progress=None):
    """恢复给定项目；返回结果里区分成功 / 失败 / 不支持"""
    ids = [i for i in item_ids]
    total = len(ids)
    results = []

    for i, item_id in enumerate(ids):
        item = get_item(item_id)
        if item is None:
            results.append(ItemResult(item_id, item_id, RESULT_UNSUPPORTED, "未知项目"))
            continue

        if not item.snapshot_kind:
            results.append(ItemResult(
                item.id, item.name, RESULT_UNSUPPORTED, "该项不修改持久设置，无需恢复"
            ))
            continue

        if not SnapshotStore.profile_has_pending(item.snapshot_id()):
            results.append(ItemResult(
                item.id, item.name, RESULT_UNSUPPORTED, "没有本软件记录的原值，无法恢复"
            ))
            continue

        if on_progress:
            on_progress(f"正在恢复 ({i+1}/{total})：{item.name}")

        restored = SnapshotStore.restore_for_profile(item.snapshot_id())
        if not restored:
            # 该项改过的设置正被其他档案占用（LIFO）：不越权覆盖
            results.append(ItemResult(
                item.id, item.name, RESULT_SKIP, "该项设置正被其他档案使用，暂不恢复"
            ))
            continue

        ok = all(r[1] for r in restored)
        msg = "；".join(r[2] for r in restored)
        results.append(ItemResult(
            item.id, item.name, RESULT_OK if ok else RESULT_FAIL, msg
        ))
        (Logger.info if ok else Logger.error)(
            f"[一键优化·恢复] {item.name}：{msg}"
        )

    return results


def summarize(results):
    """把结果列表汇总成（标题, 正文）供界面提示"""
    if not results:
        return "没有可执行的项目", "请先勾选项目。"

    groups = {}
    for r in results:
        groups.setdefault(r.status, []).append(r)

    lines = []
    for status in (RESULT_OK, RESULT_FAIL, RESULT_SKIP, RESULT_UNSUPPORTED):
        for r in groups.get(status, []):
            mark = "✓" if r.status == RESULT_OK else "✗"
            lines.append(f"{mark} {r.name} · {RESULT_TEXT[status]} · {r.msg}")

    title = (f"完成 {len(groups.get(RESULT_OK, []))} 项"
             f" · 失败 {len(groups.get(RESULT_FAIL, []))} 项"
             f" · 跳过 {len(groups.get(RESULT_SKIP, []))} 项"
             f" · 不支持 {len(groups.get(RESULT_UNSUPPORTED, []))} 项")
    return title, "\n".join(lines)


# ══════ 后台线程（不阻塞界面） ══════
class OptimizeWorker(Worker):
    MODE_SCAN = "scan"
    MODE_APPLY = "apply"
    MODE_RESTORE = "restore"

    progress = Event()                    # (text)
    scan_finished = Event()               # ([ScanResult],)
    work_finished = Event()               # (mode, [ItemResult])

    def __init__(self, mode, item_ids=None, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.item_ids = list(item_ids or [])

    def run(self):
        try:
            if self.mode == self.MODE_SCAN:
                results = scan_all(on_progress=self.progress.emit)
                self.scan_finished.emit(results)
                return
            fn = (apply_items if self.mode == self.MODE_APPLY
                  else restore_items)
            results = fn(self.item_ids, on_progress=self.progress.emit)
            self.work_finished.emit(self.mode, results)
        except Exception as e:
            # 线程内异常不能静默：写日志并把空结果回传，界面会提示异常
            Logger.error(f"一键优化后台任务异常：{e}")
            if self.mode == self.MODE_SCAN:
                self.scan_finished.emit([])
            else:
                self.work_finished.emit(self.mode, [])
