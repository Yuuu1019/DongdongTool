"""
实用工具：定时关机 / 取消关机

本层只负责调用 Windows 的 shutdown 命令并记录「本软件自己安排的计划」。

关于状态的边界（重要）：
- 本软件只记录自己发起、且自己成功调用过 shutdown 的计划；
- 系统重启、程序重启、或用户在别处安排的关机，本层一律看不到，
  因此 `pending_shutdown()` 有没有记录，都不能用来断言「系统当前没有关机计划」；
- 取消关机的 `shutdown /a` 取消的是系统里**所有**待执行关机（第一段等待后），
  不区分是谁安排的，界面上必须如实告知用户。
"""

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from core.workers import Event, Worker

from core.config import Config
from core.logger import Logger
from core import proc_text

# 预设时间（分钟）
PRESET_MINUTES = (10, 30, 60, 120)

# 持久化键名：把本软件记录的计划存进现有 config.json（复用配置机制，不新增依赖）
CONFIG_KEY = "pending_shutdown"

MIN_MINUTES = 1
# Windows 的 /t 上限为 315360000 秒（10 年），这里收紧到 7 天，避免明显的误输入
MAX_MINUTES = 7 * 24 * 60

# 系统命令超时（秒）：shutdown 本身是瞬间返回的，给足 10 秒即可
_CMD_TIMEOUT = 10

# 计划任务兜底用的任务名（shutdown.exe 被系统拒绝时改走这里）
TASK_NAME = "DongyuTool_Shutdown"

ABORT_WARNING = (
    "Windows 的取消关机命令（shutdown /a）会取消系统里**所有**待执行的关机，\n"
    "不只是本软件安排的。如果其它程序也安排了关机，它会被一并取消。"
)

# 本地记录的状态（只描述本软件保存的记录，不代表 Windows 的真实关机计划）
STATE_NONE = "none"        # 没有任何本地记录
STATE_FUTURE = "future"    # deadline 在未来
STATE_EXPIRED = "expired"  # deadline 已到/已过（Windows 实际状态未知）
STATE_INVALID = "invalid"  # 记录存在但无法解析（Windows 实际状态未知）


@dataclass
class ScheduleResult:
    ok: bool
    message: str
    deadline: float = 0.0
    minutes: int = 0


@dataclass
class AbortResult:
    ok: bool
    message: str
    # 是否存在本软件记录的计划（用于区分「取消了本软件的计划」和「只可能取消了别处的计划」）
    had_record: bool = False


@dataclass
class _ShutdownRecord:
    deadline: float          # 计划关机的时间戳（time.time() 口径）
    minutes: int             # 用户选择/输入的分钟数
    scheduled_at: float = field(default_factory=time.time)
    # 安排方式：shutdown（shutdown.exe /s /t）/ task（Windows 计划任务）
    method: str = "shutdown"


# 本软件记录的唯一一条待执行计划；None 表示本软件没有有效记录
_record: _ShutdownRecord | None = None

# 配置文件里有记录但解析不出来：如实标记为「无效」，不假装知道系统状态
_invalid_record: bool = False


# ══════ 校验 ══════
def validate_minutes(text):
    """校验自定义分钟数输入；返回 (ok, 值或错误提示)"""
    raw = (text or "").strip()
    if not raw:
        return False, "请输入分钟数。"
    if not raw.isdigit():
        return False, "请输入正整数分钟数（不支持小数、负号或其它字符）。"

    minutes = int(raw)
    if minutes < MIN_MINUTES:
        return False, f"分钟数至少为 {MIN_MINUTES}。"
    if minutes > MAX_MINUTES:
        return False, f"分钟数不能超过 {MAX_MINUTES}（7 天）。"
    return True, minutes


def describe_plan(deadline, minutes=None, now=None):
    """把计划整理成界面要显示的字段"""
    now = time.time() if now is None else now
    remain = deadline - now
    return {
        "deadline": deadline,
        "deadline_text": format_clock(deadline),
        "minutes": minutes,
        "remaining": remain,
        "remaining_text": format_duration(remain),
        "elapsed": remain <= 0,
    }


