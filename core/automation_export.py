"""
自动化配置的导出 / 导入（纯逻辑，无 GUI）

设计要点：
- **格式带版本号**：`format_version` 决定能不能读；比当前版本新的文件一律拒绝，
  不做「猜着读」——猜错的代价是用户配置被改坏。
- **白名单式归一化**：只接受已知字段、已知动作类型；未知字段丢弃并给出提示，
  绝不把文件里的任意字符串当成代码或命令执行（导入永远不会触发执行）。
- **导入前备份 + 事务式保存**：先把新配置整体算好，再一次写入；
  中途出错就回滚内存状态，磁盘上不会出现「写了一半」的配置。
- **重名不静默覆盖**：由调用方明确选择 skip / rename / overwrite。

本模块不依赖 PySide6，也不直接读写 Config 单例（由调用方注入），便于测试。
"""

import copy
import json
import os
from datetime import datetime

EXPORT_KIND = "dongyu.automation"
EXPORT_VERSION = 1
SUPPORTED_VERSIONS = (1,)

GENERATOR = "DongyuTool"

# 允许出现在规则里的字段（白名单）
RULE_FIELDS = (
    "id", "name", "launcher_process", "game_process", "extra_processes",
    "launcher_path", "game_path", "trigger_mode", "actions", "exit_actions",
    "exit_after_complete", "auto_restore",
)

TRIGGER_MODES = ("start", "close", "manual")

# 允许的动作类型（与 core/profile.py 的 ACTION_TYPES 保持一致）
ALLOWED_ACTION_TYPES = (
    "resolution", "monitor", "icc", "cleanmem",
    "run", "openurl", "kill", "sleep", "exit",
)

# 绝不导出的字段名片段（密码 / 令牌 / 密钥一类）
SENSITIVE_MARKERS = (
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "access_key", "private_key", "credential", "cookie", "session_id",
    "auth", "bearer",
)

MAX_NAME_LEN = 80
MAX_PARAM_LEN = 2048
MAX_PATH_LEN = 1024
MAX_ACTIONS = 50

# 导入重名策略
POLICY_SKIP = "skip"
POLICY_RENAME = "rename"
POLICY_OVERWRITE = "overwrite"
POLICIES = (POLICY_SKIP, POLICY_RENAME, POLICY_OVERWRITE)


# ══════════════════════ 导出 ══════════════════════
def is_sensitive_key(key) -> bool:
    k = str(key).lower()
    return any(marker in k for marker in SENSITIVE_MARKERS)


