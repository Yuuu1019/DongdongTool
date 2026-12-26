"""
系统设置快照与恢复

- 进入动作修改系统设置（分辨率 / ICC）前记录原值
- 退出条件满足时按 LIFO 所有权规则恢复：
    多个档案先后修改同一设置时，先退出的档案不覆盖还在使用的档案；
    中间档被移除时，其基准值沿栈向下传递，最终退出的档案恢复原始值
- 快照持久化到本地，软件异常退出后下次启动可提示恢复
"""

import copy
import json
import os
from datetime import datetime

from core.logger import Logger
from core import sys_settings
from core import win_settings

SNAPSHOT_VERSION = 1

KIND_NAMES = {
    "resolution": "分辨率",
    "icc": "ICC 色彩",
    "registry": "系统设置",
    "mouse": "鼠标设置",
    "power": "电源计划",
    "vibrance": "数字振动",
}


def _apply(kind, before):
    if kind == "resolution":
        return sys_settings.set_resolution(
            before.get("w", 0), before.get("h", 0), before.get("hz")
        )
    if kind == "icc":
        return sys_settings.set_icc(before)
    if kind == "registry":
        return win_settings.restore_value(before)
    if kind == "mouse":
        return win_settings.restore_mouse_params(before)
    if kind == "power":
        return win_settings.set_active_power_scheme(before.get("guid"))
    if kind == "vibrance":
        try:
            from core.vibrance import Vibrance, VibranceError
            v = Vibrance()
            if not v.write_supported:
                return False, "数字振动写接口不可用，无法恢复"
            v.set_level(int(before.get("level", 50)))
            return True, f"数字振动已恢复为 {before.get('level')}"
        except Exception as e:                 # noqa: BLE001
            return False, f"数字振动恢复失败：{e}"
    return False, f"不支持的设置类型：{kind}"


def _fmt_before(kind, before):
    if kind == "resolution":
        return f"{before.get('w')}x{before.get('h')}@{before.get('hz')}Hz"
    if kind == "registry":
        if not before.get("exists"):
            return f"{before.get('name')}（原本未设置）"
        return f"{before.get('name')} = {before.get('value')}"
    if kind == "mouse":
        return f"鼠标参数 {before.get('params')}"
    if kind == "power":
        return f"电源计划 {before.get('name') or ''}（{before.get('guid')}）"
    if kind == "vibrance":
        return f"数字振动 {before.get('level')}"
    return os.path.basename(str(before))


def _setting_key(kind, entry):
    """同一项设置的唯一标识：LIFO 所有权只在这一范围内生效。

    分辨率 / ICC 各自是一项全局设置；注册表按 (path, name) 区分，
    因此不同程序 / 不同注册表值的快照互相独立，互不覆盖。
    """
    before = entry.get("before") or {}
    if kind == "registry":
        return ("registry", before.get("path"), before.get("name"))
    return (kind,)


def _folded_text(n: int) -> str:
    try:
        from core.i18n import _ as _tr
        return _tr("snapshot.folded").format(n=n)
    except Exception:                          # noqa: BLE001
        return f"另有 {n} 条历史已折叠"


