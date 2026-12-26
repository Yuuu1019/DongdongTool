"""
电源计划服务层

把「用户明确选择目标计划 → 切换 / 恢复 / 锁定 / 预设」的能力集中到
独立服务层，避免 core/optimize 与 ui 各持一套实现。

- 切换 / 恢复：沿用既有 apply_power_plan / restore_power_plan；快照走 SnapshotStore。
- 锁定 / 解锁：把「禁止误改电源计划」的开关持久化到应用私有目录的 JSON，
  绝不写 HKLM、绝不写系统关键注册表。
- 克隆（仅供内置预设复用）：底层 powercfg 写命令委托 win_settings._run_powercfg_raw
  （测试整体 mock，不真实执行），且只允许有限白名单参数（绝不含危险键）。
- 内置常用方案预设：平衡 / 高性能 / 节能 / 卓越性能 / 竞技低延迟，附大白话说明与副作用。

任何做不到的动作都如实返回 (ok, msg) 说明原因，绝不假装成功、绝不留「暂不支持」死胡同。
"""

import json
import os
import re
import threading

from core import win_settings
from core.snapshot import SnapshotStore

# 复用 SnapshotStore 快照引擎（kind="power"），profile_id 固定为 "power_plan"，
# 不建立第二套快照系统；未指定目标计划时绝不自作主张。
POWER_PROFILE_ID = "power_plan"


# ════════════════════════════════════════════════════════════════════════
# 锁定 / 解锁
# ════════════════════════════════════════════════════════════════════════
# 锁定开关只持久化到应用私有目录的 JSON，不写系统注册表、不写 HKLM。
_lock_state = False          # 未设置持久化路径时使用的内存态（测试/无磁盘场景）
_lock_state_path = ""        # 落盘路径；为空时退化为内存态
_lock_guard = threading.Lock()

# 标准 Windows 电源计划子组 / 设置 GUID（稳定，跨系统版本不变）
_SUB_VIDEO = "7516b95f-f776-4464-8c53-06167f40cc99"
_SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
_SUB_DISK = "0012ee47-9041-4b5d-9b77-535fba8b1442"
_SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
_SUB_USB = "2a737441-1930-4402-8d77-b2bebba308a3"


def init(lock_path=None):
    """设置锁定状态落盘路径。lock_path=None 时用应用私有目录默认位置。

    若不调用本函数，锁定状态仍可用（内存态）；首次落盘时自动推导默认路径。
    测试应传入临时文件以隔离。
    """
    global _lock_state_path
    _lock_state_path = str(lock_path) if lock_path else ""


def reset_lock_state():
    """清空内存态与落盘路径（测试隔离用）。"""
    global _lock_state, _lock_state_path
    _lock_state = False
    _lock_state_path = ""


def _default_app_data_dir():
    """锁定文件默认目录：优先用配置文件目录，否则用 APPDATA/DongyuTool。

    绝不写死本机绝对路径，全部从环境/配置推导。
    """
    try:
        from core.config import Config
        d = Config.config_dir()
        if d:
            return str(d)
    except Exception:
        pass
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(appdata, "DongyuTool")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def _ensure_path():
    global _lock_state_path
    if not _lock_state_path:
        _lock_state_path = os.path.join(_default_app_data_dir(), "power_lock.json")


def _read_lock():
    with _lock_guard:
        if not _lock_state_path:
            return _lock_state
        try:
            with open(_lock_state_path, "r", encoding="utf-8") as f:
                return bool(json.load(f).get("locked", False))
        except FileNotFoundError:
            return False
        except Exception:
            return _lock_state


def _write_lock(state):
    global _lock_state
    _lock_state = bool(state)
    _ensure_path()
    if not _lock_state_path:
        return True   # 无路径：仅内存态
    try:
        tmp = _lock_state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"locked": bool(state)}, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _lock_state_path)
        return True
    except Exception as e:
        print(f"电源锁定状态保存失败：{e}")
        return False


def lock_power_plan():
    """锁定电源计划，阻止本软件切换 / 克隆，避免被误改。

    只写应用私有 JSON，不改任何电源计划 GUID。返回 (ok, msg)。
    """
    if _write_lock(True):
        return True, "已锁定电源计划：本软件不再切换/克隆，避免被误改"
    return False, "锁定状态保存失败（未锁定）"


