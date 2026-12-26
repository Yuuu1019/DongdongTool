"""诊断包导出。

用户说「屏幕有噪点」这类主观描述，靠文字没法定位。这个模块把定位需要的
全部原始数据打成一个 zip：

    环境.txt            系统版本 / 显示器 / 是否 ACM / 是否管理员 / DPI
    icc_state.json      当前关联表、基线、上一次快照、ACM 状态
    current_lut.json    当前显卡 LUT 768 个值 + 曲线分析（台阶 / 回绕 / 抖动）
    profiles\\           关联表引用的 ICC 原文件（含 vcgt 曲线原始字节）
    logs\\               最近几天的日志
    screenshot.png      当前屏幕截图（有没有噪点，一眼能看出来）
    gray_test.png       纯灰阶测试图（手机拍屏对比用）

设计原则：只读，不改任何系统状态；全部用标准库 + ctypes，截图由调用方传入。
"""

import ctypes
import json
import os
import platform
import shutil
import struct
import sys
import zipfile
from datetime import datetime

from core.config import Config
from core.logger import Logger

SCREENSHOT_NAME = "screenshot.png"
GRAY_TEST_NAME = "gray_test.png"


# ══════════════════════ 环境 ══════════════════════

def _display_count():
    try:
        user32 = ctypes.windll.user32
        return max(1, int(user32.GetSystemMetrics(80)))   # SM_CMONITORS
    except Exception:                                     # noqa: BLE001
        return 0


def _dpi_info():
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        return int(user32.GetDpiForSystem()) if hasattr(user32, "GetDpiForSystem") else 96
    except Exception:                                     # noqa: BLE001
        return 96


