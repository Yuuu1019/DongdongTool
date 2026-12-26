"""core 门面（只读部分）。

shell（lite 的 Qt 界面、plus 的 WebView2）都从这里取数据，不直接摸内部模块。
本阶段只提供**只读**接口：调用不会改配置、不会起线程、不会碰系统。

约定：
- 成功返回数据；失败抛异常，由壳转成 `{"error": "..."}` 交给前端。
- 所有字段都用可 JSON 化的基础类型，方便直接过桥接。
"""

import copy
import threading
import os
import platform
import time

from core import actions as _actions
from core import action_rules
from core.config import Config
from core.i18n import text as _text
from core.logger import Logger
from core.profile import (ACTION_TYPES, ProfileManager, get_action_display_param,
                          get_action_name)

#: 监控状态由壳提供（core 不管监控线程）。默认视为未运行。
_monitor_provider = None


def set_monitor_provider(fn):
    """壳注入：fn() -> {"running": bool, "profile_id": str, "last_error": str}。"""
    global _monitor_provider
    _monitor_provider = fn


# ───────────────────────────── 档案 ─────────────────────────────
def list_profiles():
    """[{"id", "name", "active"}]，active 表示当前选中的档案。"""
    current = Config.get("current_profile_id")
    out = []
    for p in ProfileManager.get_all():
        out.append({"id": p.id, "name": p.name, "active": p.id == current})
    return out


def _fallback_name(atype):
    for item in ACTION_TYPES:
        if item["type"] == atype:
            return item["name"], item["hint"]
    return atype, ""


def _localized(atype, lang=None):
    """动作名/提示：优先 i18n 的 act.type.* 表，缺失回退到 ACTION_TYPES 原文。

    lang=None 时跟随 core 当前语言；plus 会显式传 'zh' / 'en'。
    """
    name_fb, hint_fb = _fallback_name(atype)
    name = _text(f"act.type.{atype}.name", lang)
    hint = _text(f"act.type.{atype}.hint", lang)
    if name == f"act.type.{atype}.name":        # 表里没有这条 key
        name = name_fb
    if hint == f"act.type.{atype}.hint":
        hint = hint_fb
    return name, hint


def _action_item(action, lang=None):
    atype = str(action.get("type", ""))
    name, _hint = _localized(atype, lang)
    return {
        "type": atype,
        "param": action.get("param", ""),
        "name": name,
        "display": get_action_display_param(action),
    }


def get_profile(profile_id, lang=None):
    """单个档案的完整只读视图；找不到抛 KeyError。"""
    profile = None
    for p in ProfileManager.get_all():
        if p.id == profile_id:
            profile = p
            break
    if profile is None:
        raise KeyError(f"档案不存在：{profile_id}")

    return {
        "id": profile.id,
        "name": profile.name,
        "launcher_process": profile.launcher_process,
        "game_process": profile.game_process,
        "extra_processes": profile.extra_processes,
        "launcher_path": profile.launcher_path,
        "game_path": profile.game_path,
        "trigger_mode": profile.trigger_mode,
        "exit_after_complete": bool(profile.exit_after_complete),
        "auto_restore": bool(profile.auto_restore),
        "actions_enter": [_action_item(a, lang) for a in (profile.actions or [])],
        "actions_exit": [_action_item(a, lang) for a in (profile.exit_actions or [])],
    }


# ───────────────────────────── 写操作：档案 ─────────────────────────────
MAX_NAME_LEN = 60


def _snapshot():
    return copy.deepcopy(dict(Config._data))


def _rollback(snap):
    Config._data = snap


def _commit(snap, what):
    """落盘；失败回滚内存并抛错——绝不出现「界面成功、磁盘没变」。"""
    if Config.save():
        return
    _rollback(snap)
    raise OSError(f"保存失败：{what}。配置没有改动，请检查磁盘权限或空间。")


def _clean_name(name):
    text = (name or "").strip()
    if not text:
        raise ValueError("档案名不能为空")
    if len(text) > MAX_NAME_LEN:
        raise ValueError(f"档案名太长（最多 {MAX_NAME_LEN} 个字符）")
    return text


def _name_taken(name, exclude_id=None):
    key = name.casefold()
    for p in ProfileManager.get_all():
        if p.id != exclude_id and (p.name or "").strip().casefold() == key:
            return True
    return False


def create_profile(name):
    """新建档案，返回新档案的最小信息。"""
    clean = _clean_name(name)
    if _name_taken(clean):
        raise ValueError(f"已经有叫「{clean}」的档案了，换一个名字")

    snap = _snapshot()
    try:
        profile = ProfileManager.create(clean)     # 内部会 save 一次
        # ★ 与 lite 对齐：新建后直接切到新档案，用户刚建完就在编辑它
        Config.set("current_profile_id", profile.id)
        if not Config.save():                      # 再确认一次，失败要能回滚
            raise OSError("保存失败")
    except Exception:
        _rollback(snap)
        raise
    return {"id": profile.id, "name": profile.name, "active": True}


def rename_profile(profile_id, name):
    clean = _clean_name(name)
    target = None
    for p in ProfileManager.get_all():
        if p.id == profile_id:
            target = p
            break
    if target is None:
        raise KeyError(f"档案不存在：{profile_id}")
    if _name_taken(clean, exclude_id=profile_id):
        raise ValueError(f"已经有叫「{clean}」的档案了，换一个名字")

    snap = _snapshot()
    try:
        target.name = clean
        ProfileManager.update(target)
        _commit(snap, "重命名档案")
    except Exception:
        _rollback(snap)
        raise
    return {"id": target.id, "name": target.name}


def delete_profile(profile_id):
    """删除档案；不允许删最后一个；删的是当前档案时自动切到第一个。"""
    allp = ProfileManager.get_all()
    if len(allp) <= 1:
        raise ValueError("至少要保留一个档案，不能删除最后一个")
    ids = [p.id for p in allp]
    if profile_id not in ids:
        raise KeyError(f"档案不存在：{profile_id}")

    remaining = [p for p in allp if p.id != profile_id]
    snap = _snapshot()
    try:
        if not ProfileManager.delete(profile_id):
            raise OSError("删除失败")
        active = Config.get("current_profile_id")
        if active == profile_id or active not in [p.id for p in remaining]:
            Config.set("current_profile_id", remaining[0].id)
            Config.save()
        _commit(snap, "删除档案")
    except Exception:
        _rollback(snap)
        raise
    return {"deleted": profile_id,
            "active": Config.get("current_profile_id")}


