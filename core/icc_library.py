"""
ICC 文件库服务层

- 管理一个可持久化的 ICC / ICM 文件清单（用户「按钮添加」「拖拽添加」）
- 应用 / 取消 / 删除 / 打开目录，底层色彩应用委托 core.sys_settings
- 文件库清单持久化到应用私有目录 JSON（Config.config_dir / icc_library.json），绝不写 HKLM
- 全程 mock 可测：测试不接触真实显示器 / 注册表 / 色彩管理

设计约定（与本项目一致）：做不到就如实返回 (ok, msg)，绝不留「暂不支持」死胡同，
也绝不静默成功。无权限 / 文件不存在 / 格式不支持都返回 (False, 原因)。
"""

import json
import os
import subprocess

from core.config import Config
from core import sys_settings
from core.logger import Logger

VALID_EXTS = (".icc", ".icm")
LIBRARY_FILENAME = "icc_library.json"


def _library_path():
    d = Config.config_dir()
    if not d:
        return None
    return os.path.join(d, LIBRARY_FILENAME)


def _load():
    """读取文件库 JSON；损坏或缺失都安全回退到空库。

    返回结构：{"files": [绝对路径...], "last_applied": str|None,
    "previous_icc": str|None}。读取时自动剔除已不存在的文件（不落盘，避免读时副作用）。
    """
    p = _library_path()
    if p is None or not os.path.exists(p):
        return {"files": [], "last_applied": None, "previous_icc": None}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        Logger.error(f"ICC 文件库读取失败：{e}")
        return {"files": [], "last_applied": None, "previous_icc": None}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("files", [])
    data.setdefault("last_applied", None)
    data.setdefault("previous_icc", None)
    # ★ 文件被移走/删除时，退回系统色彩目录里的同名副本（应用时装进去的那份）。
    #   老实现直接把条目丢掉，用户看到的是「文件凭空消失，用着用着不能用了」。
    try:
        from core import icc_apply
        resolve = icc_apply.resolve_installed
    except Exception:                              # noqa: BLE001
        resolve = lambda x: x if os.path.exists(x) else ""   # noqa: E731
    files = []
    seen = set()
    for x in data["files"]:
        if not isinstance(x, str):
            continue
        real = resolve(x)
        if real and real not in seen:
            seen.add(real)
            files.append(real)
    data["files"] = files
    return data


def _save(data):
    p = _library_path()
    if p is None:
        return False, "配置目录未初始化，无法保存 ICC 文件库"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True, "已保存"
    except Exception as e:
        Logger.error(f"ICC 文件库保存失败：{e}")
        return False, f"ICC 文件库保存失败：{e}"


def list_icc():
    """返回文件库清单（绝对路径字符串列表），自动剔除不存在的文件。"""
    return list(_load()["files"])


def add_icc(path):
    """按钮 / 拖拽添加：校验存在 + 扩展名，去重后写入。

    返回 (ok, msg, files)。不触碰系统色彩管理。
    """
    if not path:
        return False, "未提供 ICC 文件路径", list_icc()
    if not os.path.exists(path):
        return False, f"文件不存在：{path}", list_icc()
    ext = os.path.splitext(path)[1].lower()
    if ext not in VALID_EXTS:
        return False, (
            f"不支持的配置文件格式：{ext or '（无扩展名）'}，"
            f"仅支持 {', '.join(VALID_EXTS)}"
        ), list_icc()
    data = _load()
    norm = os.path.abspath(path)
    if norm in {os.path.abspath(x) for x in data["files"]}:
        return True, f"已在文件库中：{os.path.basename(norm)}", list_icc()
    data["files"].append(norm)
    ok, msg = _save(data)
    if not ok:
        return False, msg, list_icc()
    return True, f"已添加：{os.path.basename(norm)}", list_icc()


def remove_icc(path):
    """从文件库删除（不触碰系统设置）。返回 (ok, msg, files)。"""
    data = _load()
    norm = os.path.abspath(path)
    before = len(data["files"])
    data["files"] = [x for x in data["files"] if os.path.abspath(x) != norm]
    if len(data["files"]) == before:
        return False, f"文件库中未找到：{os.path.basename(norm)}", list_icc()
    _save(data)
    return True, f"已删除：{os.path.basename(norm)}", list_icc()