def unlock_power_plan():
    """解锁电源计划，恢复切换 / 克隆能力。不改任何电源计划 GUID。"""
    if _write_lock(False):
        return True, "已解锁电源计划：可正常切换/克隆"
    return False, "解锁状态保存失败（仍锁定）"


def is_power_plan_locked():
    """当前是否处于锁定状态（只读）。"""
    return _read_lock()


# ════════════════════════════════════════════════════════════════════════
# 克隆电源计划（含有限白名单参数；仅供内置预设复用，不再对用户开放创建 / 改名）
# ════════════════════════════════════════════════════════════════════════
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
)
# ★ 从一段文本里"抓" GUID 必须用不带 ^$ 的版本。_GUID_RE 是整串校验用的，
#   拿它去 search("电源方案 GUID: xxxx") 永远匹配不上 —— 这个坑让
#   /powercopy 的 GUID 解析一直返回 None，「竞技低延迟」预设从来没成功过，
#   还会留下一个拿不到 GUID 的孤儿计划。
_GUID_SEARCH_RE = re.compile(
    r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
)
_ILLEGAL_NAME_CHARS = set('<>:"/\\|?*\x00')


def _validate_scheme_name(name):
    """电源计划名称校验：非空、≤64 字符、不含文件系统非法字符。"""
    if not name or not str(name).strip():
        return False, "电源计划名称不能为空"
    name = str(name).strip()
    if len(name) > 64:
        return False, "电源计划名称过长（最多 64 个字符）"
    if any(ch in _ILLEGAL_NAME_CHARS for ch in name):
        return False, "电源计划名称含非法字符（不能包含 < > : \" / \\ | ? *）"
    return True, name


def _extract_guid(text):
    """从 powercfg 输出里抓第一个 GUID（-duplicatescheme 会把新 GUID 打到 stdout）。"""
    if not text:
        return None
    match = _GUID_SEARCH_RE.search(str(text))   # 不是 _GUID_RE：那个带 ^$ 只能校验整串
    return match.group(0).lower() if match else None


# ★ 第 76 轮：下面这些设置 GUID 全部用 `powercfg -query <方案GUID>` 的真机输出
#   逐条核对过（见 tests/test_power_fixes.py 的 GUID 自检）。
#   之前凭记忆写错了好几处（最小处理器状态、USB 选择性暂停、AC/DC 混淆），
#   后果是「竞技低延迟」在应用参数这一步必然失败 —— 报「子组或设置不存在」。
#   记牢一条：**AC 和 DC 用同一个设置 GUID**，靠 /setacvalueindex 与
#   /setdcvalueindex 区分，不存在「DC 专用 GUID」。