def set_active_profile(profile_id):
    ids = [p.id for p in ProfileManager.get_all()]
    if profile_id not in ids:
        raise KeyError(f"档案不存在：{profile_id}")

    snap = _snapshot()
    try:
        Config.set("current_profile_id", profile_id)
        _commit(snap, "切换当前档案")
    except Exception:
        _rollback(snap)
        raise
    return {"id": profile_id}


# ───────────────────────────── 写操作：动作 ─────────────────────────────
PHASES = ("enter", "exit")


def _profile_or_raise(profile_id):
    for p in ProfileManager.get_all():
        if p.id == profile_id:
            return p
    raise KeyError(f"档案不存在：{profile_id}")


def _phase_list(profile, phase):
    if phase not in PHASES:
        raise ValueError(f"phase 只能是 enter 或 exit，收到：{phase!r}")
    return profile.actions if phase == "enter" else profile.exit_actions


def _build_action(atype, param):
    schema = action_rules.get_action_schema(atype)
    if schema is None:
        raise ValueError(f"未知的动作类型：{atype}")
    value = schema["fields"][0]["default"] if param is None else str(param)
    ok, message = action_rules.validate_action(atype, value)
    if not ok:
        raise ValueError(message)
    return {"type": atype, "param": value.strip()}


def _save_actions(profile, snap, what):
    try:
        ProfileManager.update(profile)
        if not Config.save():
            raise OSError("保存失败")
    except Exception:
        _rollback(snap)
        raise


def add_action(profile_id, phase, atype, param=None):
    profile = _profile_or_raise(profile_id)
    items = _phase_list(profile, phase)
    action = _build_action(atype, param)

    snap = _snapshot()
    items.append(action)
    _save_actions(profile, snap, "新增动作")
    return {"phase": phase, "index": len(items) - 1, "action": action,
            "warnings": action_rules.validate_action_list(items)}


def update_action(profile_id, phase, index, atype, param=None):
    profile = _profile_or_raise(profile_id)
    items = _phase_list(profile, phase)
    if not (0 <= index < len(items)):
        raise IndexError(f"动作序号越界：{index}（共 {len(items)} 条）")
    action = _build_action(atype, param)

    snap = _snapshot()
    items[index] = action
    _save_actions(profile, snap, "修改动作")
    return {"phase": phase, "index": index, "action": action,
            "warnings": action_rules.validate_action_list(items)}


def delete_action(profile_id, phase, index):
    profile = _profile_or_raise(profile_id)
    items = _phase_list(profile, phase)
    if not (0 <= index < len(items)):
        raise IndexError(f"动作序号越界：{index}（共 {len(items)} 条）")

    snap = _snapshot()
    removed = items.pop(index)
    _save_actions(profile, snap, "删除动作")
    return {"phase": phase, "removed": removed,
            "warnings": action_rules.validate_action_list(items)}


def move_action(profile_id, phase, from_index, to_index):
    """同 phase 内移动；越界一律拒绝（不夹紧，避免"以为挪了其实没挪"）。"""
    profile = _profile_or_raise(profile_id)
    items = _phase_list(profile, phase)
    n = len(items)
    if not (0 <= from_index < n) or not (0 <= to_index < n):
        raise IndexError(f"动作序号越界：{from_index} → {to_index}（共 {n} 条）")
    if from_index == to_index:
        return {"phase": phase, "from": from_index, "to": to_index,
                "warnings": action_rules.validate_action_list(items)}

    snap = _snapshot()
    item = items.pop(from_index)
    items.insert(to_index, item)
    _save_actions(profile, snap, "调整动作顺序")
    return {"phase": phase, "from": from_index, "to": to_index,
            "warnings": action_rules.validate_action_list(items)}


def get_action_schema(atype, lang=None):
    schema = action_rules.get_action_schema(atype, lang)
    if schema is None:
        raise ValueError(f"未知的动作类型：{atype}")
    return schema


# ───────────────────────────── 枚举（给表单下拉用）─────────────────────────────
def list_display_modes():
    """主显示器支持的分辨率/刷新率组合。读不到返回空列表（前端必须提示）。"""
    from core import sys_settings
    out = []
    seen = set()
    for m in sys_settings.list_modes():
        label = f'{m["w"]}x{m["h"]}' + (f' @{m["hz"]}Hz' if m.get("hz") else "")
        if label in seen:
            continue
        seen.add(label)
        out.append({"value": label, "label": label})
    return out


def list_running_processes():
    """有可见窗口的进程名（去重），给「结束进程」下拉用。"""
    from core import proc_query
    names, seen = [], set()
    for pid, _title, _z, _front in proc_query.windowed_processes():
        try:
            path = proc_query.query_image_path(pid)
        except Exception:                      # noqa: BLE001
            path = ""
        name = proc_query._safe_exe_basename(path) if path else ""
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        names.append({"value": name, "label": name})
    return names


# ───────────────────────────── 监控（D3a）─────────────────────────────
#: 单例状态：detector / executor / 当前档案 / 最近错误
_MONITOR = {
    "detector": None,
    "executor": None,
    "profile_id": None,
    "profile_name": "",
    "last_error": "",
    "started_at": None,
}
_MONITOR_LOCK = threading.RLock()

STOP_TIMEOUT_S = 5.0


def _emit(kind, *args):
    """事件只进队列，绝不在这里碰 UI。"""
    from core import workers
    workers.emit_event(kind, *args)


def _profile_or_current(profile_id=None):
    if profile_id:
        for p in ProfileManager.get_all():
            if p.id == profile_id:
                return p
        return None
    return ProfileManager.get_current()


def _detector_payload():
    """交给 ProcessDetector 的档案数据（与 lite 同一套字段）。"""
    data = []
    for p in ProfileManager.get_all():
        procs = []
        for raw in (p.launcher_process, p.game_process):
            if raw:
                procs.append(raw)
        if p.extra_processes:
            for name in p.extra_processes.split(";"):
                name = name.strip()
                if name:
                    procs.append(name)
        data.append({"id": p.id, "name": p.name, "procs": procs,
                     "trigger_mode": p.trigger_mode})
    return data


def _emit_status():
    st = get_monitor_status()
    st["running"] = bool(_MONITOR["detector"] and _MONITOR["detector"].isRunning())
    _emit("monitor_status", st)