def sanitize(value, removals=None):
    """递归剔除敏感字段。removals 收集被剔除的字段路径（便于提示用户）。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if is_sensitive_key(k):
                if removals is not None:
                    removals.append(str(k))
                continue
            out[k] = sanitize(v, removals)
        return out
    if isinstance(value, list):
        return [sanitize(v, removals) for v in value]
    return value


def normalize_rule(raw):
    """把任意来源的规则收敛成已知字段（白名单拷贝）"""
    rule = {}
    for key in RULE_FIELDS:
        if key in raw:
            rule[key] = copy.deepcopy(raw[key])
    return rule


def _profile_to_rule(profile):
    data = profile.to_dict() if hasattr(profile, "to_dict") else dict(profile)
    rule = normalize_rule(data)
    rule["name"] = str(rule.get("name", "") or "未命名规则")
    rule["trigger_mode"] = rule.get("trigger_mode", "start")
    rule["actions"] = list(rule.get("actions") or [])
    rule["exit_actions"] = list(rule.get("exit_actions") or [])
    return rule


def build_export(profiles, selected_ids=None, now=None, app_config_version=1,
                 app_version=""):
    """构造导出内容。

    profiles: Profile 对象或 dict 列表
    selected_ids: None=导出全部；否则只导出这些 id
    返回 dict（可直接 json.dump）
    """
    all_rules = [_profile_to_rule(p) for p in profiles]

    if selected_ids is None:
        scope = "all"
        rules = all_rules
    else:
        wanted = list(selected_ids)
        scope = "selected"
        rules = [r for r in all_rules if r.get("id") in wanted]

    removals = []
    rules = sanitize(rules, removals)

    external = []
    for rule in rules:
        for action in rule.get("actions", []) + rule.get("exit_actions", []):
            if isinstance(action, dict) and action.get("type") == "run":
                path = str(action.get("param", ""))
                external.append({
                    "rule": rule.get("name", ""),
                    "field": "action.run",
                    "path": path,
                    "exists": bool(path) and os.path.exists(path),
                })
        for field in ("launcher_path", "game_path"):
            path = str(rule.get(field, "") or "")
            if path:
                external.append({
                    "rule": rule.get("name", ""),
                    "field": field,
                    "path": path,
                    "exists": os.path.exists(path),
                })

    stamp = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")

    payload = {
        "kind": EXPORT_KIND,
        "format_version": EXPORT_VERSION,
        "generator": {
            "app": GENERATOR,
            "app_version": app_version,
            "config_version": app_config_version,
        },
        "exported_at": stamp,
        "scope": scope,
        "rule_count": len(rules),
        "rules": rules,
        # 说明性信息：导出文件里**不含**任何密码/令牌（已按 key 剔除）
        "external_refs": external,
        "stripped_fields": sorted(set(removals)),
        "notes": [
            "本文件只包含自动化规则，不含账号、密钥等敏感信息。",
            "其中引用的程序路径是本机路径；在别的电脑上导入后需要重新选择。",
        ],
    }
    return payload


def to_json_text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def default_export_name(now=None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    return f"dongyu-automation-{stamp}.json"


# ══════════════════════ 导入：解析与校验 ══════════════════════
def validate_action(action, where):
    """校验单个动作；返回 (normalized_or_None, errors)"""
    errors = []
    if not isinstance(action, dict):
        return None, [f"{where} 不是有效的动作（应为对象）"]

    action_type = action.get("type", "")
    if not isinstance(action_type, str) or action_type not in ALLOWED_ACTION_TYPES:
        errors.append(f"{where} 的动作类型不受支持：{action_type!r}")
    param = action.get("param", "")
    if not isinstance(param, str):
        errors.append(f"{where} 的参数必须是文本")
    elif len(param) > MAX_PARAM_LEN:
        errors.append(f"{where} 的参数过长（超过 {MAX_PARAM_LEN} 字符）")

    if errors:
        return None, errors
    return {"type": action_type, "param": param}, []


def validate_rule(raw, index):
    """校验并归一化单条规则；返回 (rule_or_None, errors, warnings)"""
    errors = []
    warnings = []
    where = f"第 {index + 1} 条规则"

    if not isinstance(raw, dict):
        return None, [f"{where} 不是有效对象"], []

    unknown = [k for k in raw.keys() if k not in RULE_FIELDS]
    if unknown:
        warnings.append(f"{where} 忽略了不认识的字段：{'、'.join(unknown[:5])}")

    rule = normalize_rule(raw)
    name = rule.get("name", "")
    if not isinstance(name, str) or not name.strip():
        errors.append(f"{where} 缺少名称")
        name = ""
    else:
        name = name.strip()
        if len(name) > MAX_NAME_LEN:
            errors.append(f"{where} 的名称过长（最多 {MAX_NAME_LEN} 字）")
    rule["name"] = name

    mode = rule.get("trigger_mode", "start")
    if mode not in TRIGGER_MODES:
        errors.append(f"{where} 的触发时机不合法：{mode!r}")
    rule["trigger_mode"] = mode if mode in TRIGGER_MODES else "start"

    for field in ("launcher_process", "game_process", "extra_processes",
                  "launcher_path", "game_path"):
        value = rule.get(field, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            errors.append(f"{where} 的 {field} 必须是文本")
            value = ""
        if len(value) > MAX_PATH_LEN:
            errors.append(f"{where} 的 {field} 过长")
            value = value[:MAX_PATH_LEN]
        rule[field] = value

    for flag in ("exit_after_complete", "auto_restore"):
        value = rule.get(flag, flag == "auto_restore")
        if not isinstance(value, bool):
            errors.append(f"{where} 的 {flag} 必须是 true/false")
            value = bool(value)
        rule[flag] = value

    for list_name in ("actions", "exit_actions"):
        actions = rule.get(list_name, [])
        if actions is None:
            actions = []
        if not isinstance(actions, list):
            errors.append(f"{where} 的 {list_name} 必须是列表")
            actions = []
        if len(actions) > MAX_ACTIONS:
            errors.append(f"{where} 的 {list_name} 超过 {MAX_ACTIONS} 个动作")
            actions = actions[:MAX_ACTIONS]
        cleaned = []
        for i, action in enumerate(actions):
            norm, errs = validate_action(action, f"{where} 的 {list_name} 第 {i + 1} 项")
            errors.extend(errs)
            if norm is not None:
                cleaned.append(norm)
        rule[list_name] = cleaned

    # 检测目标为空 → 规则导入后无法触发，提示但允许导入（用户可能随后补）
    procs = [rule.get("launcher_process", ""), rule.get("game_process", "")]
    procs += [p.strip() for p in rule.get("extra_processes", "").split(";")]
    if not any(p.strip() for p in procs):
        warnings.append(f"{where}「{name}」没有配置监控目标，导入后需要先补上")

    if errors:
        return None, errors, warnings
    return rule, [], warnings


def parse_payload(text=None, payload=None):
    """解析导出文件内容。

    返回 {"ok":bool, "errors":[...], "warnings":[...], "rules":[...], "meta":{...}}
    """
    errors = []
    warnings = []

    if payload is None:
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        if not isinstance(text, str):
            return {"ok": False, "errors": ["无法读取文件内容"],
                    "warnings": [], "rules": [], "meta": {}}
        if len(text) > 8 * 1024 * 1024:
            return {"ok": False, "errors": ["文件过大，不是有效的配置文件"],
                    "warnings": [], "rules": [], "meta": {}}
        try:
            payload = json.loads(text)
        except Exception:
            return {"ok": False, "errors": ["文件不是合法的 JSON，无法导入"],
                    "warnings": [], "rules": [], "meta": {}}

    if not isinstance(payload, dict):
        return {"ok": False, "errors": ["配置文件根节点必须是对象"],
                "warnings": [], "rules": [], "meta": {}}

    if payload.get("kind") != EXPORT_KIND:
        errors.append("这不是 DongyuTool 导出的自动化配置文件")
        return {"ok": False, "errors": errors, "warnings": [], "rules": [],
                "meta": {}}

    version = payload.get("format_version")
    if not isinstance(version, int):
        errors.append("缺少配置格式版本号（format_version）")
        return {"ok": False, "errors": errors, "warnings": [], "rules": [],
                "meta": {}}
    if version not in SUPPORTED_VERSIONS:
        if version > EXPORT_VERSION:
            errors.append(
                f"该文件由更新版本的 DongyuTool 导出（格式版本 {version}），"
                "当前版本无法导入，请先升级本软件"
            )
        else:
            errors.append(f"不支持的配置格式版本：{version}")
        return {"ok": False, "errors": errors, "warnings": [], "rules": [],
                "meta": {}}

    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        errors.append("配置缺少规则列表（rules）")
        return {"ok": False, "errors": errors, "warnings": [], "rules": [],
                "meta": {}}
    if not raw_rules:
        errors.append("文件里没有任何规则")
        return {"ok": False, "errors": errors, "warnings": [], "rules": [],
                "meta": {}}

    rules = []
    for i, raw in enumerate(raw_rules):
        rule, errs, warns = validate_rule(raw, i)
        errors.extend(errs)
        warnings.extend(warns)
        if rule is not None:
            rule["_source_id"] = str(raw.get("id", "")) if isinstance(raw, dict) else ""
            rules.append(rule)

    generator = payload.get("generator") or {}
    meta = {
        "format_version": version,
        "exported_at": payload.get("exported_at", ""),
        "scope": payload.get("scope", ""),
        "generator": generator,
        "rule_count": len(raw_rules),
    }

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "rules": rules if not errors else [],
        "meta": meta,
    }


def load_file(path):
    """读取并校验导出文件（只读，不执行任何内容）"""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        return {"ok": False, "errors": ["找不到这个文件"], "warnings": [],
                "rules": [], "meta": {}}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errors": [f"无法读取文件：{e}"], "warnings": [],
                "rules": [], "meta": {}}
    return parse_payload(text=text)


# ══════════════════════ 导入：冲突计划与落地 ══════════════════════
def _existing_names(profiles):
    return {str(p.get("name", "")).strip().lower() for p in profiles}


def unique_name(base, taken):
    """在 taken 里找一个不冲突的名字：name (导入)、name (导入 2)…"""
    candidate = f"{base} (导入)"
    n = 2
    while candidate.strip().lower() in taken:
        candidate = f"{base} (导入 {n})"
        n += 1
    return candidate


def plan_import(rules, existing_profiles, policy=POLICY_RENAME, next_profile_id=1):
    """生成导入计划（纯计算，不落盘）。

    返回 {"items":[{rule,status,name,target_id,problems}], "policy", counts}
    status: new / rename / overwrite / skip / invalid
    """
    if policy not in POLICIES:
        policy = POLICY_RENAME

    profiles = [dict(p) for p in existing_profiles or []]
    taken = _existing_names(profiles)
    by_name = {str(p.get("name", "")).strip().lower(): p for p in profiles}
    next_id = int(next_profile_id or 1)
    items = []
    counts = {"new": 0, "rename": 0, "overwrite": 0, "skip": 0, "invalid": 0}

    for rule in rules:
        name = str(rule.get("name", "")).strip()
        key = name.lower()
        item = {
            "rule": rule,
            "name": name,
            "status": "new",
            "target_id": "",
            "problems": [],
        }

        if key in by_name:
            if policy == POLICY_SKIP:
                item["status"] = "skip"
            elif policy == POLICY_OVERWRITE:
                item["status"] = "overwrite"
                item["target_id"] = str(by_name[key].get("id", ""))
                item["name"] = by_name[key].get("name", name)
            else:
                item["status"] = "rename"
                item["name"] = unique_name(name, taken)
                taken.add(item["name"].strip().lower())
        else:
            item["status"] = "new"
            taken.add(key)

        if item["status"] in ("new", "rename"):
            item["target_id"] = f"P{next_id}"
            next_id += 1

        counts[item["status"]] += 1
        items.append(item)

    return {"items": items, "policy": policy, "counts": counts,
            "next_profile_id": next_id}


def apply_plan(existing_profiles, plan, next_profile_id=None):
    """按计划生成新的配置列表（纯计算）。

    返回 (new_profiles, new_next_id, applied_counts)
    """
    profiles = [copy.deepcopy(dict(p)) for p in existing_profiles or []]
    index = {str(p.get("id", "")): i for i, p in enumerate(profiles)}
    applied = {"added": 0, "replaced": 0, "skipped": 0}

    # 计划里已经分配过 id；调用方可能再指定一次 next_profile_id
    next_id = int(plan.get("next_profile_id") or next_profile_id or 1)

    for item in plan.get("items", []):
        status = item["status"]
        if status in ("skip", "invalid"):
            applied["skipped"] += 1
            continue

        rule = normalize_rule(item["rule"])
        rule.pop("_source_id", None)
        rule["name"] = item["name"]

        if status == "overwrite":
            target = item["target_id"]
            if target in index:
                rule["id"] = target
                profiles[index[target]] = rule
                applied["replaced"] += 1
                continue
            # 目标已消失（例如用户在此期间删了它）→ 退化成新增
            rule["id"] = f"P{next_id}"
            next_id += 1
            profiles.append(rule)
            applied["added"] += 1
            continue

        rule["id"] = item["target_id"] or f"P{next_id}"
        if not item["target_id"]:
            next_id += 1
        profiles.append(rule)
        applied["added"] += 1

    return profiles, next_id, applied


def backup_config_file(config_path, now=None):
    """导入前备份现有配置；返回备份路径（失败返回 None）"""
    if not config_path or not os.path.exists(config_path):
        return None
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = str(config_path)
    backup = f"{base}.bak-{stamp}"
    try:
        with open(base, "rb") as src, open(backup, "wb") as dst:
            dst.write(src.read())
        return backup
    except Exception:  # noqa: BLE001
        return None


def import_into_config(config, plan, current_profile_id=None):
    """把计划落进 Config（事务式：先算完再写，失败回滚内存状态）。

    config 需要提供 get / set / save / _data / config_path()。
    返回 {"ok":bool,"message":str,"backup":path,"applied":{...}}
    """
    original = copy.deepcopy(getattr(config, "_data", {}))
    backup = None
    try:
        path = getattr(config, "config_path", None)
        if callable(path):
            path = path()
        backup = backup_config_file(path)

        profiles = original.get("profiles", [])
        new_profiles, new_next, applied = apply_plan(
            profiles, plan, original.get("next_profile_id", 1)
        )
        config.set("profiles", new_profiles)
        config.set("next_profile_id", new_next)
        if current_profile_id:
            config.set("current_profile_id", current_profile_id)
        elif not original.get("current_profile_id") and new_profiles:
            config.set("current_profile_id", new_profiles[0].get("id"))

        config.save()

        # 保存后自检：落盘内容必须能被重新读出来
        saved = config.get("profiles", [])
        if len(saved) != len(new_profiles):
            raise RuntimeError("保存后的规则数量与预期不一致")
        return {
            "ok": True,
            "message": _applied_message(applied),
            "backup": backup,
            "applied": applied,
        }
    except Exception as e:  # noqa: BLE001
        try:
            config._data = original
        except Exception:
            pass
        return {
            "ok": False,
            "message": f"导入失败，配置未改动：{e}",
            "backup": backup,
            "applied": {"added": 0, "replaced": 0, "skipped": 0},
        }


def _applied_message(applied):
    parts = []
    if applied.get("added"):
        parts.append(f"新增 {applied['added']} 个")
    if applied.get("replaced"):
        parts.append(f"覆盖 {applied['replaced']} 个")
    if applied.get("skipped"):
        parts.append(f"跳过 {applied['skipped']} 个")
    return "、".join(parts) if parts else "没有需要导入的规则"
