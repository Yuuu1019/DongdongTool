"""清理 PyInstaller onefile 留下的历史解包目录。

为什么需要
----------
onefile 的 exe 每次启动都会把内容解到 `%TEMP%\\\\_MEIxxxxxx`（本程序约 110MB），
正常退出时 bootloader 会删掉。但下面几种情况删不掉，目录就永久留下：

  · 任务管理器结束进程 / `Stop-Process -Force`（开发期冒烟测试最常见）
  · 程序崩溃、蓝屏、强制关机
  · 杀软临时锁住目录里的 DLL 句柄

实测这台机器上积了 54 份、约 6GB，其中 30 多份就是打包冒烟测试强杀造成的。
这里在每次启动后（后台线程、延迟 3 秒）扫一遍，把**确定不是当前进程在用**的
旧目录删掉。

安全边界（宁可少删，不可误删）
------------------------------
1. 只处理 `%TEMP%` 下以 `_MEI` 开头的目录；
2. 跳过当前进程的 `sys._MEIPASS`；
3. 目录里必须能找到本程序的标记文件（core/appinfo.py 或 res/dongdong.ico），
   别的软件的 `_MEI` 一律不碰；
4. 只删最后修改时间超过 6 小时的 —— 同时开着的第二个实例、或刚解包的目录
   都还在这个窗口内；
5. 删除失败（句柄被占）直接跳过，不重试、不报错，只记录。
"""

import os
import shutil
import sys
import tempfile
import threading
import time

from core.logger import Logger

#: 目录里出现这些文件之一，才认定是「咚咚游戏助手」的解包
_MARKERS = (
    os.path.join("core", "appinfo.py"),
    os.path.join("core", "appinfo.pyc"),
    os.path.join("res", "dongdong.ico"),
)

#: 低于这个年龄的目录不删（可能是并行实例还在用）
MIN_AGE_SEC = 6 * 3600

_PREFIX = "_MEI"


def _looks_like_ours(path):
    return any(os.path.isfile(os.path.join(path, m)) for m in _MARKERS)


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def cleanup_stale(keep=None, base_dir=None, min_age=MIN_AGE_SEC, now=None):
    """删除历史解包目录。

    参数都可注入，便于单测：keep 是当前实例的 _MEIPASS，base_dir 是扫描根。
    返回 (删除个数, 释放字节数)。
    """
    if base_dir is None:
        base_dir = tempfile.gettempdir()
    if keep is None:
        keep = getattr(sys, "_MEIPASS", None)
    if now is None:
        now = time.time()

    keep_norm = os.path.normcase(os.path.abspath(keep)) if keep else None
    removed = 0
    freed = 0
    seen = 0        # 扫到的 _MEI 目录总数
    in_use = 0      # 当前进程自己的那份
    too_new = 0     # 还在保护期内（可能是并行实例）
    foreign = 0     # 没有本程序标记，别人的解包

    try:
        entries = list(os.scandir(base_dir))
    except OSError as e:
        Logger.warn(f"清理解包残留：无法扫描 {base_dir}：{e}")
        return 0, 0

    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.startswith(_PREFIX):
                continue
            path = entry.path
            seen += 1
            if keep_norm and os.path.normcase(os.path.abspath(path)) == keep_norm:
                in_use += 1
                continue                       # 当前进程正在用
            if not _looks_like_ours(path):
                foreign += 1
                continue                       # 不是本程序的解包
            if now - entry.stat().st_mtime < min_age:
                too_new += 1
                continue                       # 太新，可能是别的实例
            size = _dir_size(path)
            shutil.rmtree(path, ignore_errors=True)
            if os.path.isdir(path):
                continue                       # 没删掉（句柄被占），下次再说
            removed += 1
            freed += size
        except Exception as e:                 # noqa: BLE001 - 单个目录失败不影响其它
            Logger.warn(f"清理解包残留：跳过 {entry.name}：{e}")
            continue

    # ★ 每次都要留一行结果：只在「删了东西」时打日志的话，用户看不到这行
    #   会以为清理根本没跑（实测就踩过这个误会）。
    detail = (f"共 {seen} 个：当前实例 {in_use}，过新 {too_new}，"
              f"非本程序 {foreign}")
    if removed:
        Logger.info(
            f"解包目录检查：清理 {removed} 个，释放约 {freed / 1024 / 1024:.0f} MB"
            f"（{detail}）")
    else:
        Logger.info(f"解包目录检查：无需清理（{detail}）")
    return removed, freed


def schedule_cleanup(delay=3.0):
    """在后台线程里跑一次清理，不拖慢启动。"""
    if not getattr(sys, "frozen", False):
        return None                            # 源码运行没有 _MEI，不用扫
    thread = threading.Thread(
        target=cleanup_stale, name="temp-cleanup", daemon=True)
    timer = threading.Timer(delay, thread.start)
    timer.daemon = True
    timer.start()
    return timer
