# -*- coding: utf-8 -*-
"""系统时间同步（Windows 时间服务优先，SNTP 回退）。

对外接口：
    sync_now(force=False)      → (ok, status, data)
        status ∈ {"ok", "accurate", "no_admin", "blocked", "fail"}
        data   = {ts, status, message, offset, source, method}
    last_result()             → dict | None    读上次同步记录
    write_blocked_reason()    → str | None     测试进程 / 只读闸门
    auto_sync_on_startup()    → 启动后台同步一次（受 time_sync_auto 控制）

两级实现：
1. 首选 Windows 时间服务：确保 w32time 服务在运行（停着就尝试启动），
   再执行 w32tm /resync /force —— 与系统设置里「立即同步」同一套东西。
2. 回退自实现 SNTP：取 SNTP 参考时间，SetSystemTime 写入（带毫秒），
   写完用 GetSystemTimePreciseAsFileTime 读回校验，误差 >200ms 算失败。

行为约定：
★ 偏差在阈值 0.05 秒（50ms）以内才报「已准确」；否则必须写。
  旧版阈值 2 秒会把 +2.000 秒的真实偏差判成「已准确」（用户实测反馈）。
★ 所有失败路径都不改系统时间。取不到参考时间 / 被闸门拦 / 非管理员 /
  写失败 / 读回校验失败，一律不动时钟。
★ 测试进程永远不许真改时间，见 write_blocked_reason()。
"""

import ctypes
import ctypes.wintypes as wt
import datetime
import json
import os
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.request

from core.config import Config
from core.logger import Logger
from core import sys_settings

# ══════ 常量 ══════
CONFIG_KEY = "time_sync_last"        # 上次同步结果（落 Config，不新开文件）
AUTO_KEY = "time_sync_auto"          # 启动时自动同步开关，默认开
DEFAULT_THRESHOLD = 0.05             # 秒；偏差 <= 50ms 才算「已准确」
READBACK_TOLERANCE = 0.2             # 秒；写入后读回与目标差超过 200ms 算失败
SNTP_PORT = 123
SNTP_TIMEOUT = 2.0
HTTP_TIMEOUT = 4.0
W32TM_TIMEOUT = 20.0

# NTP 纪元 = 1900-01-01，与 Unix 纪元差 2208988800 秒
_NTP_EPOCH_DELTA = 2208988800
# FILETIME (1601-01-01) 到 Unix 纪元（1970-01-01）的 100ns 计数差
_FILETIME_UNIX_DELTA = 116444736000000000

SNTP_HOSTS = ("stdtime.gov.hk", "ntp.aliyun.com", "time.windows.com")
HTTP_DATE_URLS = ("https://www.baidu.com", "https://www.qq.com")

# ══════ Win32 原型（必须声明：64 位下句柄默认按 int 截断） ══════
# ★ use_last_error=True：ctypes.windll 不会把 GetLastError 存到 ctypes 侧，
#   用了它才能用 ctypes.get_last_error() 拿到真实错误码（否则恒为 0）。
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.GetSystemTimePreciseAsFileTime.restype = None
_k32.GetSystemTimePreciseAsFileTime.argtypes = [ctypes.c_void_p]
_k32.SetSystemTime.restype = wt.BOOL
_k32.SetSystemTime.argtypes = [ctypes.c_void_p]

_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_adv.OpenSCManagerW.restype = ctypes.c_void_p
_adv.OpenSCManagerW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
_adv.OpenServiceW.restype = ctypes.c_void_p
_adv.OpenServiceW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, wt.DWORD]
_adv.QueryServiceStatus.restype = wt.BOOL
_adv.QueryServiceStatus.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_adv.StartServiceW.restype = wt.BOOL
_adv.StartServiceW.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p]
_adv.CloseServiceHandle.restype = wt.BOOL
_adv.CloseServiceHandle.argtypes = [ctypes.c_void_p]

SC_MANAGER_CONNECT = 0x0001
SERVICE_QUERY_STATUS = 0x0004
SERVICE_START = 0x0010
_SVC_RUNNING = 4


def _fmt_delta(sec):
    """偏差显示到毫秒：+2.031 秒 / -0.024 秒。"""
    try:
        return f"{float(sec):+.3f} 秒"
    except (TypeError, ValueError):
        return "?"


