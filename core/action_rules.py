"""动作规则：校验 + 表单 schema（纯 Python，无 Qt）。

为什么单独一个文件
------------------
lite 的校验原本写在 `ui/dialogs/action_dialog.py` 里（Qt 模块），plus 不能 import ui。
把规则下沉到 core 后，两边调同一个函数，前端也不再各自写一套参数表。

`ui/dialogs/action_dialog.py::validate_action` 现在是这里的薄壳，行为不变。
"""

import os

from core import sys_settings
from core.i18n import text as _text

#: 下拉型动作的取值（保留中文 label 作为兜底，显示走 i18n）
DROPDOWN_OPTIONS = {
    "monitor": [("启用", "enable"), ("禁用", "disable")],
}

#: 不需要填参数的类型
NO_PARAM_TYPES = ("cleanmem", "exit")


def _msg(key, lang=None, **kwargs):
    s = _text(key, lang)
    if kwargs:
        try:
            return s.format(**kwargs)
        except Exception:                      # noqa: BLE001
            return s
    return s


def validate_action(action_type, param, lang=None):
    """单动作校验，返回 (ok, message)。message 随 lang 变化。"""
    param = (param or "").strip()

    if action_type == "resolution":
        if not param:
            return False, _msg("act.v.res_required", lang)
        parsed = sys_settings.parse_resolution_full(param)
        if parsed is None:
            norm = param.lower().replace("×", "x").replace("＊", "x")
            parts = [p.strip() for p in norm.split("x")]
            if len(parts) == 2 and all(parts):
                try:
                    int(parts[0])
                    int(parts[1])
                except ValueError:
                    return False, _msg("act.v.res_nan", lang)
            return False, _msg("act.v.res_format", lang, value=param)
        w, h, hz = parsed
        if w <= 0 or h <= 0 or w > 32767 or h > 32767:
            return False, _msg("act.v.res_range", lang)
        if hz is not None and (hz <= 0 or hz > 1000):
            return False, _msg("act.v.hz_range", lang, value=hz)
        return True, ""

    if action_type in DROPDOWN_OPTIONS:
        valid = {value for _label, value in DROPDOWN_OPTIONS[action_type]}
        if param not in valid:
            return False, _msg("act.v.dropdown", lang)
        return True, ""

    if action_type == "run":
        if not param:
            return False, _msg("act.v.run_required", lang)
        return True, ""

    if action_type == "clipboard":
        if not param:
            return False, _msg("clip.act_required", lang)
        return True, ""

    if action_type == "vibrance":
        # 第 204 轮：数字振动参数是 0~100 的整数串（滑块采集 str(int)）。
        try:
            lvl = int(param)
        except ValueError:
            return False, _msg("act.v.vibrance_nan", lang)
        if lvl < 0 or lvl > 100:
            return False, _msg("act.v.vibrance_range", lang)
        return True, ""

    if action_type == "sleep":
        if not param:
            return False, _msg("act.v.sleep_required", lang)
        try:
            sec = float(param)
        except ValueError:
            return False, _msg("act.v.sleep_nan", lang)
        if sec < 0:
            return False, _msg("act.v.sleep_negative", lang)
        if sec > 3600:
            return False, _msg("act.v.sleep_too_long", lang)
        return True, ""

    if action_type == "openurl":
        if not param:
            return False, _msg("act.v.url_required", lang)
        low = param.lower()
        if not (low.startswith("http://") or low.startswith("https://") or "://" in low):
            return False, _msg("act.v.url_format", lang)
        return True, ""

    if action_type == "kill":
        if not param:
            return False, _msg("act.v.kill_required", lang)
        return True, ""

    if action_type == "icc":
        if param == "restore":
            return True, ""
        if not param:
            return False, _msg("act.v.icc_required", lang)
        ext = os.path.splitext(param)[1].lower()
        if ext not in (".icc", ".icm"):
            return False, _msg("act.v.icc_ext", lang,
                               ext=ext or _msg("act.v.no_ext", lang))
        if not os.path.exists(param):
            return False, _msg("act.v.icc_missing", lang, path=param)
        return True, ""

    if action_type in NO_PARAM_TYPES:
        return True, ""

    if not param:
        return False, _msg("act.v.generic", lang)
    return True, ""