def start_monitor(interval=None):
    """启动监控。重复调用不会重复起线程（幂等）。"""
    with _MONITOR_LOCK:
        if _MONITOR["detector"] is not None:
            return {"running": True, "profile_id": _MONITOR["profile_id"],
                    "profile_name": _MONITOR["profile_name"], "already": True}

        profile = _profile_or_current()
        if profile is None:
            raise ValueError("没有可监控的档案，请先在自动化页创建或选择一个档案")

        from core.detector import ProcessDetector
        try:
            interval_s = float(interval) if interval is not None else float(
                Config.get("check_interval", 3) or 3)
        except (TypeError, ValueError):
            interval_s = 3.0

        detector = ProcessDetector(interval=interval_s)
        detector.triggered.connect(_on_detector_triggered)
        detector.update_profiles(_detector_payload())

        _MONITOR.update({
            "detector": detector,
            "profile_id": profile.id,
            "profile_name": profile.name,
            "last_error": "",
            "started_at": time.time(),
        })
        detector.start()
        Logger.info(f"监控启动（core API）：档案={profile.name} 间隔={interval_s:g}s")
        _emit_status()
        return {"running": True, "profile_id": profile.id,
                "profile_name": profile.name, "already": False}


def stop_monitor():
    """停止监控；返回实际等待 detector 退出的毫秒数。"""
    with _MONITOR_LOCK:
        detector = _MONITOR["detector"]
        if detector is None:
            return {"running": False, "waited_ms": 0, "already": True}

        t0 = time.perf_counter()
        detector.stop()
        exited = detector.wait(int(STOP_TIMEOUT_S * 1000))
        waited = round((time.perf_counter() - t0) * 1000)

        if not exited:
            _MONITOR["last_error"] = f"监控线程 {int(waited)}ms 内没有退出"
            raise RuntimeError(
                f"监控线程在 {int(waited)}ms 内没有退出，请稍后重试")

        _MONITOR.update({"detector": None, "profile_id": None,
                         "profile_name": "", "started_at": None})
        Logger.info(f"监控停止（core API），detector 退出耗时 {waited}ms")
        _emit_status()
        return {"running": False, "waited_ms": waited, "already": False}


def get_monitor_status():
    """{running, profile_id, profile_name, last_error}。

    ★ 老的「壳注入」入口保留（有 provider 时以它为准），
      没注入时用 core 自己的 detector 状态。
    """
    if _monitor_provider is not None:
        try:
            data = _monitor_provider() or {}
            return {
                "running": bool(data.get("running", False)),
                "profile_id": data.get("profile_id") or "",
                "profile_name": data.get("profile_name") or "",
                "last_error": data.get("last_error") or "",
            }
        except Exception as e:                     # noqa: BLE001
            return {"running": False, "profile_id": "", "profile_name": "",
                    "last_error": f"状态读取失败：{e}"}

    with _MONITOR_LOCK:
        detector = _MONITOR["detector"]
        running = bool(detector is not None and detector.isRunning())
        if running:
            return {
                "running": True,
                "profile_id": _MONITOR["profile_id"] or "",
                "profile_name": _MONITOR["profile_name"] or "",
                "last_error": _MONITOR["last_error"] or "",
            }
        # 没在跑：报当前档案，前端能显示「将要监控谁」
        cur = ProfileManager.get_current()
        return {
            "running": False,
            "profile_id": (cur.id if cur else ""),
            "profile_name": (cur.name if cur else ""),
            "last_error": _MONITOR["last_error"] or "",
        }


def _on_detector_triggered(profile_id, reason):
    """detector 回调：解析动作并交给 ActionExecutor（与 lite 用同一批类）。"""
    try:
        from core.profile import resolve_action_list
        profile = _profile_or_current(profile_id)
        if profile is None:
            return

        is_entry = (reason == "已启动") if profile.trigger_mode == "start"             else (reason == "已关闭")
        actions = resolve_action_list(profile, reason)
        want_restore = (not is_entry) and profile.auto_restore
        if not actions and not want_restore:
            return

        with _MONITOR_LOCK:
            ex = _MONITOR["executor"]
            if ex is not None and ex.isRunning():
                Logger.info(f"「{profile.name}」执行器忙，跳过本次触发（{reason}）")
                return

        _run_actions(profile, actions, is_entry, reason, want_restore)
    except Exception as e:                         # noqa: BLE001
        _MONITOR["last_error"] = f"{type(e).__name__}: {e}"
        Logger.error(f"监控触发处理失败：{e}")
        _emit("action_error", "", "", str(e))


def _run_actions(profile, actions, is_entry, reason, want_restore):
    from core.executor import ActionExecutor

    ex = ActionExecutor(actions, silent=True, profile_name=profile.name,
                        exit_after_complete=False, profile_id=profile.id,
                        auto_restore=want_restore, ask_on_failure=False)
    with _MONITOR_LOCK:
        _MONITOR["executor"] = ex

    phase = "enter" if is_entry else "exit"

    def on_start(index, atype, display):
        _emit("action_started", {"profile": profile.name, "phase": phase,
                                 "index": index, "type": atype,
                                 "display": display})

    def on_finished(index, atype, ok, msg, duration_ms):
        payload = {"profile": profile.name, "phase": phase, "index": index,
                   "type": atype, "ok": bool(ok), "message": msg,
                   "duration_ms": duration_ms}
        if ok:
            _emit("action_done", payload)
        else:
            payload.pop("ok")
            _MONITOR["last_error"] = f"{msg}"
            _emit("action_error", payload)

    def on_all_done():
        if profile.exit_after_complete and not is_entry:
            _emit("request_exit", profile.name, reason)

    def on_request_exit():
        _emit("request_exit", profile.name, reason)

    ex.action_start.connect(on_start)
    ex.action_finished.connect(on_finished)
    ex.finished_all.connect(on_all_done)
    ex.request_exit.connect(on_request_exit)
    ex.start()


# ───────────────────────────── 动作类型 ─────────────────────────────
def vibrance_probe():
    """数字振动能力检测（结构化字段，不拼中文句子）。"""
    try:
        from core import vibrance
        return vibrance.probe()
    except Exception as e:                     # noqa: BLE001
        return {"supported": False, "write_supported": False, "level": None,
                "min": None, "max": None, "default": None, "handles": [],
                "nvapi_path": "", "get_id": 0, "set_id": 0,
                "error": f"{type(e).__name__}: {e}"}