# 自定义可改参数白名单：键 -> (中文说明, 构造 powercfg 参数列表的函数)
# 每个函数返回 [[/setacvalueindex 或 /setdcvalueindex, GUID, 子组, 设置, 值], ...]
# 全部是电源计划内部安全项，绝不触碰 HKLM / 写权限类键 / 处理器超频类危险项。
_POWER_PARAM_DEFS = {
    "monitor_timeout_ac": (
        "接通电源时关闭显示器（分钟，0=从不）",
        lambda g, v: [["/setacvalueindex", g, _SUB_VIDEO,
                       "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", str(v)]]),
    "monitor_timeout_dc": (
        "用电池时关闭显示器（分钟，0=从不）",
        lambda g, v: [["/setdcvalueindex", g, _SUB_VIDEO,
                       "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", str(v)]]),
    "standby_timeout_ac": (
        "接通电源时睡眠（分钟，0=从不）",
        lambda g, v: [["/setacvalueindex", g, _SUB_SLEEP,
                       "29f6c1db-86da-48c5-9fdb-f2b67b1f44da", str(v)]]),
    "standby_timeout_dc": (
        "用电池时睡眠（分钟，0=从不）",
        lambda g, v: [["/setdcvalueindex", g, _SUB_SLEEP,
                       "29f6c1db-86da-48c5-9fdb-f2b67b1f44da", str(v)]]),
    "disk_timeout_ac": (
        "接通电源时关闭硬盘（分钟，0=从不）",
        lambda g, v: [["/setacvalueindex", g, _SUB_DISK,
                       "6738e2c4-e8a5-4a42-b16a-e040e769756e", str(v)]]),
    "disk_timeout_dc": (
        "用电池时关闭硬盘（分钟，0=从不）",
        lambda g, v: [["/setdcvalueindex", g, _SUB_DISK,
                       "6738e2c4-e8a5-4a42-b16a-e040e769756e", str(v)]]),
    "usb_selective_suspend": (
        "USB 选择性暂停（on=开启 / off=关闭）",
        lambda g, v: [["/setacvalueindex", g, _SUB_USB,
                       "48e6b7a6-50f5-4782-a5d4-53bb8f07e226",
                       "1" if str(v).lower() in ("on", "1", "true") else "0"]]),
    "processor_state_min_ac": (
        "接通电源时处理器最小性能状态（%）",
        lambda g, v: [["/setacvalueindex", g, _SUB_PROCESSOR,
                       "893dee8e-2bef-41e0-89c6-b55d0929964c", str(v)]]),
    "processor_state_min_dc": (
        "用电池时处理器最小性能状态（%）",
        lambda g, v: [["/setdcvalueindex", g, _SUB_PROCESSOR,
                       "893dee8e-2bef-41e0-89c6-b55d0929964c", str(v)]]),
    "processor_state_max_ac": (
        "接通电源时处理器最大性能状态（%）",
        lambda g, v: [["/setacvalueindex", g, _SUB_PROCESSOR,
                       "bc5038f7-23e0-4960-96da-33abaf5935ec", str(v)]]),
    "processor_state_max_dc": (
        "用电池时处理器最大性能状态（%）",
        lambda g, v: [["/setdcvalueindex", g, _SUB_PROCESSOR,
                       "bc5038f7-23e0-4960-96da-33abaf5935ec", str(v)]]),
}


def _validate_whitelist_params(params):
    """校验自定义参数是否全在白名单内；返回 (ok, bad_keys, allowed_str)。"""
    if not isinstance(params, dict):
        return False, ["<类型错误>"], "、".join(_POWER_PARAM_DEFS.keys())
    bad = [k for k in params if k not in _POWER_PARAM_DEFS]
    return (not bad), bad, "、".join(_POWER_PARAM_DEFS.keys())


def _rollback_scheme(guid):
    """删掉刚克隆出来的草稿计划；删除失败也不抛异常。

    只在「克隆成功、后续步骤失败」时调用：留着半成品比删掉更糟——
    用户会在电源选项里看到一个改了一半名字/参数的残留计划。
    """
    if not guid:
        return False
    try:
        code, _out, _err = win_settings._run_powercfg_raw(["-delete", str(guid).strip()])
        return code == 0
    except Exception:                           # noqa: BLE001
        return False