class SnapshotStore:
    _path = ""
    _stacks = {}   # kind -> [ {profile_id, name, before, at}, ... ]（栈底→栈顶）

    # ── 初始化 / 持久化 ──
    @classmethod
    def init(cls, path_override=None):
        cls._stacks = {}
        cls._path = str(path_override) if path_override else ""
        if cls._path and os.path.exists(cls._path):
            cls._load()

    @classmethod
    def _collapse_to_baseline(cls, kind, entries):
        """每组 (kind, 档案[, 注册表键]) 只保留最早一条，返回 (kept, dropped)。"""
        first = {}
        order = []
        for e in entries:
            key = (kind, e.get("profile_id")) if kind != "registry" \
                else (kind, e.get("profile_id"), _setting_key(kind, e))
            if key not in first:
                first[key] = e
                order.append(key)
        kept = [first[k] for k in order]
        return kept, len(entries) - len(kept)

    @classmethod
    def _load(cls):
        try:
            with open(cls._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            stacks = data.get("stacks", {}) if isinstance(data, dict) else {}
            migrated = False
            for kind, entries in stacks.items():
                if kind not in KIND_NAMES or not isinstance(entries, list):
                    continue
                clean = [e for e in entries
                         if isinstance(e, dict) and "before" in e]
                kept, dropped = cls._collapse_to_baseline(kind, clean)
                if dropped:
                    migrated = True
                    Logger.info(
                        f"快照迁移：{KIND_NAMES[kind]} 折叠 {dropped} 条历史，"
                        f"保留基线 {len(kept)} 条")
                if kept:
                    cls._stacks[kind] = kept
            if migrated:
                cls._persist()
        except Exception as e:
            print(f"恢复状态加载失败：{e}（已备份）")
            cls._backup_corrupt()

    @classmethod
    def _backup_corrupt(cls):
        try:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = cls._path + f".corrupt-{ts}"
            os.replace(cls._path, backup)
            print(f"损坏的恢复状态已备份为：{backup}")
        except Exception as e:
            print(f"备份恢复状态失败：{e}")

    @classmethod
    def _persist(cls):
        if not cls._path:
            return True   # 未初始化（测试等场景）：只保存在内存
        try:
            tmp = cls._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {"version": SNAPSHOT_VERSION, "stacks": cls._stacks},
                    f, ensure_ascii=False, indent=2
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, cls._path)
            return True
        except Exception as e:
            print(f"恢复状态保存失败：{e}")
            return False

    # ── 记录快照 ──
    @classmethod
    def _compact(cls, kind, entries):
        """折叠同一条所有权链上「原值完全相同」的相邻重复条目。

        旧版「工具 → 电源计划」每次手动切换都记一条快照，同样的原值会堆出
        三、四行，恢复弹窗里就是一片重复项。同一原值重复记录对恢复没有任何
        意义，保留最早一条即可；不同原值的链路顺序原样不动，LIFO 语义不变。
        """
        kept = []
        last_fp = {}
        for e in entries:
            key = _setting_key(kind, e)
            fp = (
                e.get("profile_id"),
                json.dumps(e.get("before"), sort_keys=True, ensure_ascii=False),
            )
            if last_fp.get(key) == fp:
                continue
            last_fp[key] = fp
            kept.append(e)
        return kept

    @classmethod
    def capture(cls, profile_id, profile_name, kind, before):
        """在修改设置前调用，记录原值。

        返回是否记录成功：写盘失败时回滚内存条目并返回 False，
        调用方必须据此放弃本次系统修改（否则会出现改了却无法恢复的状态）。
        同一项设置、同一档案、同一原值已经记过（中间没有别的改动）时不再
        重复入栈——重复恢复同一原值毫无意义，只会把恢复列表撑长。
        """
        if kind not in KIND_NAMES or not profile_id:
            return False
        entry = {
            "profile_id": profile_id,
            "name": profile_name,
            "before": before,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        stack = cls._stacks.setdefault(kind, [])
        chain_key = _setting_key(kind, entry)

        # ★ 第 168 轮：同一 (kind, profile_id) 只保留最早一条。
        #   前一次没恢复（异常退出/崩溃）时再记的「原值」其实是软件自己改出来的
        #   中间值，记下来只会让恢复弹窗堆几十条、并把用户往错误的值上还原。
        #   注册表按 (path, name) 再细分，避免不同键互相吞掉。
        for prev in stack:
            if prev.get("profile_id") != profile_id:
                continue
            if _setting_key(kind, prev) != chain_key:
                continue
            Logger.info(
                f"已有同档案同项快照，跳过重复记录：{profile_name} · "
                f"{KIND_NAMES[kind]} {_fmt_before(kind, before)}"
            )
            return True
        stack.append(entry)
        if not cls._persist():
            # 磁盘没写成功：不留只在内存里的假快照
            stack.remove(entry)
            if not stack:
                del cls._stacks[kind]
            Logger.error(
                f"快照保存失败，未记录：{profile_name} · {KIND_NAMES[kind]}"
            )
            return False
        Logger.info(
            f"已记录快照：{profile_name} · {KIND_NAMES[kind]} "
            f"原值 {_fmt_before(kind, before)}"
        )
        return True

    # ── 恢复 ──
    # ── 恢复失败时的持久化收尾 ──
    @classmethod
    def _finish_restore(cls, results, backup, changed):
        """恢复改动后落盘；失败时回滚内存并如实报告。

        实际执行顺序是：先改真实系统设置，再写盘。写盘失败时磁盘快照
        还是恢复前的原样，因此把内存回滚到同一状态：
        - 已恢复的系统设置保持生效（重试时再次写入同一原值，幂等安全）；
        - 快照条目全部保留，重启或下次恢复时可安全重试；
        - 中间档案传递过的 before 值随回滚撤销，不会污染上层条目。
        """
        if not changed:
            return
        if cls._persist():
            return
        cls._stacks = backup
        Logger.error("恢复状态保存失败：已回滚内存快照，保留待重试")
        results.append((
            "保存恢复状态",
            False,
            "恢复状态保存失败：已恢复的设置保持生效，快照保留待重试",
        ))


    # ── 基线组（第 168 轮）──────────────────────────────────────────
    @classmethod
    def _groups(cls):
        """(kind, profile_id) -> 条目列表（按原始顺序，最早的在前）。

        注册表额外按 (path, name) 分组，避免不同键被合成一组。
        """
        out = {}
        for kind, stack in cls._stacks.items():
            for entry in stack:
                pid = entry.get("profile_id")
                key = (kind, pid) if kind != "registry" else (kind, pid, _setting_key(kind, entry))
                out.setdefault(key, []).append(entry)
        return out

    @classmethod
    def _apply_baseline(cls, key, entries, results, changed_ref):
        """只应用该组最早一条的 before，然后把整组删掉。"""
        kind = key[0]
        entry = entries[0]
        before = entry.get("before") or {}
        ok, msg = _apply(kind, before if isinstance(before, dict) else {})
        name = KIND_NAMES.get(kind, kind)
        if not ok:
            Logger.error(f"{name}恢复失败：{msg}")
            results.append((f"恢复{name}", False, msg))
            return False
        changed_ref.append(True)
        cls._stacks[kind] = [e for e in cls._stacks.get(kind, []) if e not in entries]
        if not cls._stacks[kind]:
            cls._stacks.pop(kind, None)
        Logger.info(f"已恢复{name}（{entry.get('name', '')}）：{_fmt_before(kind, before)}")
        results.append((f"恢复{name}", True,
                        f"已恢复为 {_fmt_before(kind, before)}"))
        return True

    @classmethod
    def restore_for_profile(cls, profile_id):
        """档案退出时调用：把该档案的每一项设置恢复到**最早那条**原值。

        ★ 第 168 轮：不再 LIFO 连续弹栈。历史遗留（异常退出没恢复）会让同一
        项设置堆几十条中间值，逐条应用等于把分辨率来回写几十次。
        """
        results = []
        changed = []
        backup = copy.deepcopy(cls._stacks)
        for key, entries in list(cls._groups().items()):
            if key[1] != profile_id:
                continue
            cls._apply_baseline(key, entries, results, changed)
        cls._finish_restore(results, backup, bool(changed))
        return results

    @classmethod
    def _restore_owned_group(cls, kind, group, profile_id, results):
        """在单条所有权链内恢复该档案的条目；返回 (剩余条目, 是否有改动)。"""
        changed = False

        # 1) 链顶连续属于自己的条目：弹栈并恢复原值
        while group and group[-1].get("profile_id") == profile_id:
            entry = group.pop()
            changed = True
            ok, msg = _apply(kind, entry["before"])
            name = KIND_NAMES[kind]
            if ok:
                Logger.info(
                    f"已恢复{name}（{entry.get('name', '')}）："
                    f"{_fmt_before(kind, entry['before'])}"
                )
                results.append((
                    f"恢复{name}",
                    True,
                    f"已恢复为 {_fmt_before(kind, entry['before'])}",
                ))
            else:
                # 恢复失败：保留快照，下次启动可重试
                group.append(entry)
                Logger.error(f"{name}恢复失败：{msg}")
                results.append((f"恢复{name}", False, msg))
                return group, changed   # 本链整体保留待重试

        # 2) 链中间属于自己的条目：移除，并把基准值传递给上方条目
        own = [i for i, e in enumerate(group)
               if e.get("profile_id") == profile_id]
        if own:
            changed = True
            own_set = set(own)
            for i in sorted(own):
                if i + 1 < len(group):
                    group[i + 1]["before"] = group[i]["before"]
            group = [e for i, e in enumerate(group) if i not in own_set]

        return group, changed

    @classmethod
    def restore_for_kind(cls, profile_id, kind):
        """只恢复某个档案、某一类设置（vibrance 退出动作用）：基线 + 清空该组。"""
        if kind not in KIND_NAMES or not profile_id:
            return False, "参数不完整"
        results = []
        changed = []
        backup = {k: list(v) for k, v in cls._stacks.items()}
        hit = False
        for key, entries in list(cls._groups().items()):
            if key[0] != kind or key[1] != profile_id:
                continue
            hit = True
            cls._apply_baseline(key, entries, results, changed)
        if not hit:
            return False, "没有可恢复的原始值"
        cls._finish_restore(results, backup, bool(changed))
        ok_all = all(r[1] for r in results)
        return ok_all, "；".join(r[2] for r in results)

    @classmethod
    def restore_all(cls):
        """恢复所有剩余快照：每 (kind, 档案) 只应用最早一条，然后清空该组。"""
        results = []
        changed = []
        backup = copy.deepcopy(cls._stacks)
        for key, entries in list(cls._groups().items()):
            cls._apply_baseline(key, entries, results, changed)
        cls._finish_restore(results, backup, bool(changed))
        return results

    # ── 查询 / 清理 ──
    @classmethod
    def profile_has_pending(cls, profile_id):
        return any(
            e.get("profile_id") == profile_id
            for stack in cls._stacks.values() for e in stack
        )

    @classmethod
    def peek_before(cls, profile_id, kind=None):
        """读取该档案最近一条快照的「原值」，不弹出（只读）。

        供恢复前确认快照可读、恢复后读回验证结果使用；没有则返回 None。
        """
        stacks = [cls._stacks[kind]] if kind else list(cls._stacks.values())
        for stack in stacks:
            for entry in reversed(stack):
                if entry.get("profile_id") == profile_id:
                    return entry.get("before")
        return None

    @classmethod
    def has_pending(cls):
        return any(cls._stacks.values())

    @classmethod
    def pending_items(cls):
        """枚举待恢复项：每个 (kind, 档案) 只返回 1 条（最早的基线）。

        旧实现把栈里每条都列出来，异常退出几次就会变成几十行重复项；
        现在多出来的历史只在描述里写一句「另有 N 条历史已折叠」。
        """
        items = []
        for key, entries in cls._groups().items():
            kind, pid = key[0], key[1]
            first = entries[0]
            folded = max(len(entries) - 1, 0)
            desc = _fmt_before(kind, first.get("before") or {})
            if folded:
                desc += "（" + _folded_text(folded) + "）"
            items.append({
                "kind": kind,
                "kind_name": KIND_NAMES.get(kind, kind),
                "profile_id": pid,
                "name": first.get("name", ""),
                "desc": desc,
                "at": first.get("at", ""),
                "folded": folded,
                "count": len(entries),
            })
        for i, it in enumerate(items):
            it["uid"] = i
        return items

    @classmethod
    def restore_selected(cls, selected):
        """只恢复用户在界面勾选的组（每组应用基线一条，然后清空该组）。"""
        selected_uids = {s.get("uid") for s in (selected or [])}
        if not selected_uids:
            return []

        groups = list(cls._groups().items())
        results = []
        changed = []
        backup = copy.deepcopy(cls._stacks)
        for uid, (key, entries) in enumerate(groups):
            if uid not in selected_uids:
                continue
            cls._apply_baseline(key, entries, results, changed)
        cls._finish_restore(results, backup, bool(changed))
        return results

    @classmethod
    def pending_summary(cls):
        lines = []
        for kind, stack in cls._stacks.items():
            for e in stack:
                lines.append(
                    f"· {KIND_NAMES.get(kind, kind)}（{e.get('name', '')}）"
                )
        return "\n".join(lines) if lines else ""

    @classmethod
    def drop_kind(cls, kind):
        """整类快照一次性丢弃，返回丢弃条数。

        用于历史数据迁移：旧版把「手动切换电源计划」误记成待恢复项，
        这些条目留着只会让启动恢复弹窗反复出现，并在用户点恢复时
        把他刚选的电源计划退回去。
        """
        stack = cls._stacks.pop(kind, None)
        if not stack:
            return 0
        cls._persist()
        return len(stack)

    @classmethod
    def clear(cls):
        cls._stacks = {}
        cls._persist()