def vibrance_get():
    try:
        from core.vibrance import Vibrance, VibranceError
        v = Vibrance()
        if not v.supported:
            return {"error": v.last_error or "数字振动不可用"}
        return {"level": v.get_level(),
                "min": v.scale_range[0], "max": v.scale_range[1],
                "write_supported": v.write_supported}
    except Exception as e:                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def vibrance_set(level):
    try:
        from core.vibrance import Vibrance, VibranceError
        v = Vibrance()
        if not v.supported:
            return {"error": v.last_error or "数字振动不可用"}
        if not v.write_supported:
            return {"error": "数字振动写接口不可用（write_supported=False）"}
        out = v.set_level(int(level))
        back = v.get_level()
        return {"level": back, "requested": out["level"],
                "min": v.scale_range[0], "max": v.scale_range[1]}
    except VibranceError as e:
        return {"error": str(e)}
    except Exception as e:                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def vibrance_pending():
    """待恢复的数字振动项（结构给 UI，不拼中文句子）。"""
    try:
        from core.snapshot import SnapshotStore
        items = [it for it in SnapshotStore.pending_items()
                 if it.get("kind") == "vibrance"]
        cur = None
        try:
            from core.vibrance import Vibrance
            v = Vibrance()
            cur = v.get_level() if v.supported else None
        except Exception:                      # noqa: BLE001
            cur = None
        return {"items": [{"level": (it.get("desc") or "").replace("数字振动 ", ""),
                           "profile_id": it.get("profile_id"),
                           "name": it.get("name"), "at": it.get("at"),
                           "desc": it.get("desc")} for it in items],
                "current": cur}
    except Exception as e:                     # noqa: BLE001
        return {"items": [], "current": None, "error": f"{type(e).__name__}: {e}"}


def vibrance_pending_resolve(restore):
    """restore=True 恢复到原值；False 只清快照（不再提示）。"""
    try:
        from core.snapshot import SnapshotStore
        from core.vibrance import Vibrance
        v = Vibrance()
        if restore:
            if not v.supported:
                return {"restored": False, "error": v.last_error}
            # 恢复所有已登记的数字振动快照（不区分档案）
            pids = sorted({it.get("profile_id") for it in SnapshotStore.pending_items()
                           if it.get("kind") == "vibrance" and it.get("profile_id")})
            results = []
            for pid in pids:
                results.append(SnapshotStore.restore_for_kind(pid, "vibrance"))
            return {"restored": bool(results), "detail": str(results),
                    "level": v.get_level() if v.supported else None}
        cleared = 0
        for it in list(SnapshotStore.pending_items()):
            if it.get("kind") == "vibrance":
                cleared += 1
        SnapshotStore.drop_kind("vibrance")
        return {"restored": False, "cleared": cleared}
    except Exception as e:                     # noqa: BLE001
        return {"restored": False, "error": f"{type(e).__name__}: {e}"}


def vibrance_snapshot():
    try:
        from core.vibrance import Vibrance
        v = Vibrance()
        if not v.supported:
            return {"error": v.last_error or "数字振动不可用"}
        return {"snapshot": v.snapshot()}
    except Exception as e:                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def vibrance_restore():
    try:
        from core.vibrance import Vibrance
        v = Vibrance()
        if not v.supported:
            return {"error": v.last_error or "数字振动不可用"}
        ok = v.restore()
        return {"restored": ok, "level": v.get_level() if ok else None}
    except Exception as e:                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def list_action_types(lang=None):
    """[{type, name, hint, name_key, hint_key, runner}]。

    lang=None 跟随 core 当前语言；显式传 'zh' / 'en' 时按该语言返回，
    并带上 name_key / hint_key，前端可以自己再翻一次。
    runner=False 表示独立运行器不支持。
    """
    out = []
    vib_ok = None
    for item in ACTION_TYPES:
        atype = item["type"]
        if atype == "vibrance":
            if vib_ok is None:
                vib_ok = bool(vibrance_probe().get("supported"))
            if not vib_ok:
                continue
        cap = _actions.ACTION_CAPABILITIES.get(atype) or {}
        name, hint = _localized(atype, lang)
        out.append({
            "type": atype,
            "name": name,
            "hint": hint,
            "name_key": f"act.type.{atype}.name",
            "hint_key": f"act.type.{atype}.hint",
            "runner": bool(cap.get("runner", False)),
        })
    return out


# ══════════════ 实用工具（第 169 轮，全部薄封装 core） ══════════════
def shutdown_status():
    """本软件记录的计划关机状态（字段与 lite 的 describe_plan 对齐）。

    ★ 第 170 轮：不再猜 target。拿不到的字段一律 None，不编。
    """
    from core import tools
    rec = tools.pending_shutdown()
    if not rec:
        return {"active": False, "remain_seconds": 0,
                "minutes": None, "deadline": None}
    deadline = rec.get("deadline")
    remain = rec.get("remaining")
    if remain is None and isinstance(deadline, (int, float)):
        remain = deadline - time.time()
    return {
        "active": bool(rec.get("state") == tools.STATE_FUTURE),
        "remain_seconds": max(0, int(remain)) if isinstance(remain, (int, float)) else None,
        "minutes": rec.get("minutes"),
        "deadline": deadline if isinstance(deadline, (int, float)) else None,
    }


def shutdown_set(minutes):
    from core import tools
    ok, msg = tools.validate_minutes(str(minutes))
    if not ok:
        return {"ok": False, "remain": None, "error": msg}
    res = tools.schedule_shutdown(int(minutes))
    ok2 = bool(getattr(res, "ok", False))
    return {"ok": ok2, "remain": int(minutes) * 60,
            "error": "" if ok2 else getattr(res, "message", "")}


def shutdown_cancel():
    from core import tools
    ok, msg = tools.cancel_scheduled_shutdown()
    return {"ok": bool(ok), "message": msg}


def memory_clean():
    """回收各进程工作集。返回 {ok, cleaned_processes, message}。

    ★ 第 170 轮修正：旧实现把「进程数」塞进 freed_mb，UI 显示成 1952 MB，
      与 lite 文案（已清理 N 个进程）语义相反。这里不再出现 MB。
    """
    from core import optimize
    ok, msg = optimize.clean_memory()
    import re
    n = re.search(r"(\d+)", msg or "")
    return {"ok": bool(ok),
            "cleaned_processes": int(n.group(1)) if n else 0,
            "message": msg or ""}