def clone_scheme(guid, new_name, whitelist_params=None):
    """克隆现有电源计划并改名为 new_name，仅套用白名单内的安全参数。

    流程：校验 GUID/名称/参数 → powercfg -duplicatescheme 克隆 → /changename 改名
    → 对白名单参数逐个 /setacvalueindex|/setdcvalueindex。
    底层写命令委托 win_settings._run_powercfg_raw（测试整体 mock）。
    任何一步失败都如实返回 (False, 原因)，绝不假装成功。
    """
    if is_power_plan_locked():
        return False, "电源计划已锁定，已阻止克隆（先解锁再操作）"
    if not win_settings._is_valid_guid(guid):
        return False, "源电源计划 GUID 无效，未克隆"

    ok, name = _validate_scheme_name(new_name)
    if not ok:
        return False, name

    params = whitelist_params or {}
    valid, bad, allowed = _validate_whitelist_params(params)
    if not valid:
        return False, f"以下参数不在允许修改的白名单内：{bad}（仅允许：{allowed}）"

    # 1) 克隆
    # ★ 第 76 轮：「竞技低延迟」一直用不了，根因就在这一行。
    #   powercfg **没有 /powercopy 这个命令**（实测返回「参数无效 -- 键入 "/?" 得到帮助」），
    #   所以每次点这个预设都在第一步就失败。
    #   正确的克隆命令是 `-duplicatescheme <模板GUID>`：它按模板新建一个计划，
    #   并把新 GUID 打到 stdout（新 GUID 与模板不同）。
    before = _scheme_guids()
    code, out, err = win_settings._run_powercfg_raw(
        ["-duplicatescheme", str(guid).strip()])
    if code != 0:
        detail = (err or out or "").strip() or "powercfg 未返回错误信息"
        return False, f"克隆电源计划失败（powercfg 返回 {code}）：{detail}"
    new_guid = _extract_guid(out)
    if not new_guid:
        # 输出解析不出来时用差集兜底，否则计划已经建出来却拿不到 GUID = 孤儿
        diff = _scheme_guids() - before
        if len(diff) == 1:
            new_guid = diff.pop()
    if not new_guid:
        return False, "克隆后无法从 powercfg 输出解析出新电源计划 GUID"

    # 2) 改名
    code, out, err = win_settings._run_powercfg_raw(
        ["/changename", new_guid, str(name)])
    if code != 0:
        detail = (err or out or "").strip() or "powercfg 未返回错误信息"
        rolled = _rollback_scheme(new_guid)
        return False, (
            f"重命名克隆计划失败（powercfg 返回 {code}）：{detail}"
            + ("（已删除这次克隆的半成品）" if rolled
               else f"（残留草稿计划 {new_guid}，可在电源选项里手动删除）")
        )

    # 3) 套用白名单参数
    applied = []
    for key, value in params.items():
        for args in _POWER_PARAM_DEFS[key][1](new_guid, value):
            c2, o2, e2 = win_settings._run_powercfg_raw(args)
            if c2 != 0:
                rolled = _rollback_scheme(new_guid)
                return False, (
                    f"应用参数 {key} 失败（powercfg 返回 {c2}）："
                    f"{(e2 or o2 or '').strip() or '无错误信息'}"
                    + ("（已删除这次克隆的半成品）" if rolled
                       else f"（残留计划「{name}」{new_guid}，可手动删除）")
                )
            applied.append(key)

    if applied:
        return True, (
            f"已克隆为「{name}」（GUID {new_guid}），并应用自定义参数：{applied}"
        )
    return True, f"已克隆为「{name}」（GUID {new_guid}）"


# ════════════════════════════════════════════════════════════════════════
# 内置常用方案预设
# ════════════════════════════════════════════════════════════════════════
_PRESETS = [
    {
        "key": "balanced",
        "name": "平衡",
        "guid": "381b4222-f694-41f0-9685-ff5bb260df2e",
        "description": "系统默认的平衡方案，性能和省电都顾着，日常用最稳。",
        "side_effects": "基本没副作用；想榨性能或极致省电时它都偏中庸。",
    },
    {
        "key": "high_performance",
        "name": "高性能",
        "guid": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
        "description": "让 CPU 和显卡全力跑，不故意压频率，适合打游戏或渲染。",
        "side_effects": "更费电、电脑更烫、风扇更响；笔记本用电池时掉电更快。",
    },
    {
        "key": "power_saver",
        "name": "节能",
        "guid": "a1841308-3541-4fab-bc81-f71556f20b4a",
        "description": "尽量压低性能和亮度来省电，适合外出只用电池办公。",
        "side_effects": "反应可能变慢、游戏会卡、屏幕偏暗；性能让位于续航。",
    },
    {
        "key": "ultimate_performance",
        "name": "卓越性能",
        "guid": "e9a42b02-d5df-448d-aa00-03f14749eb61",
        "description": "比高性能更激进，几乎关掉所有节能节流，延迟最低。",
        "side_effects": (
            "非常费电、很烫、风扇常转；笔记本电池撑不久；"
            "部分机器默认没有这个方案（需管理员在系统里手动添加）。"
        ),
    },
    {
        "key": "competitive_low_latency",
        "name": "竞技低延迟",
        "base_guid": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
        "params": {
            "processor_state_min_ac": 100,
            "processor_state_max_ac": 100,
            "usb_selective_suspend": "off",
            "monitor_timeout_ac": 0,
            "standby_timeout_ac": 0,
        },
        "description": (
            "在高性能基础上关掉 USB 选择性暂停、不让处理器降频、"
            "不自动关屏/睡眠，专攻竞技游戏的最低操作延迟。"
        ),
        "side_effects": (
            "更费电更烫；不一定真提升帧率（瓶颈在显卡时没用）；"
            "不自动睡眠，离开时要记得手动锁屏。"
        ),
    },
]


