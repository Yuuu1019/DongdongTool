"""
档案管理：增删改查
"""

import os

from core.config import Config
from core.i18n import _, tr
from core.snapshot import SnapshotStore


class Profile:
    def __init__(self, data: dict):
        self.id = data.get("id", "")
        self.name = data.get("name", "新档案")
        self.launcher_process = data.get("launcher_process", "")
        self.game_process = data.get("game_process", "")
        self.extra_processes = data.get("extra_processes", "")
        # ★ 用户「浏览」选择的完整路径，仅用于展示与文件校验。
        #   检测字段（launcher_process / game_process）永远只存进程名，不存路径，
        #   否则拿路径去和 psutil 进程名比对会永远匹配不上。
        #   老配置没有这两个键时 data.get 返回 ""，完全兼容。
        self.launcher_path = data.get("launcher_path", "")
        self.game_path = data.get("game_path", "")
        self.trigger_mode = data.get("trigger_mode", "start")
        self.actions = data.get("actions", [])
        # ★ 退出动作：退出条件满足时执行（与进入动作独立）
        self.exit_actions = data.get("exit_actions", [])
        self.exit_after_complete = data.get("exit_after_complete", False)
        # ★ 退出时自动恢复本档案修改过的系统设置（分辨率 / ICC）
        self.auto_restore = data.get("auto_restore", True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "launcher_process": self.launcher_process,
            "game_process": self.game_process,
            "extra_processes": self.extra_processes,
            "launcher_path": self.launcher_path,
            "game_path": self.game_path,
            "trigger_mode": self.trigger_mode,
            "actions": self.actions,
            "exit_actions": self.exit_actions,
            "exit_after_complete": self.exit_after_complete,
            "auto_restore": self.auto_restore,
        }


class ProfileManager:
    @staticmethod
    def get_all() -> list:
        return [Profile(p) for p in Config.get("profiles", [])]

    @staticmethod
    def get_current():
        cid = Config.get("current_profile_id")
        for p in ProfileManager.get_all():
            if p.id == cid:
                return p
        all_p = ProfileManager.get_all()
        return all_p[0] if all_p else None

    @staticmethod
    def set_current(profile_id: str):
        Config.set("current_profile_id", profile_id)
        Config.save()

    @staticmethod
    def create(name: str = "新档案"):
        next_id = Config.get("next_profile_id", 1)
        pid = f"P{next_id}"
        Config.set("next_profile_id", next_id + 1)

        data = {
            "id": pid,
            "name": name,
            "launcher_process": "",
            "game_process": "",
            "extra_processes": "",
            "launcher_path": "",
            "game_path": "",
            "trigger_mode": "start",
            "actions": [],
            "exit_actions": [],
            "exit_after_complete": False,
            "auto_restore": True,
        }
        profiles = Config.get("profiles", [])
        profiles.append(data)
        Config.set("profiles", profiles)

        if Config.get("current_profile_id") is None:
            Config.set("current_profile_id", pid)

        Config.save()
        return Profile(data)

    @staticmethod
    def update(profile):
        profiles = Config.get("profiles", [])
        for i, p in enumerate(profiles):
            if p["id"] == profile.id:
                profiles[i] = profile.to_dict()
                break
        Config.set("profiles", profiles)
        Config.save()

    @staticmethod
    def delete(profile_id: str) -> bool:
        profiles = Config.get("profiles", [])
        if len(profiles) <= 1:
            return False
        profiles = [p for p in profiles if p["id"] != profile_id]
        Config.set("profiles", profiles)

        if Config.get("current_profile_id") == profile_id:
            Config.set("current_profile_id", profiles[0]["id"] if profiles else None)

        Config.save()

        # ★ 删除档案前先恢复它改过的系统设置（避免设置永久卡在游戏状态）
        try:
            SnapshotStore.restore_for_profile(profile_id)
        except Exception as e:
            print(f"删除档案时恢复快照失败：{e}")

        return True


