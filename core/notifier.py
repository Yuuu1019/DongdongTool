"""后台事件通知：默认固定到屏幕右下角。

这里负责的是「不在用户当前操作页面上发生」的事件——监控触发、动作执行
汇总、每个动作完成、最小化到托盘等。这类提示必须钉在屏幕右下角，不能锚
到主窗口的当前板块中心：主窗口可能被 hide()，而且后台弹窗盖在页面正中会
打断操作。

页面内操作反馈（删除成功、导出完成、表单校验失败）走 ui.notify 的
notify_info/warn/error，那条路径仍居中到当前板块，两者语义不同，别混用。
"""

import time

from core.workers import Emitter

# ★ 第 149 轮：core 不许 import ui（plus 不打包 Qt，一 import 就崩）。
#   改成三件可注入的东西，由 UI 层在启动时装配：
#     Toast           lite 的浮窗类（ui.toast.Toast）
#     _sink           通用回调（给 plus 之类不想用 Toast 的壳）
#     _read_time      按字数估时长（ui.notify.read_time）
#   三者都没有时，事件进 workers 队列，由壳自己排空（plus 的 JS 轮询）。
Toast = None
_sink = None
_read_time = None

#: 没有 sink / Toast 时的事件出口（事件名 "notify"）
_notify_events = Emitter("notify")


def set_toast_class(cls):
    """lite 启动时注入：notifier.Toast = ui.toast.Toast。"""
    global Toast
    Toast = cls


def set_sink(fn):
    """任意壳注入：fn(message=..., title=..., duration=..., icon=..., corner=...)。"""
    global _sink
    _sink = fn


def set_duration_reader(fn):
    """注入时长估算器（lite 用 ui.notify.read_time）。"""
    global _read_time
    _read_time = fn


def estimate_duration(message, base=6000, **kwargs):
    """时长估算的统一入口：有注入就用注入的，没有就按字数给个保守值。

    core 里不许 import ui（plus 不打包 Qt），所以 executor 之类的模块
    一律调这里，不直接摸 ui.notify.read_time。
    """
    if _read_time is not None:
        try:
            return _read_time(message, base=base, **kwargs)
        except Exception:                          # noqa: BLE001
            pass
    text = "" if message is None else str(message)
    cap = kwargs.get("cap", 12000)
    return min(cap, base + max(0, len(text) - 20) * 25)


class _Notifier:
    def __init__(self):
        self._recent = {}
        self._dedup_sec = 3.0

    def set_tray(self, tray_icon):
        """兼容旧接口（现在用自定义浮窗，不需要托盘）"""
        pass

    @staticmethod
    def set_toast_class(cls):
        set_toast_class(cls)

    @staticmethod
    def set_sink(fn):
        set_sink(fn)

    @staticmethod
    def set_duration_reader(fn):
        set_duration_reader(fn)

    def notify(self, message, title="咚咚游戏助手", duration=None, icon="✓", corner=True):
        """corner 默认 True：后台通知一律右下角，与关闭窗口提示同一位置。

        duration=None → 按文字量自适应（第 90 轮：固定 5 秒读不完多行结果）；
        调用方显式传值时以传入值为准。
        """
        # 去重
        now = time.time()
        key = f"{title}|{message}"
        last = self._recent.get(key, 0)
        if now - last < self._dedup_sec:
            return
        self._recent[key] = now

        # 清理过期的
        if len(self._recent) > 30:
            self._recent = {
                k: v for k, v in self._recent.items() if now - v < 60
            }

        # 时长：注入的估算器优先，其次固定 6 秒
        ms = duration
        if ms is None:
            if _read_time is not None:
                try:
                    ms = _read_time(message, base=6000)
                except Exception:                      # noqa: BLE001
                    ms = 6000
            else:
                ms = 6000

        # 显示：sink → Toast 类 → 事件队列（plus 自己取）
        try:
            if _sink is not None:
                _sink(message=message, title=title, duration=ms,
                      icon=icon, corner=corner)
            elif Toast is not None:
                Toast(title, message, duration=ms, icon=icon, corner=corner)
            else:
                _notify_events.emit(message, title, ms, icon, corner)
        except Exception as e:
            # 用 errors=replace 兜底：GBK 控制台下 ✓/✗ 等符号会抛编码异常
            try:
                print(f"[Toast 失败] {title} - {message} | 错误：{e}")
            except Exception:
                print("[Toast 失败]（消息含无法在控制台显示的字符）")


Notifier = _Notifier()