def list_presets():
    """返回内置常用方案清单（每项含 key/name/description/side_effects 及目标 GUID 或参数模板）。"""
    return [dict(p) for p in _PRESETS]


def get_preset(key):
    """按 key 取单个预设；不存在返回 None。"""
    for p in _PRESETS:
        if p["key"] == key:
            return dict(p)
    return None


def _scheme_guids():
    """本机全部电源计划 GUID（小写）集合。

    走本模块的 list_power_schemes 薄封装（不是 win_settings 那个），
    这样测试只需 mock 一处。
    """
    return {g.lower() for g, _n in (list_power_schemes() or [])}


def _find_scheme_by_name(name):
    """按名称精确匹配本机已有电源计划；没有返回空串。

    ★ 第 65 轮：`-duplicatescheme` / `/powercopy` 造出来的计划 GUID 和模板不同，
    下次再点同一个预设，按 GUID 又查不到 → 又建一个，最后堆出一串同名计划。
    所以「建之前先按名字找」是必须的。
    """
    target = (name or "").strip()
    if not target:
        return ""
    for guid, scheme_name in (list_power_schemes() or []):
        if (scheme_name or "").strip() == target:
            return guid.lower()
    return ""


def _clone_builtin_scheme(template_guid, display_name):
    """用 powercfg -duplicatescheme 把系统内置模板造出来。

    ★ 第 64 轮：Windows 11 默认只显示「平衡」，「高性能」「卓越性能」在
    系统里存在模板但**没有实例**，`powercfg /list` 里根本没有。
    老实现只按固定 GUID 找，找不到就报「本机没有该计划，需要先在系统里添加」
    —— 用户到这一步就卡死了，这就是「电源计划用不了」的主因。
    实测该命令普通权限即可执行，不需要管理员。

    返回 (ok, 新 GUID, 说明)。
    """
    before = _scheme_guids()
    code, out, err = win_settings._run_powercfg_raw(
        ["-duplicatescheme", str(template_guid).strip()]
    )
    if code != 0:
        detail = (err or out or "").strip() or "powercfg 未返回错误信息"
        return False, "", f"创建「{display_name}」失败（powercfg 返回 {code}）：{detail}"

    match = re.search(
        r"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})", out or ""
    )
    guid = match.group(1).lower() if match else ""

    if not guid:
        # 输出解析不出来（换语言/换格式）：用「克隆前后列表差集」兜底。
        # 不做这步的话，计划已经建出来了却拿不到 GUID，就成了删不掉的孤儿。
        diff = _scheme_guids() - before
        if len(diff) == 1:
            guid = diff.pop()
    if not guid:
        return False, "", f"「{display_name}」创建命令成功，但没解析到新计划 GUID"
    return True, guid, ""


def _activate_created(name, guid):
    """切到刚创建/找到的计划；切不过去时如实说明「计划已经建好了」。

    ★ 部分机器（装了 PowerX / 厂商电源管理 / 企业组策略）会拒绝一切
      powercfg /setactive，但**创建和配置计划本身是成功的**。
      老实现只回一句「切换失败」，用户以为整套都废了，其实去控制面板
      手动选一下就能用。
    """
    ok, msg = apply_power_plan(guid, record=False)
    if ok:
        return True, msg
    return False, (
        f"「{name}」已经创建并配置好（GUID {guid}），但没能自动切换过去：\n{msg}\n"
        "可以到「控制面板 → 电源选项」里手动点选它。"
    )