# 动作类型定义
ACTION_TYPES = [
    {"type": "resolution", "name": "改分辨率", "hint": "宽x高，如 1920x1080"},
    {"type": "monitor", "name": "监视器",
     "hint": "启用 / 禁用监视器设备（不等于关显示器电源，屏幕仍会亮着）"},
    {"type": "icc", "name": "ICC 滤镜", "hint": "选择 ICC 文件，或恢复原样"},
    {"type": "vibrance", "name": "数字振动",
     "hint": "目标值 0~100（进入时应用，退出时自动恢复原值）"},
    {"type": "cleanmem", "name": "清理内存", "hint": "无参数"},
    {"type": "run", "name": "启动程序", "hint": "程序完整路径（.exe）"},
    {"type": "openurl", "name": "打开网页", "hint": "网址"},
    {"type": "kill", "name": "结束进程", "hint": "进程名（如 notepad.exe）"},
    {"type": "clipboard", "name": "剪贴板", "hint": "选一条预设内容，触发后直接粘贴"},
    {"type": "sleep", "name": "等待", "hint": "秒数"},
    {"type": "exit", "name": "结束本脚本", "hint": "无参数"},
]


def resolve_action_list(profile: Profile, reason: str) -> list:
    """
    根据触发原因返回应执行的动作列表。

    - start 模式：进程启动=进入条件（进入动作），进程关闭=退出条件（退出动作）
    - close 模式：进程关闭=进入条件（进入动作），进程启动=退出条件（退出动作）
    """
    if profile.trigger_mode == "start":
        return profile.exit_actions if reason == "已关闭" else profile.actions
    return profile.exit_actions if reason == "已启动" else profile.actions


def _translated_or(key: str, fallback: str) -> str:
    """取 i18n 文案；键未登记时回退固定文案，绝不把 key 本身显示到界面。

    背景：``_(f"act.type.{t}.name")`` 这类动态拼接，若将来新增动作类型却忘了
    补键，``_`` 会原样返回 key（"act.type.xxx.name"）显示在界面上。这里统一兜底。
    """
    text = _(key)
    return fallback if text == key else text


def get_action_name(action_type: str) -> str:
    """动作类型的显示名（走 i18n，中文与 ACTION_TYPES 原值逐字一致）。"""
    for t in ACTION_TYPES:
        if t["type"] == action_type:
            return _translated_or(f"act.type.{action_type}.name", t["name"])
    return action_type


def get_action_hint(action_type: str) -> str:
    """动作类型的参数提示（走 i18n；未知类型返回空串，与旧行为一致）。"""
    for t in ACTION_TYPES:
        if t["type"] == action_type:
            return _translated_or(f"act.type.{action_type}.hint", t["hint"])
    return ""


def get_action_display_param(action: dict) -> str:
    t = action.get("type", "")
    p = action.get("param", "")
    if t == "monitor":
        return _("act.monitor_enable") if p == "enable" else _("act.monitor_disable")
    if t == "icc":
        if p == "restore":
            return _("act.param.restore")
        if p in ("on", "off"):
            return _("act.param.on") if p == "on" else _("act.param.off")
        if isinstance(p, dict):
            p = p.get("path", "")
        if p and str(p).lower().endswith((".icc", ".icm")):
            return os.path.basename(p)
        return p or "—"
    if t == "sleep":
        try:
            return tr("act.param.seconds", n=f"{int(p) / 1000:g}")
        except Exception:
            return p
    if t == "run":
        from pathlib import Path
        return Path(p).name if p else ""
    if t == "clipboard":
        from core import clipboard_store
        item = clipboard_store.get_item(str(p or ""))
        if not item:
            return _("clip.deleted")
        # 动作列表直接给「内容」：文本就是文本摘要，图片/文件给文件名
        return clipboard_store.preview(item) or clipboard_store.describe(item)
    if t in ("cleanmem", "exit"):
        return "—"
    return p