def monitor_state():
    from core import monitor
    val = getattr(monitor, "LAST_ENABLED", None)
    return {"enabled": val, "count": int(getattr(monitor, "LAST_COUNT", 0) or 0)}


def monitor_toggle(enable=True):
    """开/关所有监视器。enable=False 时真正禁用（旧实现写死 True）。"""
    from core import monitor
    want = bool(enable)
    ok, msg = monitor.toggle_all_monitors(want)
    try:
        monitor.LAST_ENABLED = want if ok else getattr(monitor, "LAST_ENABLED", None)
    except Exception:                          # noqa: BLE001
        pass
    return {"enabled": (want if ok else None), "ok": bool(ok),
            "message": msg or ""}


def monitor_on():
    return monitor_toggle(True)


def monitor_off():
    return monitor_toggle(False)


def power_list_plans():
    from core import power_plan
    active, _name = power_plan.get_active_power_scheme()
    return [{"id": g, "name": n, "active": (g == active)}
            for g, n in power_plan.list_power_schemes()]


def power_apply(guid):
    from core import power_plan
    plan = {g: n for g, n in power_plan.list_power_schemes()}
    if guid not in plan:
        return {"ok": False, "error": f"电源计划不存在：{guid}"}
    ok, msg = power_plan.apply_power_plan(guid)
    return {"ok": bool(ok), "error": "" if ok else msg}


def winupdate_check():
    """★ 第 170 轮：read_status() 没有 pending 就返回 None，不许用 0 冒充。"""
    from core import windows_update
    st = windows_update.read_status()
    pending = st.get("pending")
    return {"ok": True,
            "pending_count": int(pending) if isinstance(pending, (int, float)) else None,
            "last_check": st.get("last_check"),
            "state": st.get("state")}


def winupdate_open():
    import subprocess as _sp
    try:
        _sp.Popen(["cmd", "/c", "start", "", "ms-settings:windowsupdate"],
                  shell=False)
        return {"ok": True}
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "error": str(e)}


# ══════════════ 一键优化 ══════════════
def _optimize_restore_text(it):
    """与 lite optimize_page._restore_text 同一套判断与文案。"""
    if getattr(it, "restore_supported", False):
        return _text("optimize.restore_yes" if it.restore_ready else "optimize.restore_none")
    if it.state == "unsupported":
        return _text("optimize.restore_unsupported")
    if it.state == "need_action":
        return _text("optimize.restore_na")
    return _text("optimize.restore_na")


def optimize_scan():
    """与 lite 同一入口 optimize.scan_all()；字段对齐 ScanResult 全部展示所需。"""
    from core import optimize
    results = optimize.scan_all() or []
    items = []
    for it in results:
        items.append({
            "id": getattr(it, "item_id", ""),
            "title": getattr(it, "name", ""),
            "desc": getattr(it, "desc", ""),
            "desc_short": getattr(it, "desc_short", ""),
            "risk": getattr(it, "risk", ""),
            "applies": getattr(it, "applies", ""),
            "state": getattr(it, "state", ""),
            "state_text": getattr(it, "state_text", ""),
            "detail": getattr(it, "detail", ""),
            "hint": getattr(it, "hint", ""),
            "restore_supported": bool(getattr(it, "restore_supported", False)),
            "restore_ready": bool(getattr(it, "restore_ready", False)),
            "restore_text": _optimize_restore_text(it),
            "can_apply": bool(getattr(it, "can_apply", False)),
            "auto_select": bool(getattr(it, "auto_select", False)),
            "user_decide": bool(getattr(it, "user_decide", False)),
            "requires_restart": bool(getattr(it, "requires_restart", False)),
            "toggle": bool(getattr(it, "toggle", False)),
        })
    return {"items": items, "summary": f"{len(items)} 项"}


def optimize_apply(ids):
    from core import optimize
    results = optimize.apply_items(list(ids or [])) or []
    applied, failed, detail = [], [], []
    for r in results:
        (applied if r.ok else failed).append(r.item_id)
        detail.append({"id": r.item_id, "ok": bool(r.ok),
                       "status": getattr(r, "status", ""), "msg": getattr(r, "msg", "")})
    return {"applied": applied, "failed": failed, "results": detail}


def optimize_revert(ids):
    """撤销：走 lite 同一条 restore_items（内部用 SnapshotStore 还原）。"""
    from core import optimize
    if not ids:
        return {"reverted": [], "failed": [], "results": []}
    results = optimize.restore_items(list(ids)) or []
    reverted, failed, detail = [], [], []
    for r in results:
        (reverted if r.ok else failed).append(r.item_id)
        detail.append({"id": r.item_id, "ok": bool(r.ok),
                       "status": getattr(r, "status", ""), "msg": getattr(r, "msg", "")})
    return {"reverted": reverted, "failed": failed, "results": detail}


def optimize_state():
    from core import optimize
    try:
        results = optimize.scan_all() or []
    except Exception:                          # noqa: BLE001
        results = []
    return {"applied": [it.item_id for it in results
                        if getattr(it, "state", "") == "optimized"]}


# ══════════════ ICC ══════════════
def _icc_path_key(path):
    """ICC 路径比较键：分隔符归一 + 大小写不敏感 + normpath。

    第 186 轮：既有用户库里同一条 ICC 被存成两种写法
    （C:////Windows////...///1.icc 与 C:////WINDOWS////...////1.icc），
    显示层按「同路径忽略大小写视为同一条」去合并。用户数据一个字节都不删。
    """
    p = str(path or "").replace("/", "\\")
    try:
        return os.path.normcase(os.path.normpath(p))
    except Exception:                          # noqa: BLE001
        return os.path.normcase(p)


def icc_list():
    from core import icc_library
    raw = icc_library.list_icc() or []
    active = icc_library.get_active_icc()
    active_key = _icc_path_key(active) if active else ""

    # 先按路径键分组，每组挑一条代表：已应用的优先，其次写法更规整的（分隔符少）
    groups = {}
    order = []
    for f in raw:
        if isinstance(f, dict):
            path = f.get("path", "")
            name = f.get("name") or os.path.basename(path)
        else:
            path = str(f)
            name = os.path.basename(path)
        key = _icc_path_key(path)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((path, name))

    out = []
    for key in order:
        cands = groups[key]
        best = sorted(cands,
                      key=lambda c: (0 if (active_key and key == active_key) else 1,
                                     str(c[0]).count("//") + str(c[0]).count("\\\\"),
                                     len(str(c[0]))))[0]
        path, name = best
        out.append({"path": path, "name": name,
                    "applied": bool(active_key and key == active_key),
                    "is_default": False,
                    "duplicates": len(cands)})
    return out


