"""线程与事件：替代 QThread / Signal 的轻量实现。

为什么需要
----------
lite 用 Qt，plus 用 WebView2，两者共用一份 core。`QThread` 和 `Signal`
把 core 绑死在 PySide6 上（plus 因此打不进 14MB 的体积），所以这里给出
一套**接口一致**的替代：

    class Foo(Worker):
        tick = Event()          # 等价于 Signal()
        def run(self): ...

    worker = Foo()
    worker.tick.connect(handler)
    worker.start()

`start / isRunning / wait(ms) / quit / finished` 与 QThread 同名同语义，
调用方（含全部测试）不需要改。

事件派发（关键约束）
--------------------
worker 线程**绝不直接调用 UI**：

1. `emit()` 时如果有排空器（`install_dispatcher()` 已调用），事件进线程安全
   队列，立刻返回；
2. UI 层在自己的线程里排空：
   - lite：`install_qt_dispatcher()`（QTimer 30ms 一次）
   - plus：JS 每 100ms 调 `drain_events()` 通过桥接取走
3. 没有排空器时（单元测试、脚本）**同步派发**，保持老测试的确定性。

这样同一份 core 在两种壳里都不会出现「工作线程直接改控件/WebView」。
"""

import queue
import threading
from typing import Any, Callable, List, Tuple

#: 事件队列上限。没有上限时，若 UI 线程卡住（模态框 / 长任务），
#: worker 会一直往里堆，几小时能吃掉几百 MB。溢出丢最旧的，并计数。
MAX_EVENTS = 2000

#: 待派发事件：(事件名, 参数元组, 订阅者快照)
_EVENTS: "queue.Queue[Tuple[str, tuple, tuple]]" = queue.Queue(maxsize=MAX_EVENTS)

#: 溢出丢弃计数（只 warn 一次，避免刷屏）
_dropped = 0
_drop_warned = False

#: 是否已安装排空器（只有 UI 层安装后才走队列）
_DISPATCH_ON = threading.Event()


# ───────────────────────────── 事件 ─────────────────────────────
class Emitter:
    """Signal 的最小替代：connect / disconnect / emit。"""

    __slots__ = ("name", "_subs", "_lock")

    def __init__(self, name: str = ""):
        self.name = name
        self._subs: List[Callable] = []
        self._lock = threading.Lock()

    def connect(self, slot: Callable, *args, **kwargs):
        """兼容 `connect(slot, Qt.DirectConnection)` 这类多参调用。"""
        if slot is None:
            return
        with self._lock:
            if slot not in self._subs:
                self._subs.append(slot)

    def disconnect(self, slot: Callable = None):
        with self._lock:
            if slot is None:
                self._subs.clear()
            elif slot in self._subs:
                self._subs.remove(slot)

    def emit(self, *args):
        with self._lock:
            subs = tuple(self._subs)
        if _DISPATCH_ON.is_set():
            _put_event((self.name, args, subs))
        else:
            _fire(subs, args)

    # 兼容少数把信号当属性读的地方
    def __call__(self, *args):
        self.emit(*args)


class Event:
    """类属性描述符：`tick = Event()` 等价于 `Signal()`。

    每个实例拿到独立 Emitter（QThread 的 Signal 是类级共享，但所有调用方
    都按实例 connect，语义一致且更安全）。
    """

    def __init__(self, *types):
        self._types = types
        self._name = "event"

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        key = "_evt_" + self._name
        em = obj.__dict__.get(key)
        if em is None:
            em = Emitter(self._name)
            obj.__dict__[key] = em
        return em


def _put_event(item):
    """入队；满了两件事：丢最旧、计数（首次 warn 一次）。"""
    global _dropped, _drop_warned
    try:
        _EVENTS.put_nowait(item)
        return
    except queue.Full:
        pass
    try:
        _EVENTS.get_nowait()          # 丢最旧
    except queue.Empty:
        pass
    _dropped += 1
    try:
        _EVENTS.put_nowait(item)
    except queue.Full:
        _dropped += 1                  # 连塞都塞不进（并发），记一次
    if not _drop_warned:
        _drop_warned = True
        try:
            from core.logger import Logger
            Logger.warn(f"事件队列已满（{MAX_EVENTS}），开始丢弃最旧事件")
        except Exception:              # noqa: BLE001
            pass