def environment_text():
    """一段人能读的环境快照。"""
    lines = []
    lines.append(f"时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
    lines.append(f"程序：咚咚游戏助手")
    lines.append(f"系统：{platform.platform()}  ({platform.version()})")
    lines.append(f"架构：{platform.machine()}  Python {platform.python_version()}"
                 f"  打包={getattr(sys, 'frozen', False)}")
    try:
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                     # noqa: BLE001
        admin = False
    lines.append(f"管理员：{'是' if admin else '否'}")
    lines.append(f"显示器台数：{_display_count()}")
    lines.append(f"系统 DPI：{_dpi_info()}")
    lines.append(f"数据目录：{Config.config_dir()}")
    try:
        from core import icc_apply
        ac = icc_apply.advanced_color_enabled()
        lines.append(f"自动管理颜色(ACM)：{'开启' if ac else '关闭'}")
        lines.append(f"显示器实例键：{icc_apply.display_instance_key() or '（取不到）'}")
        lines.append(f"色彩目录：{icc_apply.COLOR_DIR}")
    except Exception as e:                                # noqa: BLE001
        lines.append(f"ICC 层不可用：{e}")
    return "\n".join(lines) + "\n"


# ══════════════════════ LUT 分析 ══════════════════════

def lut_report(values):
    """分析一条 768 值曲线，输出定位噪点需要的硬指标。

    噪点 / 色带的典型数据特征：
      * min_step == 0   → 曲线有平台，相邻灰阶挤在同一个输出值上；
      * min_step < 0    → 曲线回绕（错位数据的铁证）；
      * max_step 过大   → 有跳变（量化台阶，表现为色带或颗粒）；
      * 低灰阶抖动      → 0~16 之间来回跳，暗部会出现噪点感。
    """
    if not values or len(values) != 768:
        return {"ok": False, "reason": "曲线长度不是 768"}

    out = {"ok": True, "channels": {}}
    for ch, name in enumerate(("R", "G", "B")):
        c = list(values[ch * 256:(ch + 1) * 256])
        steps = [c[i + 1] - c[i] for i in range(255)]
        head = c[:17]
        out["channels"][name] = {
            "start": c[0],
            "mid": c[128],
            "end": c[255],
            "min_step": min(steps),
            "max_step": max(steps),
            "zero_steps": sum(1 for s in steps if s == 0),
            "negative_steps": sum(1 for s in steps if s < 0),
            "head_0_16": head,
            "head_reversals": sum(
                1 for i in range(len(head) - 1)
                if (head[i + 1] - head[i]) < 0
            ),
            "is_linear": all(abs(c[i] - int(i * 65535 / 255)) <= 64
                             for i in range(256)),
        }

    linear = [int(i * 65535 / 255) for i in range(256)] * 3
    out["max_deviation_pct"] = round(
        max(abs(values[i] - linear[i]) for i in range(768)) / 65535 * 100, 2
    )
    return out


# ══════════════════════ 状态快照 ══════════════════════

def icc_state():
    """当前 ICC 相关的全部状态（只读）。"""
    state = {"collected_at": datetime.now().isoformat(timespec="seconds")}
    try:
        from core import icc_apply
    except Exception as e:                                # noqa: BLE001
        state["error"] = f"ICC 层不可用：{e}"
        return state

    try:
        state["advanced_color"] = icc_apply.advanced_color_enabled()
        state["display_key"] = icc_apply.display_instance_key()
        state["assoc_now"] = icc_apply._read_lists()
        state["assoc_baseline"] = icc_apply.load_backup()
        state["assoc_last"] = icc_apply.load_last()
        state["current_names"] = icc_apply.current_profile_names()
        lut = icc_apply.read_lut()
        state["lut_now"] = lut
        state["lut_report"] = lut_report(lut)
        state["lut_baseline"] = icc_apply.load_lut_backup() is not None
        state["lut_last"] = icc_apply.load_lut_last() is not None
    except Exception as e:                                # noqa: BLE001
        state["error"] = f"采集异常：{e}"
    return state


def referenced_profiles(limit=12):
    """关联表里引用、且文件真实存在的 ICC 路径。"""
    paths = []
    try:
        from core import icc_apply
        names = icc_apply.current_profile_names()
        base = icc_apply.load_backup() or {}
        for key in ("ICMProfile", "ICMProfileAC"):
            for item in base.get(key, []) or []:
                n = os.path.basename(str(item))
                if n and n not in names:
                    names.append(n)
        for n in names:
            p = os.path.join(icc_apply.COLOR_DIR, n)
            if os.path.exists(p) and p not in paths:
                paths.append(p)
            if len(paths) >= limit:
                break
    except Exception:                                     # noqa: BLE001
        pass
    return paths


def profile_summary(path):
    """单个 ICC 的关键信息，用来判断它是不是噪点的来源。"""
    info = {"file": os.path.basename(path), "size": 0}
    try:
        info["size"] = os.path.getsize(path)
        from core import icc_apply
        info["version"] = icc_apply.describe_version(path)
        info["device_class"] = icc_apply.read_device_class(path)
        ramp = icc_apply.read_vcgt(path)
        if ramp:
            info["has_vcgt"] = True
            info["curve"] = lut_report(ramp)
        else:
            info["has_vcgt"] = False
        info["tag_signatures"] = _tag_signatures(path)
    except Exception as e:                                # noqa: BLE001
        info["error"] = str(e)
    return info


def _tag_signatures(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        if len(data) < 132:
            return []
        count = struct.unpack(">I", data[128:132])[0]
        out = []
        for i in range(min(count, 64)):
            off = 132 + i * 12
            if off + 4 > len(data):
                break
            sig = data[off:off + 4].decode("latin-1", "replace").strip()
            if sig:
                out.append(sig)
        return out
    except Exception:                                     # noqa: BLE001
        return []


# ══════════════════════ 导出 ══════════════════════

def _recent_logs(limit=3):
    d = Config.config_dir()
    if not d:
        return []
    log_dir = os.path.join(str(d), "logs")
    if not os.path.isdir(log_dir):
        return []
    files = sorted(
        (os.path.join(log_dir, n) for n in os.listdir(log_dir) if n.endswith(".log")),
        key=lambda p: os.path.getmtime(p), reverse=True,
    )
    return files[:limit]


def default_dest():
    """默认放到桌面，取不到就用数据目录。"""
    desk = os.path.join(os.path.expanduser("~"), "Desktop")
    folder = desk if os.path.isdir(desk) else (Config.config_dir() or os.getcwd())
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(folder, f"咚咚诊断_{stamp}.zip")


def export(dest=None, screenshot_png=None, gray_png=None, include_logs=3):
    """生成诊断包。返回 (ok, 路径或原因)。

    screenshot_png / gray_png 是 PNG 字节，由界面层截图后传进来
    （core 不依赖 Qt）。
    """
    dest = dest or default_dest()
    folder = os.path.dirname(dest)
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception as e:                                # noqa: BLE001
        return False, f"无法创建输出目录：{e}"

    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("环境.txt", environment_text())

            state = icc_state()
            z.writestr("icc_state.json",
                       json.dumps(state, ensure_ascii=False, indent=2))

            # 单独的 LUT 文件，方便直接跑分析
            if state.get("lut_now"):
                z.writestr("current_lut.json",
                           json.dumps(state["lut_now"]))

            # 每个 profile 一份摘要 + 原文件
            profiles = referenced_profiles()
            summaries = [profile_summary(p) for p in profiles]
            z.writestr("profiles.json",
                       json.dumps(summaries, ensure_ascii=False, indent=2))
            for p in profiles:
                try:
                    z.write(p, arcname="profiles/" + os.path.basename(p))
                except Exception:                     # noqa: BLE001
                    pass

            for log in _recent_logs(include_logs):
                try:
                    # 只带尾部 200KB：日志可能很大，但定位问题看最新的一段就够
                    size = os.path.getsize(log)
                    with open(log, "rb") as f:
                        if size > 200 * 1024:
                            f.seek(size - 200 * 1024)
                            head = f.read(1)
                            if head != b"\n":
                                f.readline()          # 从完整一行开始，别切成半个字
                        data = f.read()
                    z.writestr("logs/" + os.path.basename(log), data)
                except Exception:                     # noqa: BLE001
                    pass

            if screenshot_png:
                z.writestr(SCREENSHOT_NAME, screenshot_png)
            if gray_png:
                z.writestr(GRAY_TEST_NAME, gray_png)

            z.writestr("README.txt", _readme())
    except Exception as e:                                # noqa: BLE001
        Logger.error(f"诊断包导出失败：{e}")
        return False, f"诊断包导出失败：{e}"

    Logger.info(f"诊断包已导出：{dest}")
    return True, dest


def _readme():
    return (
        "咚咚游戏助手 · 诊断包\n"
        "====================\n\n"
        "把这个 zip 整个发回来即可，里面都是只读快照，不含密码之类的信息。\n\n"
        "环境.txt            系统版本、显示器台数、ACM 开关、DPI、数据目录\n"
        "icc_state.json      当前 ICC 关联表（标准/ACM 两份）、基线、上一次快照、\n"
        "                    以及当前显卡 LUT 的分析结果\n"
        "current_lut.json    当前显卡 LUT 的 768 个原始值\n"
        "profiles.json       每个被引用 ICC 的版本、设备类别、曲线分析、tag 列表\n"
        "profiles\\           对应的 ICC 原文件（可以直接再分析）\n"
        "logs\\               最近几天的运行日志\n"
        "screenshot.png      导出时的屏幕截图\n"
        "gray_test.png       纯灰阶测试图，全屏查看 + 手机拍屏对比用\n\n"
        "怎么判断噪点是哪一层：\n"
        "  · 截图里也有噪点     → 出在软件渲染 / 缩放层\n"
        "  · 截图干净、肉眼看有 → 出在显卡 LUT / 面板 / 线材层\n"
        "  · 手机拍屏有、截屏无 → 同上（像素级证据）\n"
    )


# ══════════════════════ 灰阶测试图 ══════════════════════

def gray_test_png_bytes(width=1920, height=1080):
    """生成纯灰阶测试图（不依赖 Qt / PIL，手写 PNG）。

    左右两半：左半 16 级灰阶阶梯（看有没有色带/抖动），
    右半 0~255 连续渐变（看有没有噪点/断阶）。
    底部一条 5% 暗部渐变（噪点最容易在这露出来）。
    """
    import zlib

    rows = []
    step_w = (width // 2) // 16
    for y in range(height):
        row = bytearray()
        row.append(0)                                    # filter type 0
        for x in range(width):
            if x < width // 2:
                v = (x // max(1, step_w)) * 17           # 0,17,...255 阶梯
            else:
                v = int((x - width // 2) / (width - width // 2) * 255)
            if y > height * 0.9:
                # 底部暗部渐变：0~26（10% 亮度），噪点/色带最容易显形
                v = min(v, int((x / width) * 26))
            row += bytes((v, v, v))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    return png