def _now_precise():
    """当前 UTC 时间（秒，浮点）。用 GetSystemTimePreciseAsFileTime，精度 ~µs。

    ★ 不用 time.time()：Windows 上 time.time() 粒度约 15.6ms，而阈值是 50ms，
      用粗时钟会让阈值判断本身就不准。
    ★ 读回校验也靠它 —— 它和 SetSystemTime 是同一套系统时钟，能真实反映
      写入结果，不是自己骗自己。
    """
    try:
        ft = ctypes.c_ulonglong(0)
        _k32.GetSystemTimePreciseAsFileTime(ctypes.byref(ft))
        if ft.value > 0:
            return (ft.value - _FILETIME_UNIX_DELTA) / 1e7
    except Exception:                        # noqa: BLE001
        pass
    return time.time()


# ══════ 测试闸门 ══════
def write_blocked_reason():
    """返回拦截原因；None 表示允许真实修改系统时间。

    ★ 直接复用 sys_settings 的闸门，不复制：闸门有多份就会有一份漏，
      改系统时间比改分辨率的破坏面更大。另加只读环境变量当第二层。
    """
    reason = sys_settings.write_blocked_reason()
    if reason:
        return reason
    if os.environ.get("DONGYU_NO_TIME_WRITE") == "1":
        return "只读模式"
    return None