def validate_action_list(actions, lang=None):
    """列表级提示（非阻塞）：exit 不在最后时给出警告。"""
    warnings = []
    for i, a in enumerate(actions or []):
        if a.get("type", "") != "exit":
            continue
        remaining = len(actions) - 1 - i
        if remaining > 0:
            warnings.append(
                _msg("act.warn_exit_extra", lang, index=i + 1, remaining=remaining))
    return warnings


# ───────────────────────────── 表单 schema ─────────────────────────────
# kind:
#   none     无参数
#   text     单行文本
#   number   数字（带单位提示）
#   select   固定选项（options）
#   mode     分辨率（options 由桥接的 list_modes 动态给，也可手填）
#   file     选文件（filters）
#   proc     进程名（options 由桥接的 windowed_processes 给，也可手填）
_SCHEMA = {
    "resolution": {"kind": "mode", "label_key": "act.field.resolution",
                   "hint_key": "act.type.resolution.hint", "default": ""},
    "monitor": {"kind": "select", "label_key": "act.field.monitor",
                "hint_key": "act.type.monitor.hint", "default": "enable"},
    "icc": {"kind": "file", "label_key": "act.field.icc",
            "hint_key": "act.type.icc.hint", "default": "",
            "filters": "ICC 配置文件 (*.icc;*.icm)", "allow_restore": True},
    "run": {"kind": "file", "label_key": "act.field.run",
            "hint_key": "act.type.run.hint", "default": "",
            "filters": "程序 (*.exe)", "allow_restore": False},
    "kill": {"kind": "proc", "label_key": "act.field.kill",
             "hint_key": "act.type.kill.hint", "default": ""},
    "clipboard": {"kind": "text", "label_key": "act.field.clipboard",
                  "hint_key": "act.type.clipboard.hint", "default": ""},
    "sleep": {"kind": "number", "label_key": "act.field.sleep",
              "hint_key": "act.type.sleep.hint", "default": "5"},
    "openurl": {"kind": "text", "label_key": "act.field.openurl",
                "hint_key": "act.type.openurl.hint", "default": "https://"},
    "cleanmem": {"kind": "none", "label_key": "act.field.cleanmem",
                 "hint_key": "act.type.cleanmem.hint", "default": ""},
    "exit": {"kind": "none", "label_key": "act.field.exit",
             "hint_key": "act.type.exit.hint", "default": ""},
}


def get_action_schema(action_type, lang=None):
    """给前端渲染表单用：字段定义 + 默认值 + 本地化文案。

    返回 None 表示未知类型（调用方应当报错，而不是猜）。
    """
    spec = _SCHEMA.get(action_type)
    if spec is None:
        return None

    label = _text(spec["label_key"], lang)
    if label == spec["label_key"]:
        label = action_type
    hint = _text(spec["hint_key"], lang)
    if hint == spec["hint_key"]:
        hint = ""

    field = {
        "key": "param",
        "label": label,
        "hint": hint,
        "kind": spec["kind"],
        "required": spec["kind"] != "none",
        "default": spec.get("default", ""),
    }
    if spec["kind"] == "select":
        field["options"] = [{"value": v, "label": _text(f"act.monitor_{v}", lang)}
                            for _lb, v in DROPDOWN_OPTIONS.get(action_type, [])]
    if spec.get("filters"):
        field["filters"] = spec["filters"]
    if spec.get("allow_restore"):
        field["allow_restore"] = True

    return {"type": action_type, "fields": [field],
            "no_param": spec["kind"] == "none"}