def format_clock(timestamp):
    """时间戳 → 「2026-10-13 21:05:00」"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))


def format_duration(seconds):
    """剩余秒数 → 「1 小时 5 分 3 秒」"""
    total = int(seconds)
    if total <= 0:
        return "已到时间"
    hour, rest = divmod(total, 3600)
    minute, second = divmod(rest, 60)
    parts = []
    if hour:
        parts.append(f"{hour} 小时")
    if minute:
        parts.append(f"{minute} 分")
    parts.append(f"{second} 秒")
    return " ".join(parts)


# ══════ 记录 ══════
def plan_state(now=None):
    """本软件**本地记录**的状态（none / future / expired / invalid）。

    只描述本软件保存的记录，不能用来判断 Windows 里是否真的有关机计划。
    """
    if _invalid_record:
        return STATE_INVALID
    if _record is None:
        return STATE_NONE
    now = time.time() if now is None else now
    if _record.deadline <= now:
        return STATE_EXPIRED
    return STATE_FUTURE


def pending_shutdown():
    """本软件记录的待执行计划（dict）；没有任何记录返回 None。

    返回的 dict 里带 `state`（future / expired / invalid），界面据此显示：
    - future：本软件记录的计划时间还没到；
    - expired / invalid：本地记录已过期或无法解析，Windows 实际状态未知。
    """
    state = plan_state()
    if state == STATE_NONE:
        return None
    if state == STATE_INVALID:
        return {
            "state": STATE_INVALID,
            "deadline": 0.0,
            "deadline_text": "",
            "minutes": None,
            "remaining": 0.0,
            "remaining_text": "",
            "elapsed": True,
        }
    plan = describe_plan(_record.deadline, _record.minutes)
    plan["state"] = STATE_EXPIRED if plan["elapsed"] else STATE_FUTURE
    return plan


def _config_ready():
    """配置是否已初始化（路径与数据都已就绪）。

    测试或未启动 Config 的环境下返回 False，持久化操作会安全跳过，
    不会读写任何文件、也不会触碰系统。
    """
    return bool(getattr(Config, "_path", "")) and bool(getattr(Config, "_data", {}))


def load_record():
    """启动时从配置读取本软件此前记录的关机计划。

    只在软件启动 / 重新构造页面时调用；**只读配置、只写内存**，
    绝不安排或取消任何系统计划。读取失败 / 记录无法解析时：
    - 有效记录 → 内存态恢复，界面显示计划时间或「已过期」；
    - 记录存在但无法解析 → 标记为 invalid（界面如实提示，不假装知道系统状态）；
    - 记录不存在 / 配置不可用 → 保持无记录，不抛错、不碰系统。
    """
    if not _config_ready():
        return

    global _record, _invalid_record
    _record = None
    _invalid_record = False

    try:
        data = Config.get(CONFIG_KEY)
    except Exception as e:
        Logger.warn(f"读取关机计划记录失败，已忽略：{e}")
        return

    if data is None:
        return

    if not isinstance(data, dict):
        _invalid_record = True
        return

    deadline = data.get("deadline")
    minutes = data.get("minutes")
    scheduled_at = data.get("scheduled_at", 0.0)
    if (
        isinstance(deadline, bool)
        or isinstance(minutes, bool)
        or not isinstance(deadline, (int, float))
        or not isinstance(minutes, (int, float))
        or deadline <= 0
    ):
        _invalid_record = True
        return

    _record = _ShutdownRecord(
        deadline=float(deadline),
        minutes=int(minutes),
        scheduled_at=float(scheduled_at),
        method=str(data.get("method") or "shutdown"),
    )


def _persist_record():
    """把当前 _record 落盘到 config.json。

    配置未初始化或保存失败都静默跳过：持久化只是本软件记录的备份，
    失败不影响内存态，更不会安排/取消任何系统计划。
    """
    if not _config_ready():
        return
    try:
        if _record is None:
            Config.set(CONFIG_KEY, None)
        else:
            Config.set(CONFIG_KEY, {
                "deadline": _record.deadline,
                "minutes": _record.minutes,
                "scheduled_at": _record.scheduled_at,
                "method": _record.method,
            })
        Config.save()
    except Exception as e:
        # 写盘失败（权限/磁盘等）：不影响本次已成功的系统命令与内存态
        Logger.warn(f"保存关机计划记录失败，已忽略：{e}")


def clear_record():
    """清空本软件记录（内存态 + 配置），不触碰系统里可能存在的计划。"""
    global _record, _invalid_record
    _record = None
    _invalid_record = False
    _persist_record()


def _verify_cleared():
    """从磁盘再读一遍配置文件，确认本地记录确实已清除。"""
    try:
        path = Path(getattr(Config, "_path", ""))
        if not path or not path.exists():
            return True
        with open(path, "r", encoding="utf-8") as f:
            disk = json.load(f)
        if not isinstance(disk, dict):
            return False
        return disk.get(CONFIG_KEY) is None
    except Exception as e:
        Logger.warn(f"校验本地记录是否清除失败：{e}")
        return False


def _clear_persisted():
    """把「无记录」写入配置，并回读校验；返回是否成功。

    失败时恢复内存态、返回 False，绝不虚报清除成功。
    """
    if not _config_ready():
        return True
    previous = Config.get(CONFIG_KEY)
    try:
        Config.set(CONFIG_KEY, None)
        Config.save()
        if _verify_cleared():
            return True
    except Exception as e:
        Logger.warn(f"清除本地关机记录失败：{e}")
    # 失败：把内存态恢复成原样，避免与实际磁盘状态不一致
    try:
        Config.set(CONFIG_KEY, previous)
    except Exception:
        pass
    return False


def clear_expired_record():
    """清除本地的**过期 / 无效**记录；返回 (ok, message)。

    只操作本软件自己的配置文件，**绝不调用任何系统命令**：
    不安排关机，也不 shutdown /a。清除失败时不虚报成功。
    """
    state = plan_state()
    if state == STATE_FUTURE:
        return False, (
            "本软件记录的是未来的关机计划，不能当作过期记录清除。\n"
            "要取消它请用「取消关机」（那会调用系统的取消命令）。"
        )
    if state == STATE_NONE:
        return False, "没有可清除的本地记录。"

    if not _clear_persisted():
        return False, "清除本地记录失败：配置写入未完成，记录保持不变。"

    global _record, _invalid_record
    _record = None
    _invalid_record = False
    label = "无效" if state == STATE_INVALID else "过期"
    Logger.info(f"已清除本地{label}的关机计划记录（未调用任何系统命令）")
    return True, (
        f"已清除本地{label}的关机计划记录。\n\n"
        "这只清除了本软件保存的记录，没有调用任何系统命令，"
        "也没有取消 Windows 里可能存在的关机计划。"
    )


# ══════ 定时关机 ══════
def _shutdown_exe():
    """优先用 System32 下的绝对路径。

    ★ 裸 "shutdown" 依赖 PATH：装机版从计划任务启动、或别的机器上安全软件改过
      环境变量时可能解析不到，报错还说不清原因。绝对路径没有这个变量。
    """
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    p = os.path.join(root, "System32", "shutdown.exe")
    return p if os.path.isfile(p) else "shutdown"


def _run_cmd(args):
    return proc_text.run_text(
        args, timeout=_CMD_TIMEOUT, creationflags=subprocess.CREATE_NO_WINDOW
    )


def _looks_already_scheduled(rc, detail):
    """系统里已经有待执行关机的特征。

    Windows 返回 1190（A shutdown is already in progress）；中英文提示分别是
    「已计划…关闭」「already been scheduled」。这跟权限不足是两回事，必须分开处理，
    否则用户会以为「超过 10 分钟就不让安排」。
    """
    low = (detail or "").lower()
    return (
        rc == 1190
        or "1190" in low
        or "already been scheduled" in low
        or "已计划" in low
        or "已安排" in low
        or "正在关闭" in low
    )


def _schedule_via_task(deadline):
    """兜底：用 Windows 计划任务安排一次性关机；返回 (ok, 错误信息)。"""
    t = time.localtime(deadline)
    try:
        rc, out, err = _run_cmd([
            "schtasks", "/Create", "/TN", TASK_NAME,
            "/SC", "ONCE",
            "/SD", time.strftime("%m/%d/%Y", t),
            "/ST", time.strftime("%H:%M", t),
            "/TR", '"%s" /s /f' % _shutdown_exe(),
            "/RL", "HIGHEST",
            "/F",
        ])
    except Exception as e:                             # noqa: BLE001
        return False, f"计划任务创建失败：{e}"
    if rc == 0:
        Logger.info("定时关机：shutdown.exe 不可用，已改用计划任务 %s" % TASK_NAME)
        return True, ""
    detail = (err or out or "").strip() or f"schtasks 返回 {rc}"
    Logger.error(f"定时关机：计划任务兜底也失败——{detail}")
    return False, detail


def _delete_scheduled_task():
    """删除兜底计划任务；不存在时不算失败。"""
    try:
        _run_cmd(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    except Exception as e:                             # noqa: BLE001
        Logger.warn(f"删除计划任务失败（可忽略）：{e}")


def schedule_shutdown(minutes):
    """安排关机；返回 ScheduleResult。

    调用的是 `shutdown /s /t <秒> /f`：
    - /f 会强制关闭有未保存内容而阻塞关机的程序，界面上必须提示这一点；
    - Windows 只保留一个待执行关机，重复安排会覆盖上一次，本层同样覆盖记录。

    ★ 跨机器差异（别人的电脑上「30/60/120 分钟都加不进去」）：
      系统里已有一个待执行关机时，Windows 会直接给 1190 拒绝新计划，而不是像
      开发机那样静默覆盖。这里先 /a 取消再重排一次；仍失败则退到 Windows
      计划任务（就是用户说的「系统定时关机计划」），并把真实错误原样报出来。
    """
    if not isinstance(minutes, int) or isinstance(minutes, bool):
        return ScheduleResult(False, "分钟数必须是整数。")
    if minutes < MIN_MINUTES or minutes > MAX_MINUTES:
        return ScheduleResult(
            False, f"分钟数需要在 {MIN_MINUTES} 到 {MAX_MINUTES} 之间。"
        )

    seconds = minutes * 60
    exe = _shutdown_exe()
    try:
        rc, stdout, stderr = _run_cmd([exe, "/s", "/t", str(seconds), "/f"])
    except subprocess.TimeoutExpired:
        Logger.error(f"定时关机命令超时（{minutes} 分钟）")
        return ScheduleResult(False, "关机命令执行超时，未能确认是否已生效。")
    except FileNotFoundError:
        Logger.error("找不到 shutdown 命令，改用计划任务")
        rc, stdout, stderr = -1, "", "cannot find shutdown"
    except Exception as e:
        Logger.error(f"定时关机命令执行失败：{e}")
        return ScheduleResult(False, f"关机命令执行失败：{e}")

    detail = (stderr or stdout or "").strip()

    # 已有待执行关机 → 先取消再重排一次（Windows 同一时间只允许一个）
    if rc != 0 and _looks_already_scheduled(rc, detail):
        Logger.info("系统里已有待执行关机，先取消再重新安排")
        try:
            _run_cmd([exe, "/a"])
        except Exception as e:                         # noqa: BLE001
            Logger.warn(f"取消已有计划失败：{e}")
        time.sleep(0.2)
        try:
            rc, stdout, stderr = _run_cmd([exe, "/s", "/t", str(seconds), "/f"])
        except Exception as e:                         # noqa: BLE001
            Logger.error(f"重排关机命令失败：{e}")
            rc, stdout, stderr = -1, "", str(e)
        detail = (stderr or stdout or "").strip()

    if rc != 0:
        if rc == -1:
            # run_text 把超时/找不到程序/其它异常都归一为 -1，用异常串细分
            err = detail.lower()
            if "timed out" in err:
                return ScheduleResult(False, "关机命令执行超时，未能确认是否已生效。")
            if "no such file" in err or "cannot find" in err or "winerror 2" in err:
                detail = "系统里找不到 shutdown 命令"
        Logger.error(f"定时关机失败（返回码 {rc}）：{detail}")

        deadline_fallback = time.time() + seconds
        ok, task_err = _schedule_via_task(deadline_fallback)
        if ok:
            _set_record(deadline_fallback, minutes, method="task")
            return ScheduleResult(
                True,
                f"已用 Windows 计划任务安排关机，将在 {format_clock(deadline_fallback)} 执行。"
                "（shutdown 命令被系统拒绝，已自动改用计划任务）",
                deadline=deadline_fallback, minutes=minutes,
            )
        return ScheduleResult(
            False,
            f"系统拒绝了这个关机计划（返回码 {rc}）。"
            + (f"系统提示：{detail}" if detail else "请检查是否有权限限制。")
            + (f"\n计划任务也失败：{task_err}" if task_err else ""),
        )

    deadline = time.time() + seconds
    _set_record(deadline, minutes)
    Logger.info(
        f"已安排定时关机：{minutes} 分钟后（{format_clock(deadline)}）"
    )
    # 注意：上面只在 shutdown 命令成功后才会执行，所以记录只在
    # 系统命令实际成功后才落盘（_set_record 内部调用 _persist_record）。
    return ScheduleResult(
        True, f"已安排关机，将在 {format_clock(deadline)} 执行。",
        deadline=deadline, minutes=minutes,
    )


def _set_record(deadline, minutes, method="shutdown"):
    global _record
    _record = _ShutdownRecord(deadline=deadline, minutes=minutes, method=method)
    # 只有系统命令成功（调用方保证）时才落盘：命令失败不会走到这里
    _persist_record()


# ══════ 取消关机 ══════
def cancel_scheduled_shutdown():
    """调用 `shutdown /a` 取消待执行关机；返回 AbortResult。

    没有本软件记录时**不会**直接返回成功：`/a` 确实可能取消了别处安排的关机，
    也可能什么都取消（系统返回「无法中止」），只有命令成功才如实报告。
    """
    had_record = _record is not None

    try:
        rc, stdout, stderr = proc_text.run_text(
            ["shutdown", "/a"],
            timeout=_CMD_TIMEOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        Logger.error("取消关机命令超时")
        return AbortResult(
            False, "取消命令执行超时，未能确认结果，请到命令行用 shutdown /a 再试。",
            had_record,
        )
    except FileNotFoundError:
        Logger.error("找不到 shutdown 命令，无法取消关机")
        return AbortResult(
            False, "系统里找不到 shutdown 命令，无法取消关机。", had_record
        )
    except Exception as e:
        Logger.error(f"取消关机命令执行失败：{e}")
        return AbortResult(False, f"取消命令执行失败：{e}", had_record)

    if rc != 0:
        detail = (stderr or stdout or "").strip()
        if rc == -1:
            # run_text 把超时/找不到程序/其它异常都归一为 -1，用异常串细分
            err = detail.lower()
            if "timed out" in err:
                return AbortResult(
                    False, "取消命令执行超时，未能确认结果，请到命令行用 shutdown /a 再试。",
                    had_record,
                )
            if "no such file" in err or "cannot find" in err or "winerror 2" in err:
                return AbortResult(
                    False, "系统里找不到 shutdown 命令，无法取消关机。", had_record
                )
            return AbortResult(False, f"取消命令执行失败：{detail}", had_record)
        Logger.warn(f"取消关机失败（返回码 {rc}）：{detail}")
        # 记录保留原样：可能真的有别处的计划没被取消
        msg = "系统里没有处于「等待中」的关机计划，或该计划已无法取消。"
        if had_record and _record is not None:
            msg += f"\n本软件记录的计划（{format_clock(_record.deadline)}）仍然保留。"
        return AbortResult(False, msg, had_record)

    # 兜底计划任务也要一并删掉，否则「取消」之后到了时间仍然会关机
    if _record is not None and _record.method == "task":
        _delete_scheduled_task()
    clear_record()
    Logger.info("已取消待执行的关机计划")
    if had_record:
        return AbortResult(True, "已取消本软件安排的关机计划。", had_record)
    return AbortResult(
        True,
        "系统已接受取消命令：可能取消了其它程序安排的关机计划。\n"
        "本软件此前没有记录过关机计划。",
        had_record,
    )


# ══════ 后台线程 ══════
class ToolsWorker(Worker):
    """在后台执行系统命令，避免界面卡顿（与一键优化的 Worker 同一写法）"""

    MODE_SCHEDULE = "schedule"
    MODE_CANCEL = "cancel"

    finished_ok = Event()               # (mode, ScheduleResult / AbortResult)

    def __init__(self, mode, minutes=None, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.minutes = minutes

    def run(self):
        try:
            if self.mode == self.MODE_SCHEDULE:
                self.finished_ok.emit(self.mode, schedule_shutdown(self.minutes))
            else:
                self.finished_ok.emit(self.mode, cancel_scheduled_shutdown())
        except Exception as e:
            # 线程内异常不能静默：写日志并尽力回传失败结果
            Logger.error(f"实用工具后台任务异常：{e}")
            if self.mode == self.MODE_SCHEDULE:
                self.finished_ok.emit(self.mode, ScheduleResult(False, f"执行异常：{e}"))
            else:
                self.finished_ok.emit(self.mode, AbortResult(False, f"执行异常：{e}"))
