"""
进程检测
"""

import os
import time
import psutil
from core.workers import Event, Worker

from core.logger import Logger


class ProcessDetector(Worker):
    triggered = Event()          # 参数 (profile_id, reason)

    def __init__(self, interval=3.0, parent=None):
        super().__init__(parent)
        self._running = False
        self._interval = max(0.5, float(interval))
        self._debounce_count = max(2, int(round(2.0 / self._interval)))
        self._profiles = []
        self._states = {}
        self._stable_count = {}

    def set_interval(self, interval):
        self._interval = max(0.5, float(interval))
        self._debounce_count = max(2, int(round(2.0 / self._interval)))

    def update_profiles(self, profiles_data):
        self._profiles = profiles_data
        # ★ 清理已删除档案的残留状态
        valid_ids = {p["id"] for p in profiles_data}
        self._states = {k: v for k, v in self._states.items() if k in valid_ids}
        self._stable_count = {
            k: v for k, v in self._stable_count.items() if k in valid_ids
        }
        for p in profiles_data:
            pid = p["id"]
            if pid not in self._states:
                # ★ 必须用和 _tick 一致的字符串状态，布尔值会导致
                #   监控启动时游戏已在运行 → 2 秒后被误判为「刚启动」误触发
                self._states[pid] = (
                    "running" if self._is_running(p["procs"]) else "stopped"
                )
                self._stable_count[pid] = 0

    def run(self):
        self._running = True
        Logger.info(f"监控启动（检测间隔 {self._interval:g} 秒）")

        while self._running:
            try:
                self._tick()
            except Exception as e:
                Logger.error(f"检测异常：{e}")

            steps = int(self._interval * 10)
            for _ in range(max(steps, 5)):
                if not self._running:
                    break
                time.sleep(0.1)

        Logger.info("监控停止")

    def stop(self):
        self._running = False

    def _debug(self, msg):
        """D3b 诊断：DONGYU_DETECT_DEBUG=1 时每次扫描打印匹配细节。"""
        if os.environ.get("DONGYU_DETECT_DEBUG") != "1":
            return
        try:
            Logger.info(f"[detect] {msg}")
        except Exception:                      # noqa: BLE001
            pass
        try:
            import tempfile
            with open(os.path.join(tempfile.gettempdir(), "dd_detect.log"),
                      "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except OSError:
            pass

    def _tick(self):
        if os.environ.get("DONGYU_DETECT_DEBUG") == "1":
            names = sorted(_running_names())
            self._debug(f"候选进程 {len(names)} 个: {names[:40]}")
            self._debug(f"档案数据: {[(p['id'], p['procs'], p['trigger_mode']) for p in self._profiles]}")
        for p in self._profiles:
            pid = p["id"]
            procs = p["procs"]
            mode = p["trigger_mode"]

            if not procs or mode == "manual":
                continue

            now_state = "running" if self._is_running(procs) else "stopped"
            self._debug(f"档案 {p['id']} procs={procs} state={now_state} "
                        f"prev={self._states.get(pid, now_state)} "
                        f"stable={self._stable_count.get(pid, 0)} "
                        f"debounce={self._debounce_count}")
            prev_state = self._states.get(pid, now_state)

            if now_state == prev_state:
                self._stable_count[pid] = 0
                continue

            cnt = self._stable_count.get(pid, 0) + 1
            self._stable_count[pid] = cnt

            if cnt < self._debounce_count:
                continue

            self._stable_count[pid] = 0
            self._states[pid] = now_state

            # ★ 稳定状态变化时发射信号，进入/退出由页面根据 trigger_mode
            #   和 reason 决定执行哪套动作
            if now_state == "running":
                Logger.info(f"检测到「{p['name']}」已启动")
                self.triggered.emit(pid, "已启动")
            else:
                Logger.info(f"检测到「{p['name']}」已关闭")
                self.triggered.emit(pid, "已关闭")

    @staticmethod
    def _is_running(proc_names):
        if not proc_names:
            return False
        running = _running_names()
        for name in proc_names:
            target = name.lower().strip()
            if not target:
                continue
            if target in running:
                return True
            # ★ 用户可能省略 .exe（如写 notepad 而不是 notepad.exe）
            if not target.endswith(".exe") and target + ".exe" in running:
                return True
        return False


def _running_names():
    """当前运行中的进程名集合（小写）。

    ★ 逐条容错：旧写法是集合推导 `{p.name() for p in ...}`，只要系统里有一个
    读不到名字的进程（杀软、反作弊、别人的管理员进程），整个推导抛异常，
    被 except 吞掉后返回空集合 —— 结果是所有档案都被判成「没运行」。

    ★ 双源合并（第 158 轮）：psutil 只能拿到「同权限下可读」的进程名，
    管理员进程 / 反作弊保护进程经常读不到 name（AccessDenied），
    而 Toolhelp32 快照只依赖 CreateToolhelp32Snapshot，能把它们列出来。
    所以**每次**都合并两个集合，而不是只在 psutil 返回空时才兜底 ——
    后者会导致「psutil 能读 100 个进程但恰好漏掉目标」时永远检测不到。
    Toolhelp 失败只影响它自己那一份，psutil 结果照常返回。
    """
    names = set()
    try:
        for proc in psutil.process_iter(["name"]):
            try:
                info = getattr(proc, "info", None)
                n = info.get("name") if isinstance(info, dict) else None
                if not n:
                    n = proc.name()
            except Exception:
                continue
            if n:
                names.add(str(n).lower())
    except Exception:
        pass

    toolhelp = set()
    try:
        from core.proc_query import _toolhelp_names
        toolhelp = {str(v).lower() for v in _toolhelp_names().values() if v}
    except Exception:
        toolhelp = set()

    merged = names | toolhelp
    if os.environ.get("DONGYU_DETECT_DEBUG") == "1":
        try:
            from core.logger import Logger
            Logger.info(f"[detect] 名字来源 psutil={len(names)} "
                        f"toolhelp={len(toolhelp)} 合并={len(merged)}")
        except Exception:                      # noqa: BLE001
            pass
        try:
            import tempfile
            with open(os.path.join(tempfile.gettempdir(), "dd_detect.log"),
                      "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} 来源 psutil={len(names)} "
                        f"toolhelp={len(toolhelp)} 合并={len(merged)}\n")
        except OSError:
            pass
    return merged