def _fire(subs, args, name=""):
    for slot in subs:
        try:
            slot(*args)
        except Exception as e:                 # noqa: BLE001 - 单个订阅者异常不拖垮派发
            # ★ 静默吞异常会让「退出软件」这类链路莫名失效且查不到原因
            #   （3A.1 实测就踩过：quit 没执行，日志一片空白）。记一条 warn。
            try:
                from core.logger import Logger
                Logger.warn(f"事件处理异常（{name or 'event'} / "
                            f"{getattr(slot, '__name__', slot)}）：{e}")
            except Exception:                  # noqa: BLE001
                pass


# ───────────────────────────── 派发 ─────────────────────────────
def install_dispatcher():
    """装上排空器：之后 emit 走队列，由 UI 线程调用 drain_events() 交付。"""
    _DISPATCH_ON.set()


def emit_event(name: str, *args):
    """给 core 服务用：发一条「没有订阅者」的事件。

    装了排空器（plus）→ 进队列，由 JS 轮询取走；
    没装（lite）→ 直接丢弃（lite 走自己的 detector 回调，不依赖这里）。
    """
    if _DISPATCH_ON.is_set():
        _put_event((name, args, ()))


def uninstall_dispatcher():
    _DISPATCH_ON.clear()


def dispatcher_installed() -> bool:
    return _DISPATCH_ON.is_set()


def _brief(value: Any) -> Any:
    """给 plus 用：能 JSON 化的原样返回，其余转字符串。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _brief(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_brief(v) for v in value]
    return str(value)


def drain_events(limit: int = 200, for_ui: bool = False,
                 with_stats: bool = False):
    """排空队列并交付给订阅者。

    默认返回事件摘要列表（保持老调用方语义）；`with_stats=True` 时返回
    `{"events": [...], "dropped": N}`，其中 dropped 是**自上次读取以来**
    因队列溢出被丢掉的条数（读取后清零）。
    """
    global _dropped
    out: List[dict] = []
    for _ in range(max(0, int(limit))):
        try:
            name, args, subs = _EVENTS.get_nowait()
        except queue.Empty:
            break
        _fire(subs, args, name)
        out.append({"type": name, "args": [_brief(a) for a in args]})

    if with_stats:
        dropped = _dropped
        _dropped = 0
        return {"events": out, "dropped": dropped}
    return out


def pending_events() -> int:
    return _EVENTS.qsize()


def install_qt_dispatcher(interval_ms: int = 30):
    """lite 专用：在主线程装一个 QTimer 定时排空队列。返回 timer（要保留引用）。"""
    from PySide6.QtCore import QTimer

    install_dispatcher()
    timer = QTimer()
    timer.setInterval(max(10, int(interval_ms)))
    timer.timeout.connect(drain_events)
    timer.start()
    return timer


# ───────────────────────────── 线程 ─────────────────────────────
class Worker:
    """QThread 的替代：同名 API，跑 Python 线程。"""

    finished = Event()

    def __init__(self, parent=None, *args, **kwargs):
        self._parent = parent              # 仅为兼容 QThread(parent)，不使用
        self._thread = None
        self._quit_flag = threading.Event()

    # ── 生命周期 ──
    def start(self):
        if self.isRunning():
            return
        self._quit_flag.clear()
        self._thread = threading.Thread(target=self._bootstrap,
                                        name=type(self).__name__, daemon=True)
        self._thread.start()

    def _bootstrap(self):
        try:
            self.run()
        except Exception as e:                     # noqa: BLE001 - 线程死掉也要发 finished
            try:
                from core.logger import Logger
                Logger.error(f"{type(self).__name__} 线程异常：{e}")
            except Exception:                      # noqa: BLE001
                pass
        finally:
            self.finished.emit()

    def run(self):
        raise NotImplementedError

    def isRunning(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def wait(self, ms: int = None) -> bool:
        """等价 QThread.wait(ms)：返回「线程是否已结束」。"""
        if self._thread is None:
            return True
        timeout = None if ms is None else max(0.0, ms / 1000.0)
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def quit(self):
        """等价 QThread.quit()：置退出标志（子类在自己的循环里检查）。"""
        self._quit_flag.set()

    def isInterruptionRequested(self) -> bool:
        return self._quit_flag.is_set()

    def requestInterruption(self):
        self._quit_flag.set()