def apply_preset(key):
    """应用某个内置方案；返回 (ok, msg)。

    查找顺序（第 65 轮补齐去重，绝不重复克隆）：
        1. 模板 GUID 在本机 → 直接切；
        2. 本机已有**同名**计划（之前克隆过的）→ 直接切，不再新建；
        3. 都没有 → 用模板克隆 → 切到新 GUID。

    - 带 guid 的方案：走上面三步。
    - 带 base_guid+params 的方案（竞技低延迟）：同样先按名字找，没有才克隆
      高性能并套参数模板，避免每点一次就多一个「竞技低延迟」。

    ★ 第 76 轮：这些预设都是用户手动点的，切换时 `record=False` ——
      不写待恢复快照，否则重启后开软件点「恢复上次设置」会把计划退回去。
    """
    preset = get_preset(key)
    if not preset:
        return False, f"没有名为「{key}」的内置方案"

    if "guid" in preset:
        if preset["guid"].lower() in _scheme_guids():
            return apply_power_plan(preset["guid"], record=False)

        existing = _find_scheme_by_name(preset["name"])
        if existing:
            return apply_power_plan(existing, record=False)

        ok, new_guid, why = _clone_builtin_scheme(preset["guid"], preset["name"])
        if not ok:
            return False, (
                f"本机没有「{preset['name']}」这个电源计划"
                f"（GUID {preset['guid']}）。{why}\n"
                "可以在「控制面板 → 电源选项 → 创建电源计划」里手动建一个，"
                "或者以管理员身份运行本程序后重试。"
            )
        return _activate_created(preset["name"], new_guid)

    base = preset.get("base_guid")
    if not base:
        return False, f"方案「{preset['name']}」缺少目标计划，无法应用"

    # 已有同名方案 → 直接切，绝不重复克隆
    existing = _find_scheme_by_name(preset["name"])
    if existing:
        return apply_power_plan(existing, record=False)

    ok, msg = clone_scheme(base, preset["name"], preset.get("params") or {})
    if not ok:
        return False, msg
    new_guid = _find_scheme_by_name(preset["name"])
    if not new_guid:
        return True, f"{msg}；但未能立即切换到它（可在电源计划列表里手动选择）"
    return _activate_created(preset["name"], new_guid)


# ════════════════════════════════════════════════════════════════════════
# 切换 / 恢复（既有）
# ════════════════════════════════════════════════════════════════════════
# ════════════════════════════════════════════════════════════════════════
# 手动切换的「上一个计划」
# ════════════════════════════════════════════════════════════════════════
# ★ 第 76 轮：用户手动切换电源计划后，重启电脑再开软件，会弹
#   「检测到上次运行时有未恢复的系统设置」—— 一点「恢复」，刚切好的计划就被
#   退回原样，用户看到的现象就是「改了电源计划，重启后失效」。
#   手动选择不是「临时改动」，不该进待恢复队列；单独记在 power_last.json，
#   只服务本页的「恢复」按钮。

_LAST_NAME = "power_last.json"


def _last_path():
    try:
        from core.config import Config
        d = Config.config_dir()
        if d:
            return os.path.join(str(d), _LAST_NAME)
    except Exception:                       # noqa: BLE001
        pass
    return os.path.join(_default_app_data_dir(), _LAST_NAME)


def _write_json(path, data):
    if not path:
        return False
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception as e:                  # noqa: BLE001
        print(f"电源计划记录保存失败：{e}")
        return False