def get_active_icc():
    """当前系统应用的 ICC 路径（委托 sys_settings）。

    sys_settings.get_current_icc 内部已经优先读显示器关联表，
    所以这里保持单一入口，不要在两层各读一遍。
    """
    cur = sys_settings.get_current_icc()
    return cur if isinstance(cur, str) else ""


def curve_quality(path):
    """这个 ICC 的曲线会不会让画面出现色带/暗部死黑；返回 dict（见 icc_apply）。"""
    try:
        from core import icc_apply
        real = icc_apply.resolve_installed(path) or path
        return icc_apply.curve_quality(icc_apply.read_vcgt(real))
    except Exception:  # noqa: BLE001
        return {"ok": False, "severity": "ok", "reasons": []}


def apply_icc(path):
    """应用指定 ICC 文件。

    先记录当前活动 ICC（供取消恢复），再调用系统接口。失败如实返回 (False, msg)。
    原文件被移走的，自动改用系统色彩目录里的同名副本，并把库里的路径改过来
    （否则用户每次点应用都要再失败一次）。
    """
    if not path:
        return False, "未指定要应用的 ICC 文件"
    try:
        from core import icc_apply
        resolved = icc_apply.resolve_installed(path)
    except Exception as e:                         # noqa: BLE001
        return False, f"ICC 关联层不可用：{e}"
    if not resolved:
        return False, (
            f"ICC 文件不存在：{path}（可能被移动或删除了）。"
            "点「添加文件」重新选一次即可。"
        )
    ext = os.path.splitext(resolved)[1].lower()
    if ext not in VALID_EXTS:
        return False, f"不支持的配置文件格式：{ext or '（无扩展名）'}"
    current = get_active_icc()
    ok, msg = sys_settings.set_icc(resolved)
    if not ok:
        return False, msg
    data = _load()
    # 库里的路径自愈：旧路径指向已不存在的文件时改成色彩目录副本
    norm_old = os.path.abspath(path)
    data["files"] = [
        resolved if os.path.abspath(x) == norm_old else x for x in data["files"]
    ]
    if os.path.abspath(resolved) not in {os.path.abspath(x) for x in data["files"]}:
        data["files"].append(resolved)
    data["previous_icc"] = current
    data["last_applied"] = os.path.abspath(resolved)
    _save(data)
    return True, f"已应用：{os.path.basename(resolved)}"


def cancel_icc():
    """取消当前应用：关联表 + 显卡 LUT 一起退回「应用之前」。

    ★ 第 73 轮修的真 bug：老实现是 `set_icc(previous_icc)` —— 把「上一次
    应用的那个文件」再应用一遍。可那个文件往往就是当前正在用的（比如本来
    就挂着 1.icc），于是写进去的曲线一模一样，屏幕毫无变化，用户点了「取消」
    像没反应，只能去点「还原原来的 ICC」。

    取消的语义应该是「回到还没应用这个 ICC 的状态」，所以：
      1. 有「上一次」记录 → undo_last_apply（关联表 + LUT 一起退）；
      2. 没有（程序重启过、或第一次应用前没记录）→ restore_icc 回基线；
      3. 都没有 → 如实说没有可退的状态。
    """
    try:
        from core import icc_apply
    except Exception as e:  # noqa: BLE001
        return False, f"ICC 关联层不可用：{e}"

    ok, msg = icc_apply.undo_last_apply()
    if ok:
        data = _load()
        data["last_applied"] = None
        data["previous_icc"] = None
        _save(data)
        return True, msg

    # 没有「上一次」记录 → 回最初的基线
    ok2, msg2 = icc_apply.restore_icc()
    if ok2:
        data = _load()
        data["last_applied"] = None
        data["previous_icc"] = None
        _save(data)
        return True, msg2

    # 两条路都不通：给一句能懂的话，别把两段技术文本糊在一起
    Logger.warn(f"ICC 取消失败：{msg} / {msg2}")
    return False, (
        "现在没有可退回的状态（程序没在这台机器上应用过 ICC，"
        "或者配置目录里的记录被删了）。可以在系统「颜色管理」里手动切回，"
        "或用「还原原来的 ICC」。"
    )


