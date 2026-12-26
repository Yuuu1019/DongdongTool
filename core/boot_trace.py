"""启动阶段计时（只写日志，不改行为）。

用法：
    from core import boot_trace as bt
    bt.mark("模块开始")
    ...
    bt.dump()          # Logger 就绪后把攒下的全部打出来
    bt.mark("xxx")     # 之后每次还会立即尝试写日志
"""

import time

_T0 = time.perf_counter()
_marks = []
_emitted = 0
_enabled = True


def disable():
    """跑分/基准时可以关掉，避免日志本身影响数字。"""
    global _enabled
    _enabled = False


def mark(label):
    if not _enabled:
        return
    _marks.append((label, round((time.perf_counter() - _T0) * 1000, 1)))
    if _emitted:                       # 已经 dump 过 → 实时写
        _flush()


def _flush():
    global _emitted
    try:
        from core.logger import Logger
    except Exception:                  # noqa: BLE001
        return
    for label, ms in _marks[_emitted:]:
        try:
            Logger.info(f"[boot] {label}: {ms} ms")
        except Exception:              # noqa: BLE001
            return
    _emitted = len(_marks)


def dump():
    _flush()


def marks():
    return list(_marks)


def since_start_ms():
    return round((time.perf_counter() - _T0) * 1000, 1)