def _read_json(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("guid"):
            return data
    except Exception:                       # noqa: BLE001
        pass
    return None


def save_last(before):
    """记录「切换前的计划」，供本页恢复按钮使用（不进待恢复队列）。"""
    return _write_json(_last_path(), before)


def load_last():
    """读「切换前的计划」；没有或损坏返回 None。"""
    return _read_json(_last_path())


def clear_last():
    p = _last_path()
    try:
        if p and os.path.exists(p):
            os.unlink(p)
    except Exception:                       # noqa: BLE001
        pass


def apply_power_plan(guid, record=True):
    """把当前电源计划切换为用户选定的目标计划；返回 (ok, msg)。

    流程：读取当前活动计划 → 记录原值 → powercfg /setactive → 读回核对 GUID。

    `record`：
      * True  = 自动化动作（档案里的电源动作）用，写待恢复快照，动作结束后回滚；
      * False = 用户在本页手动选择的计划用，只写 power_last.json，
        **不进待恢复队列**，否则下次启动会被「恢复上次设置」退回去。
    """
    if is_power_plan_locked():
        return False, "电源计划已锁定，已阻止切换（先解锁再操作）"
    if not win_settings._is_valid_guid(guid):
        return False, "目标电源计划 GUID 无效，未切换"
    current_guid, current_name = win_settings.get_active_power_scheme()
    if not current_guid:
        return False, "无法读取当前电源计划，已取消（未修改系统）"

    before = {"guid": current_guid, "name": current_name}
    if record:
        if not SnapshotStore.capture(
            POWER_PROFILE_ID, "电源计划", "power", before
        ):
            return False, "原值快照保存失败，已取消（未修改系统）"
    else:
        # 手动切换：只留「上一个」给本页恢复用，绝不进启动恢复提示
        save_last(before)

    ok, msg = win_settings.set_active_power_scheme(guid, elevate=not record)
    if not ok:
        return False, f"{msg}（原值已记录，可在本页恢复）"

    new_guid, new_name = win_settings.get_active_power_scheme()
    if not new_guid or new_guid != str(guid).strip().lower():
        # 会话内没切过来，但系统注册表已经写成目标值：重启后就是它，
        # 这仍然算成功（组策略锁定机器上就是这种表现）
        if win_settings.read_system_active_scheme() == str(guid).strip().lower():
            return True, (
                f"已写入系统电源计划，重启后自动生效"
                f"（当前会话仍是 {new_name or new_guid}）"
            )
        return False, (
            f"切换后读回校验未通过（当前：{new_name or new_guid}）；"
            f"原值已记录，可在本页恢复"
        )
    return True, f"已切换为 {new_name or guid}，已写入系统，重启后保持"


def restore_power_plan():
    """恢复为切换前记录的活动计划 GUID；返回 (ok, msg)。

    两条来源：
      1. 待恢复快照（自动化动作留下的）→ 走 SnapshotStore；
      2. power_last.json（用户手动切换留下的）→ 直接切回。
    两者都没有就如实说明，绝不擅自猜一个默认计划。
    """
    if SnapshotStore.profile_has_pending(POWER_PROFILE_ID):
        target = SnapshotStore.peek_before(POWER_PROFILE_ID, "power")
        if not target or not target.get("guid"):
            return False, "快照内容无效，无法恢复"

        restored = SnapshotStore.restore_for_profile(POWER_PROFILE_ID)
        if not restored:
            return False, "电源计划正被其他档案使用，暂不恢复"
        ok = all(r[1] for r in restored)
        if ok:
            new_guid, _ = win_settings.get_active_power_scheme()
            if not new_guid or new_guid != str(target["guid"]).strip().lower():
                # 验证失败：不丢弃快照，保留待重试
                return False, (
                    f"恢复后读回校验未通过（当前：{new_guid}）；"
                    f"快照保留，可稍后重试"
                )
            # 恢复成功：清掉「上一个」记录，本页恢复按钮随之变灰，
            # 避免下次点恢复又切回已经被覆盖的旧值
            clear_last()
        msg = "；".join(r[2] for r in restored) or "已恢复"
        return ok, msg

    last = load_last()
    if not last:
        return False, "没有本软件记录的电源计划原值，无法恢复"
    # 用户手动点「恢复」：允许在策略锁定的机器上弹一次 UAC 写系统
    ok, msg = win_settings.set_active_power_scheme(last["guid"], elevate=True)
    if not ok:
        return False, msg
    now, name = win_settings.get_active_power_scheme()
    if not now or now != str(last["guid"]).strip().lower():
        return False, f"恢复后读回校验未通过（当前：{name or now}）"
    clear_last()
    return True, f"已恢复为 {last.get('name') or last['guid']}"


def list_power_schemes():
    """本机全部电源计划 [(guid, 名称)]；读取失败返回 []。薄封装 win_settings。"""
    return win_settings.list_power_schemes()


def get_active_power_scheme():
    """当前电源计划 (guid, 名称)；读取失败返回 (None, None)。薄封装 win_settings。"""
    return win_settings.get_active_power_scheme()