def ensure_baseline():
    """进 ICC 页时记录「最初的 ICC」，供 restore_original() 还原。"""
    try:
        from core import icc_apply
        return icc_apply.ensure_baseline()
    except Exception as e:  # noqa: BLE001 - 记不了基线不该挡住页面
        Logger.warn(f"ICC 基线记录失败：{e}")
        return False, str(e)


def has_baseline():
    """有没有「原来的 ICC」基线记录。

    ★ 注意与 baseline_names 的区别：基线**存在但为空**是合法的 ——
    说明这台机器原本就没给显示器挂任何 ICC。这种情况应该允许还原成
    「不加载任何 ICC」，而不是报「没有记录」。
    """
    try:
        from core import icc_apply
        return icc_apply.has_baseline()
    except Exception:  # noqa: BLE001
        return False


def baseline_names():
    """基线里记录的 profile 文件名列表（空列表＝没有基线或基线本身为空）。"""
    try:
        from core import icc_apply
        return icc_apply._names_of(icc_apply.load_backup())
    except Exception:  # noqa: BLE001
        return []


def baseline_paths():
    """基线里的 profile 完整路径（按色彩目录拼），供界面回填「当前 ICC 文件」。"""
    try:
        from core import icc_apply
    except Exception:  # noqa: BLE001
        return []
    return [os.path.join(icc_apply.COLOR_DIR, n) for n in baseline_names()]


def curve_info(path):
    """这个 ICC 带不带校准曲线、改动多大。

    ★ 第 72 轮：用户最常问的就是「点了应用怎么没反应」。绝大多数情况是
    文件里根本没有 vcgt（只是一份色彩空间描述），或者曲线改动只有几个百分点
    —— 那是文件本身的性质，跟程序无关。把这条信息摆到列表上，用户一眼就懂。

    返回 (has_curve, deviation_percent)。
    """
    try:
        from core import icc_apply
        real = icc_apply.resolve_installed(path) or path
        ramp = icc_apply.read_vcgt(real)
        if not ramp:
            return False, 0.0
        dev, _per = icc_apply.lut_deviation(ramp)
        return True, dev
    except Exception:  # noqa: BLE001
        return False, 0.0


def restore_original():
    """把显示器 ICC 还原成用户自己原来的配置（程序首次改动机器之前的基线）。

    与 cancel_icc 的区别：cancel 只退回「上一次应用的那个文件」，
    restore_original 退回「这台机器最早的样子」，连用户原本有多份 profile
    （标准 + ACM 两份列表）都一起还原。
    """
    try:
        from core import icc_apply
    except Exception as e:  # noqa: BLE001
        return False, f"ICC 关联层不可用：{e}"
    ok, msg = icc_apply.restore_icc()
    if ok:
        data = _load()
        data["last_applied"] = None
        data["previous_icc"] = None
        _save(data)
    return ok, msg


def undo_last_apply():
    """撤销上一次应用，退回应用之前的状态（画面不对时一步回滚）。"""
    try:
        from core import icc_apply
    except Exception as e:  # noqa: BLE001
        return False, f"ICC 关联层不可用：{e}"
    ok, msg = icc_apply.undo_last_apply()
    if ok:
        data = _load()
        data["last_applied"] = None
        _save(data)
    return ok, msg


def open_icc_dir(path=None):
    """打开文件所在目录（mock 即可；真实环境用系统文件管理器打开）。

    不传 path 时尝试用当前已应用的 ICC 文件所在目录。
    返回 (ok, msg)：msg 在成功时为目录路径，失败时为原因。
    """
    target = None
    if path and os.path.exists(path):
        target = os.path.dirname(os.path.abspath(path))
    else:
        active = get_active_icc()
        if active and os.path.exists(active):
            target = os.path.dirname(os.path.abspath(active))
    if not target or not os.path.isdir(target):
        return False, "没有可打开的目录"
    try:
        _reveal_in_explorer(target)
        return True, target
    except Exception as e:
        return False, f"打开目录失败：{e}"


def _reveal_in_explorer(directory):
    """跨平台打开目录（真实环境由 UI 触发，测试整体 mock 此函数）。"""
    if os.name == "nt":
        os.startfile(directory)
    elif os.name == "posix":
        subprocess.Popen(["xdg-open", directory])
    else:
        subprocess.Popen(["open", directory])