def icc_import(path):
    from core import icc_library
    if not path or not os.path.isfile(path):
        return {"ok": False, "error": f"文件不存在：{path}"}
    res = icc_library.add_icc(path)
    ok, msg = res[0], res[1]          # add_icc 返回 (ok, msg, files)
    return {"ok": bool(ok), "error": "" if ok else msg,
            "name": os.path.basename(path)}


def icc_apply(path):
    from core import icc_library
    ok, msg = icc_library.apply_icc(path)
    return {"ok": bool(ok), "applied": path if ok else None,
            "error": "" if ok else msg}


def icc_cancel():
    from core import icc_library
    ok, msg = icc_library.cancel_icc()
    return {"ok": bool(ok), "error": "" if ok else msg}


def icc_diagnose():
    from core import sys_settings
    return {"ready": bool(sys_settings.icc_api_ready()),
            "current": sys_settings.get_current_icc()}


def icc_remove(path):
    """从 ICC 文件库移除（只动文件库，不写系统关联）。"""
    from core import icc_library
    ok, msg, _files = icc_library.remove_icc(path)
    return {"ok": bool(ok), "error": "" if ok else msg,
            "name": os.path.basename(str(path or ""))}


def icc_open_dir():
    """打开 ICC 目录（与 lite「打开目录」同一入口）。"""
    from core import icc_library
    ok, msg = icc_library.open_icc_dir()
    return {"ok": bool(ok), "error": "" if ok else msg, "path": str(msg or "")}


def icc_curve_info(path):
    """曲线摘要：{has_curve, severity, reasons}，供应用前提示。"""
    from core import icc_library
    has_curve, dev = icc_library.curve_info(path)
    quality = icc_library.curve_quality(path)
    return {"has_curve": bool(has_curve), "deviation": float(dev or 0),
            "severity": str(quality.get("severity") or "ok"),
            "reasons": list(quality.get("reasons") or [])}


def icc_export_diag(screenshot_png=None, gray_png=None):
    """导出诊断包；plus 截图由壳层传入，core 不依赖 Qt。"""
    from core import diagnose
    ok, msg = diagnose.export(screenshot_png=screenshot_png, gray_png=gray_png)
    return {"ok": bool(ok), "error": "" if ok else str(msg),
            "path": str(msg or "") if ok else ""}


def icc_default_get():
    """读取本机默认 ICC 记录；首次读时按 lite 口径落 Config。

    键名沿用 lite：icc_default_paths / icc_default_captured。
    """
    from core.config import Config
    from core import icc_library
    saved = Config.get("icc_default_paths")
    if isinstance(saved, list) and saved:
        paths = [p for p in saved if isinstance(p, str) and p]
    else:
        paths = icc_library.baseline_paths()
        if not paths:
            cur = icc_library.get_active_icc()
            paths = [cur] if cur else []
        if paths:
            from datetime import datetime
            Config.set("icc_default_paths", paths)
            Config.set("icc_default_captured",
                       datetime.now().strftime("%Y-%m-%d %H:%M"))
            Config.save()
    return {
        "paths": paths,
        "names": [os.path.basename(p) for p in paths],
        "captured": str(Config.get("icc_default_captured") or ""),
        "has_baseline": bool(icc_library.has_baseline()),
        "current": str(icc_library.get_active_icc() or ""),
    }


def icc_default_set(paths):
    """把给定路径记为本机默认 ICC（与 lite _set_default_profile 同键）。"""
    from core.config import Config
    from datetime import datetime
    clean = [str(p) for p in (paths or []) if isinstance(p, str) and p]
    if not clean:
        return {"ok": False, "error": "没有可记录的 ICC 路径"}
    Config.set("icc_default_paths", clean)
    Config.set("icc_default_captured", datetime.now().strftime("%Y-%m-%d %H:%M"))
    Config.save()
    return icc_default_get()


def icc_default_detect():
    """重新检测默认 ICC：清旧记录 → ensure_baseline → 读回。"""
    from core.config import Config
    from core import icc_library
    Config.set("icc_default_paths", [])
    Config.set("icc_default_captured", "")
    Config.save()
    ok, msg = icc_library.ensure_baseline()
    out = icc_default_get()
    out["ok"] = bool(ok or out.get("paths"))
    out["error"] = "" if out["ok"] else str(msg or "读不到显示器关联项")
    return out


def icc_default_restore():
    """真实还原本机默认 ICC：有基线走 restore_original，否则应用记录的默认。"""
    from core import icc_library
    info = icc_default_get()
    if not info.get("has_baseline") and not info.get("paths"):
        return {"ok": False, "error": "没有可还原的默认 ICC 记录"}
    if info.get("has_baseline"):
        ok, msg = icc_library.restore_original()
    else:
        ok, msg = icc_library.apply_icc(info["paths"][0])
    return {"ok": bool(ok), "error": "" if ok else str(msg),
            "msg": str(msg or "")}


# ══════════════ 全局设置 ══════════════
SETTING_KEYS = ("language", "notify_each_action", "notify_on_complete",
                "autostart", "always_admin", "auto_start_monitor",
                "restore_prompt")


def settings_get():
    """键名/默认值与 lite settings_page 完全一致。"""
    from core.config import Config
    from core import autostart
    try:
        a_on = bool(autostart.task_enabled())
    except Exception:                          # noqa: BLE001
        a_on = False
    return {
        "language": Config.get("language") or "zh",
        "notify_each_action": bool(Config.get("notify_each_action", True)),
        "notify_on_complete": bool(Config.get("notify_on_complete", True)),
        "autostart": a_on,
        "always_admin": bool(Config.get("always_admin", True)),
        "auto_start_monitor": bool(Config.get("auto_start_monitor", False)),
        "restore_prompt": bool(Config.get("restore_prompt", True)),
    }