def is_admin():
    """当前进程是否有管理员权限。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                        # noqa: BLE001
        return False


# ══════ SNTP（回退路径） ══════
def _ntp_to_unix(raw8):
    """NTP 8 字节时间戳（大端：4 字节秒 + 4 字节小数）→ Unix 秒（float）。

    ★ 字节序必须大端（网络序），纪元差 2208988800 秒；小数部分除以 2^32
      换算成秒 —— 三位都不能改错，改错就是几百毫秒的系统性偏置。
    """
    sec, frac = struct.unpack("!II", raw8)
    return (sec - _NTP_EPOCH_DELTA) + frac / 2 ** 32


def _query_sntp(host, timeout=SNTP_TIMEOUT):
    """向单个 NTP 服务器取 UTC 时间（秒，float）。失败返回 None。

    ★ 用标准四时间戳公式，不是「服务器发送时刻 + rtt/2」：
        offset = ((T2 - T1) + (T3 - T4)) / 2
        utc(T4) = T4 + offset
      这样能抵消服务器处理耗时；旧版用 T3 + rtt/2 会带入服务器内部的
      驻留延迟，而且 T1 用的是粗粒度 time.time()，会引入毫秒级偏置。
    ★ 字段偏移（NTPv4 48 字节）：
        [24:32] originate = T1（回声）, [32:40] receive = T2, [40:48] transmit = T3
      顺序别写错：旧代码只读了 T3，没做四时间戳抵消。
    """
    pkt = bytearray(48)
    pkt[0] = 0x23            # LI=0 VN=4 Mode=3(client)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            t1 = _now_precise()
            s.sendto(bytes(pkt), (host, SNTP_PORT))
            data, _addr = s.recvfrom(48)
            t4 = _now_precise()
    except Exception as e:                   # noqa: BLE001 - 单源失败换下一个
        Logger.info(f"SNTP {host} 失败：{e}")
        return None

    if len(data) < 48:
        return None
    stratum = data[1] & 0xFF
    if stratum == 0 or stratum > 15:         # KISS-OF-DEATH / 未同步
        return None
    raw_t3 = data[40:48]
    if raw_t3[:4] == b"\x00\x00\x00\x00":
        return None
    try:
        t2 = _ntp_to_unix(data[32:40])
        t3 = _ntp_to_unix(raw_t3)
    except Exception:                        # noqa: BLE001
        return None
    offset = ((t2 - t1) + (t3 - t4)) / 2.0
    # 往返延迟过大（>1.5s）说明结果不可信，丢弃换源
    delay = (t4 - t1) - (t3 - t2)
    if delay < -0.05 or delay > 1.5:
        Logger.info(f"SNTP {host} 延迟异常：{delay:.3f}s")
        return None
    return t4 + offset


def _query_http_date(url, timeout=HTTP_TIMEOUT):
    """从 HTTPS 响应头 Date 取时间（秒，float）。失败返回 None。

    ★ Date 头精度只到整秒，只配当最后兜底（误差最大 1 秒）。
    """
    try:
        req = urllib.request.Request(url, method="HEAD",
            headers={"User-Agent": "DongyuTool/1.0"})
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=ssl.create_default_context()) as r:
            date_hdr = r.headers.get("Date")
            if not date_hdr:
                return None
            dt = datetime.datetime.strptime(
                date_hdr, "%a, %d %b %Y %H:%M:%S GMT")
            return dt.replace(tzinfo=datetime.timezone.utc).timestamp()
    except Exception as e:                   # noqa: BLE001
        Logger.info(f"HTTPS Date {url} 失败：{e}")
        return None


def get_reference_time():
    """取参考 UTC 时间。返回 (utc_seconds | None, 来源说明)。"""
    for host in SNTP_HOSTS:
        t = _query_sntp(host)
        if t is not None:
            return t, f"SNTP:{host}"
    for url in HTTP_DATE_URLS:
        t = _query_http_date(url)
        if t is not None:
            return t, f"HTTPS:{url}"
    return None, ""


# ══════ Windows 时间服务（首选路径） ══════
class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [("dwServiceType", wt.DWORD), ("dwCurrentState", wt.DWORD),
                ("dwControlsAccepted", wt.DWORD), ("dwWin32ExitCode", wt.DWORD),
                ("dwServiceSpecificExitCode", wt.DWORD),
                ("dwCheckPoint", wt.DWORD), ("dwWaitHint", wt.DWORD)]


def _svc_state(handle):
    """当前服务状态码（4=RUNNING）。失败返回 0。"""
    try:
        st = _SERVICE_STATUS()
        if _adv.QueryServiceStatus(handle, ctypes.byref(st)):
            return int(st.dwCurrentState)
    except Exception:                        # noqa: BLE001
        pass
    return 0


def ensure_w32time_running(wait_seconds=5.0):
    """确保 W32Time 服务在运行。返回 (ok, message)。

    ★ 服务停着时 w32tm /resync 会直接报「时间服务未运行」，所以先拉起来。
    ★ 用 WinAPI 而不是 `sc start w32time`：少一个进程、不依赖 PATH 和本地化输出。
    ★ 句柄必须声明 restype=c_void_p，否则 64 位下被截成 32 位。
    """
    scm = _adv.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        return False, f"无法打开服务管理器（错误 {ctypes.get_last_error()}）"
    try:
        h = _adv.OpenServiceW(scm, "w32time",
                              SERVICE_QUERY_STATUS | SERVICE_START)
        if not h:
            return False, f"无法打开 W32Time 服务（错误 {ctypes.get_last_error()}）"
        try:
            if _svc_state(h) == _SVC_RUNNING:
                return True, "已在运行"
            if not _adv.StartServiceW(h, 0, None):
                err = ctypes.get_last_error()
                if err != 1056:              # 1056 = 服务已在运行
                    return False, f"启动 W32Time 服务失败（错误 {err}）"
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                time.sleep(0.1)
                if _svc_state(h) == _SVC_RUNNING:
                    return True, "已启动"
            return False, "W32Time 服务启动超时"
        finally:
            _adv.CloseServiceHandle(h)
    finally:
        _adv.CloseServiceHandle(scm)


def _decode_console(raw):
    """w32tm 输出解码：本地代码页（中文 Windows 是 GBK）优先，再试 UTF-8。"""
    if not raw:
        return ""
    for enc in ("mbcs", "gbk", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:                    # noqa: BLE001
            continue
    return raw.decode("utf-8", "replace")


# 失败特征串：英文 + 中文 Windows 都要认（w32tm 输出本地化）
_W32TM_FAIL_HINTS = (
    "did not resync", "no time data", "not resync", "failed",
    "没有可用的时间数据", "未重新同步", "未能重新同步", "失败",
)


def _w32tm_exe():
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", "w32tm.exe")


def run_w32tm_resync():
    """调用 w32tm /resync /force。返回 (ok, detail)。

    ★ w32tm 的退出码在部分系统上失败也返回 0（如「没有可用的时间数据」），
      所以除了 returncode 还要看输出里的失败特征串；最终是否真同步上
      由调用方读回时间校验，这里只报「命令是否像成功」。
    """
    exe = _w32tm_exe()
    if not os.path.exists(exe):
        return False, f"找不到 {exe}"
    try:
        r = subprocess.run(
            [exe, "/resync", "/force"],
            capture_output=True, timeout=W32TM_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return False, f"w32tm /resync 超时（>{W32TM_TIMEOUT:.0f}s）"
    except Exception as e:                   # noqa: BLE001
        return False, f"w32tm 执行失败：{e}"

    out = (_decode_console(r.stdout or b"") +
           _decode_console(r.stderr or "")).strip()
    low = out.lower()
    bad = any(h in low for h in _W32TM_FAIL_HINTS)
    if r.returncode != 0 or bad:
        line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
        detail = (line or "无输出")[:160]
        return False, f"w32tm 返回 {r.returncode}：{detail}"
    return True, (out.splitlines()[-1].strip()[:160] if out else "成功")


# ══════ 写系统时间（回退路径） ══════
class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [("wYear", wt.WORD), ("wMonth", wt.WORD),
                ("wDayOfWeek", wt.WORD), ("wDay", wt.WORD),
                ("wHour", wt.WORD), ("wMinute", wt.WORD),
                ("wSecond", wt.WORD), ("wMilliseconds", wt.WORD)]


def _utc_to_systemtime(utc_seconds):
    """Unix 秒 → SYSTEMTIME（UTC，含毫秒）。

    ★ 毫秒字段必须填，单测锁住，避免有人「优化」成只填到秒。
    ★ DayOfWeek 用 Windows 口径（周日=0）；Python weekday() 周一=0，要 +1 再 %7。
    """
    dt = datetime.datetime.fromtimestamp(float(utc_seconds),
                                         tz=datetime.timezone.utc)
    st = _SYSTEMTIME()
    st.wYear = dt.year
    st.wMonth = dt.month
    st.wDayOfWeek = (dt.weekday() + 1) % 7
    st.wDay = dt.day
    st.wHour = dt.hour
    st.wMinute = dt.minute
    st.wSecond = dt.second
    st.wMilliseconds = dt.microsecond // 1000
    return st


def _set_system_time(utc_seconds):
    """把 UTC 时间写进系统时钟。返回 (ok, err_code)。

    ★ SetSystemTime 收的是 UTC，绝不能传本地时间（否则时区被抵消两次）。
    """
    st = _utc_to_systemtime(utc_seconds)
    try:
        ok = bool(_k32.SetSystemTime(ctypes.byref(st)))
        return ok, (0 if ok else ctypes.get_last_error() or -1)
    except Exception as e:                   # noqa: BLE001
        return False, str(e)


def _readback_error(target_utc, t_ref_mono):
    """写入后读回校验：读回的本地 UTC 与「目标 + 已流逝秒数」之差（秒）。"""
    elapsed = time.monotonic() - t_ref_mono
    return _now_precise() - (target_utc + elapsed)


# ══════ 记录 ══════
def _record(status, message, offset=None, source="", method=""):
    """把结果落 Config（键 time_sync_last），供界面显示。"""
    data = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": status,
        "message": message,
        "offset": None if offset is None else round(float(offset), 4),
        "source": source,
        "method": method,
    }
    try:
        Config.set(CONFIG_KEY, data)
        Config.save()
    except Exception as e:                   # noqa: BLE001 - 落盘失败不影响同步结论
        Logger.warn(f"同步结果落盘失败：{e}")
    return data


def last_result():
    """读上次同步记录；没有记录返回 None。"""
    try:
        v = Config.get(CONFIG_KEY)
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v:
            return json.loads(v)
    except Exception:                        # noqa: BLE001
        return None
    return None


# ══════ 同步主流程 ══════
def sync_now(threshold=DEFAULT_THRESHOLD, force=False):
    """同步一次系统时间。返回 (ok, status, data)。

    status:
      ok        已写入（偏差超阈值）
      accurate  已准确（偏差 <= 阈值，未写入）
      no_admin  需要管理员
      blocked   被闸门拦下（测试进程 / 只读模式）
      fail      取不到参考时间、写入失败、或写后读回校验失败

    顺序：先取参考时间 → 判阈值 → 闸门 → 管理员 → w32tm 时间服务
          → 失败则回退 SNTP 写入 + 读回校验。
    """
    t_ref = time.monotonic()
    utc, source = get_reference_time()
    if utc is None:
        msg = "无法获取参考时间（SNTP 与 HTTPS 均失败）"
        Logger.warn(msg)
        return False, "fail", _record("fail", msg)

    local = _now_precise()
    offset = utc - local
    offset_txt = _fmt_delta(offset)

    if not force and abs(offset) <= threshold:
        msg = f"已准确（偏差 {offset_txt}）"
        Logger.info(f"时间同步：{msg}，来源 {source}")
        return True, "accurate", _record("accurate", msg, offset, source)

    reason = write_blocked_reason()
    if reason:
        msg = f"被闸门拦下（{reason}），未修改系统时间"
        Logger.warn(f"时间同步：{msg}；偏差 {offset_txt}，来源 {source}")
        return False, "blocked", _record("blocked", msg, offset, source)

    if not is_admin():
        msg = f"需要管理员权限才能修改系统时间（偏差 {offset_txt}）"
        Logger.warn(f"时间同步：{msg}，来源 {source}")
        return False, "no_admin", _record("no_admin", msg, offset, source)

    # ── 一级：Windows 时间服务 ──
    svc_ok, svc_msg = ensure_w32time_running()
    if svc_ok:
        w_ok, w_detail = run_w32tm_resync()
    else:
        w_ok, w_detail = False, svc_msg
    if w_ok:
        err = _readback_error(utc, t_ref)
        if abs(err) <= READBACK_TOLERANCE:
            msg = f"已同步（Windows 时间服务，偏差 {offset_txt}）"
            Logger.info(f"时间同步：{msg}，来源 {source}，读回误差 {_fmt_delta(err)}")
            return True, "ok", _record("ok", msg, offset, source, "w32tm")
        w_detail = f"写后读回误差 {_fmt_delta(err)}"
    Logger.warn(f"Windows 时间服务未完成（{w_detail}），回退 SNTP 写入")

    # ── 二级：SNTP 写入 + 读回校验 ──
    t_write = time.monotonic()
    target = utc + (t_write - t_ref)          # 补偿取时到写入之间的耗时
    ok, err = _set_system_time(target)
    if not ok:
        msg = f"写入系统时间失败（错误码 {err}）"
        Logger.error(f"时间同步：{msg}；偏差 {offset_txt}，来源 {source}")
        return False, "fail", _record("fail", msg, offset, source, "sntp")

    back = _readback_error(target, t_write)
    if abs(back) > READBACK_TOLERANCE:
        msg = (f"写入后校验失败（读回误差 {_fmt_delta(back)}，"
               f"超过 {READBACK_TOLERANCE * 1000:.0f} ms）")
        Logger.error(f"时间同步：{msg}；来源 {source}")
        return False, "fail", _record("fail", msg, offset, source, "sntp")

    msg = f"已同步（SNTP，偏差 {offset_txt}）"
    Logger.info(f"时间同步：{msg}，来源 {source}，读回误差 {_fmt_delta(back)}")
    return True, "ok", _record("ok", msg, offset, source, "sntp")


# ══════ 启动自动同步 ══════
_auto_lock = threading.Lock()
_auto_started = False


def auto_sync_enabled():
    """启动时自动同步是否开启，默认开。"""
    return Config.get(AUTO_KEY, True) is not False


def auto_sync_on_startup(delay=5.0):
    """启动后延迟若干秒，在后台线程同步一次。返回是否真的排上了任务。

    ★ 三重限制：auto 开关关闭不跑；进程内只排一次；延迟 5 秒在首屏之后。
    ★ 失败只写日志，不弹窗、不阻塞。
    """
    global _auto_started
    if not auto_sync_enabled():
        Logger.info("时间同步：启动自动同步已关闭")
        return False
    with _auto_lock:
        if _auto_started:
            return False
        _auto_started = True

    def _worker():
        try:
            time.sleep(delay)
            ok, status, data = sync_now()
            if not ok:
                detail = data.get("message", "") if isinstance(data, dict) else str(data)
                Logger.warn(f"启动自动同步未完成（{status}）：{detail}")
        except Exception as e:               # noqa: BLE001 - 后台失败不影响主程序
            Logger.warn(f"启动自动同步异常：{e}")

    threading.Thread(target=_worker, name="time-sync-auto",
                     daemon=True).start()
    return True