def settings_set(key, value, replace=False):
    from core.config import Config
    if key not in SETTING_KEYS:
        return {"ok": False, "error": f"未知设置项：{key}"}
    if key == "autostart":
        from core import autostart
        if value:
            other = autostart.other_task_present()
            if other:
                if not replace:
                    return {"ok": False, "code": "LITE_TASK_EXISTS",
                            "need_choice": True,
                            "error": f"lite 版自启任务已存在（{other}），请先选择替换还是保留"}
                ok_del, msg_del = autostart.delete_task_named(other)
                if not ok_del:
                    return {"ok": False, "code": "LITE_DELETE_FAIL", "error": msg_del}
        ok, msg = (autostart.enable() if value else autostart.disable())
        if not ok:
            code = "SCHTASKS_BLOCKED" if autostart.looks_blocked(msg) else "AUTOSTART_FAIL"
            return {"ok": False, "code": code, "error": msg}
    if key == "language":
        from core import i18n
        i18n.set_language(value)
    try:
        Config.set(key, value)
        Config.save()
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "error": f"保存失败：{e}"}
    return {"ok": True, "key": key, "value": value}


def power_restore():
    from core import power_plan
    ok, msg = power_plan.restore_power_plan()
    return {"ok": bool(ok), "message": msg or ""}


def power_lock():
    from core import power_plan
    ok, msg = power_plan.lock_power_plan()
    return {"ok": bool(ok), "locked": bool(power_plan.is_power_plan_locked()), "message": msg or ""}


def power_unlock():
    from core import power_plan
    ok, msg = power_plan.unlock_power_plan()
    return {"ok": bool(ok), "locked": bool(power_plan.is_power_plan_locked()), "message": msg or ""}


def power_lock_state():
    from core import power_plan
    return {"locked": bool(power_plan.is_power_plan_locked())}


def power_presets():
    from core import power_plan
    out = []
    for p in power_plan.list_presets() or []:
        out.append({"key": p.get("key", ""), "name": p.get("name", ""),
                    "desc": p.get("description", "") or p.get("desc", ""),
                    "side_effects": p.get("side_effects", "")})
    return out


def power_apply_preset(key):
    from core import power_plan
    if not key or power_plan.get_preset(key) is None:
        return {"ok": False, "message": f"未知的电源预设：{key}"}
    ok, msg = power_plan.apply_preset(key)
    return {"ok": bool(ok), "message": msg or ""}


# ══════════════ 日志 / 关于 ══════════════
def logs_read(level=None, since=None, limit=200):
    """读当天日志。兼容两种落盘格式：
    新格式 `[2026-12-15 14:38:38] [INFO] 消息`；旧格式 `时间 | 级别 | 消息`。
    """
    from core.logger import Logger
    import re as _re
    # 旧版 plus 没调过 Logger.init()：日志目录为空时 read_today() 恒为空串
    if getattr(Logger, "_log_dir", None) is None:
        try:
            Logger.init()
        except Exception:                      # noqa: BLE001
            pass
    text = Logger.read_today() or ""
    rows = []
    for line in text.splitlines():
        m = _re.match(r"^\[([^\]]+)\]\s*\[(INFO|WARN|WARNING|ERROR)\]\s?(.*)$", line)
        if m:
            t, lv, msg = m.group(1), m.group(2), m.group(3)
        else:
            parts = line.split(" | ", 2)
            if len(parts) < 3:
                continue
            t, lv, msg = parts[0], parts[1], parts[2]
        if lv == "WARNING":
            lv = "WARN"
        if level and lv != level:
            continue
        if since and t < since:
            continue
        rows.append({"time": t, "level": lv, "msg": msg})
    return rows[-int(limit):]


def logs_clear():
    from core.logger import Logger
    try:
        if getattr(Logger, "_log_dir", None) is None:
            Logger.init()
        path = Logger.current_file
        if path and os.path.exists(path):
            open(path, "w", encoding="utf-8").close()
        return {"ok": True}
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "error": str(e)}


def logs_open_folder():
    from core.logger import Logger
    try:
        Logger.open_folder()
        return {"ok": True}
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "error": str(e)}


def winupdate_stop():
    from core import windows_update
    ok, code, detail = windows_update.stop_updates()
    return {"ok": bool(ok), "code": code or "", "detail": detail or ""}


def winupdate_resume():
    from core import windows_update
    ok, code, detail = windows_update.resume_updates()
    return {"ok": bool(ok), "code": code or "", "detail": detail or ""}


def about_info():
    from core import appinfo
    from core.config import Config
    try:
        from app.main_plus import webview2_version as _wv
        wv = _wv()
    except Exception:                          # noqa: BLE001
        wv = ""
    # 第 186 轮：给 plus 关于页「运行环境」四格补齐真实值（版本/系统/配置位置/权限）。
    # 只做加法，老字段一个不动，lite 与既有探针继续可用。
    try:
        sys_name = f"{platform.system()} {platform.release()} · {platform.machine()}"
    except Exception:                          # noqa: BLE001
        sys_name = ""
    try:
        cfg_path = str(getattr(Config, "_path", "") or "")
        if not cfg_path:
            cfg_path = os.path.join(os.environ.get("APPDATA", ""),
                                    "DongyuTool", "config.json")
    except Exception:                          # noqa: BLE001
        cfg_path = ""
    try:
        from core import elevate as _el
        is_admin = bool(_el.is_admin())
    except Exception:                          # noqa: BLE001
        is_admin = None
    return {"version": getattr(appinfo, "APP_VERSION", ""),
            "core_version": getattr(appinfo, "APP_VERSION", ""),
            "webview2_version": wv,
            "build_time": getattr(appinfo, "BUILD_TIME", ""),
            "system": sys_name,
            "config_path": cfg_path,
            "is_admin": is_admin}


# ══════════════ 显示器列表（第 171 轮，真实枚举，不再用 mock） ══════════════
def displays_list():
    r"""枚举活动显示器：{monitors:[{name, device, res, hz, on}], error:""}。

    - name：EnumDisplayDevicesW 监视器层的 DeviceString（友好名），取不到用 \.\DISPLAYn
    - res/hz：EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS) 的真实当前模式
    - 失败返回 monitors=[] 且 error 非空，绝不回退到任何写死数据
    """
    import ctypes
    import ctypes.wintypes as wt
    try:
        from core import sys_settings
        user32 = ctypes.windll.user32

        class _DDW(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD),
                        ("DeviceName", wt.WCHAR * 32),
                        ("DeviceString", wt.WCHAR * 128),
                        ("StateFlags", wt.DWORD),
                        ("DeviceID", wt.WCHAR * 128),
                        ("DeviceKey", wt.WCHAR * 128)]

        user32.EnumDisplayDevicesW.argtypes = [wt.LPCWSTR, wt.DWORD,
                                               ctypes.POINTER(_DDW), wt.DWORD]
        user32.EnumDisplayDevicesW.restype = wt.BOOL
        user32.EnumDisplaySettingsW.argtypes = [wt.LPCWSTR, wt.DWORD,
                                                ctypes.c_void_p]
        user32.EnumDisplaySettingsW.restype = wt.BOOL

        out = []
        idx = 0
        while True:
            dd = _DDW()
            dd.cb = ctypes.sizeof(_DDW)
            if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
                break
            idx += 1
            if not (dd.StateFlags & 0x1):          # DISPLAY_DEVICE_ACTIVE
                continue
            device = dd.DeviceName
            name = ""
            mon = _DDW()
            mon.cb = ctypes.sizeof(_DDW)
            if user32.EnumDisplayDevicesW(device, 0, ctypes.byref(mon), 0):
                name = (mon.DeviceString or "").strip()
            if not name:
                name = device

            res = None
            hz = None
            dm = sys_settings.DEVMODE()
            dm.dmSize = ctypes.sizeof(sys_settings.DEVMODE)
            if user32.EnumDisplaySettingsW(device, -1, ctypes.byref(dm)):
                res = f"{dm.dmPelsWidth}x{dm.dmPelsHeight}"
                hz = int(dm.dmDisplayFrequency)
            out.append({"name": name, "device": device, "res": res,
                        "hz": hz, "on": True})
        return {"monitors": out, "error": ""}
    except Exception as e:                         # noqa: BLE001
        return {"monitors": [], "error": f"{type(e).__name__}: {e}"}


# ══════════════ 主题色持久化（与 lite 共用 Config 键 "accent"，存 #RRGGBB） ══════════════
def accent_get():
    """读已保存的主题色；空串表示未设置（用默认蓝）。"""
    v = Config.get("accent", "") or ""
    return {"accent": str(v)}


def accent_set(value):
    """写主题色：只接受 #RRGGBB 或空串（空串 = 恢复默认）。"""
    v = str(value or "").strip()
    if v:
        if len(v) != 7 or not v.startswith("#"):
            return {"ok": False, "error": f"非法主题色：{value}"}
        try:
            int(v[1:], 16)
        except ValueError:
            return {"ok": False, "error": f"非法主题色：{value}"}
    try:
        Config.set("accent", v)
        Config.save()
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "error": f"保存失败：{e}"}
    return {"ok": True, "accent": v}


# ══════════════ 启动恢复（plus 恢复对话框，与 lite RecoveryDialog 同一 SnapshotStore） ══════════════
def _restore_current_text(kind):
    """当前系统值的人类可读文本，失败返回空串（只做展示，不参与写入）。"""
    try:
        if kind == "resolution":
            from core import sys_settings
            cur = sys_settings.get_current_resolution() or {}
            if cur:
                return f"{cur.get('w')}x{cur.get('h')}@{cur.get('hz')}Hz"
        if kind == "icc":
            from core import sys_settings
            p = sys_settings.get_current_icc() or ""
            if p:
                return os.path.basename(p)
        if kind == "vibrance":
            from core.vibrance import Vibrance
            v = Vibrance()
            if v.supported:
                return str(v.get_level())
    except Exception:                          # noqa: BLE001
        return ""
    return ""


def restore_pending():
    """列出待恢复快照：每条含 uid/kind/kind_name/profile_id/name/原值 desc/当前值 current。"""
    from core.snapshot import SnapshotStore
    out = []
    for it in SnapshotStore.pending_items():
        out.append({
            "uid": it.get("uid"),
            "kind": it.get("kind"),
            "kind_name": it.get("kind_name"),
            "profile_id": it.get("profile_id"),
            "name": it.get("name", ""),
            "desc": it.get("desc", ""),
            "at": it.get("at", ""),
            "current": _restore_current_text(it.get("kind")),
        })
    return {"items": out,
            "prompt": bool(Config.get("restore_prompt", True))}


def restore_apply(uids):
    """只恢复勾选的快照组（uid 列表）；结果 [{'name','ok','msg'}]，剩多少条一并回传。"""
    from core.snapshot import SnapshotStore
    want = set()
    for u in (uids or []):
        try:
            want.add(int(u))
        except (TypeError, ValueError):
            continue
    items = [it for it in SnapshotStore.pending_items() if it.get("uid") in want]
    if not items:
        return {"results": [], "remaining": len(SnapshotStore.pending_items()),
                "restored": 0}
    raw = SnapshotStore.restore_selected(items) or []
    results = []
    for name, ok, msg in raw:
        results.append({"name": str(name), "ok": bool(ok), "msg": str(msg)})
    return {"results": results,
            "restored": sum(1 for r in results if r["ok"]),
            "remaining": len(SnapshotStore.pending_items())}


def restore_discard():
    """放弃全部待恢复快照：直接清空（防反复弹）。"""
    from core.snapshot import SnapshotStore
    n = len(SnapshotStore.pending_items())
    SnapshotStore.clear()
    return {"ok": True, "cleared": n}


# ══════════════ 管理员提权（转发 core.elevate） ══════════════
def elevate_state():
    from core import elevate
    try:
        return {"is_admin": bool(elevate.is_admin())}
    except Exception as e:                     # noqa: BLE001
        return {"is_admin": False, "error": f"{type(e).__name__}: {e}"}


def relaunch_as_admin():
    """已是管理员 → 明确提示不重启；否则调 core.elevate.relaunch_as_admin()。"""
    from core import elevate
    try:
        if elevate.is_admin():
            return {"ok": False, "already_admin": True, "relaunch": False,
                    "message": "已经是管理员", "error": ""}
        ok = bool(elevate.relaunch_as_admin())
        if ok:
            return {"ok": True, "already_admin": False, "relaunch": True,
                    "message": "", "error": ""}
        return {"ok": False, "already_admin": False, "relaunch": False,
                "message": "", "error": "UAC 被取消或启动失败"}
    except Exception as e:                     # noqa: BLE001
        return {"ok": False, "already_admin": False, "relaunch": False,
                "message": "", "error": f"{type(e).__name__}: {e}"}
