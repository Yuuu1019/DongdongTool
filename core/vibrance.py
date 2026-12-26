"""数字震动（NVIDIA Digital Vibrance）——走 NVAPI DVC（Ex 通道）。

接口（实测 nvidia 581.08 / nvapi64.dll 32.0.15.8108 / GTX 750）：
    0x0150E828  NvAPI_Initialize
    0x9ABDD40D  NvAPI_EnumNvidiaDisplayHandle (thisEnum:u32, *hDisplay) → -7 结束
    0x0E45002D  NvAPI_GetDVCInfoEx  (hDisplay, outputId:u32, *NV_DISPLAY_DVC_INFO_EX)  ← 新 ID
    0x0E1C2183  NvAPI_GetDVCInfoEx  （旧 ID，部分驱动仍是它）
    0x4A82C2B1  NvAPI_SetDVCLevelEx (hDisplay, outputId:u32, *NV_DISPLAY_DVC_INFO_EX)  ← 新 ID
    0x4A82C58E  NvAPI_SetDVCLevelEx （旧 ID）

结构 NV_DISPLAY_DVC_INFO_EX = 5 × NvU32：version / currentLevel / minLevel /
maxLevel / defaultLevel，version 必须是 **0x00010014**，其它值一律 -9。

★ 不要用 NvAPI_GPU_GetDVCInfo(0x4085DE45) 判支持性：那是另一条通道（0..63 标度），
  会读到错的数（本机会读到 9/13 而不是 57）。

双 ID 回退：取到非空指针后**真调一次 rc=0** 才采用，选中的 ID 写进 probe 结果。
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import List, Optional, Tuple

NVAPI_OK = 0
NVAPI_END_ENUMERATION = -7

INIT_ID = 0x0150E828
ENUM_DISPLAY_ID = 0x9ABDD40D

GET_IDS = (0x0E45002D, 0x0E1C2183)      # 新 → 旧
SET_IDS = (0x4A82C2B1, 0x4A82C58E)      # 新 → 旧

DVC_VERSION = 0x00010014                 # 5 字段结构的唯一合法版本
DEFAULT_LEVEL = 50


TEST_BLOCK_MSG = "测试环境禁止真实修改数字振动"


def _real_allowed() -> bool:
    """真机脚本/人工验证显式放行：DONGYU_ALLOW_REAL_VIBRANCE=1。"""
    return os.environ.get("DONGYU_ALLOW_REAL_VIBRANCE") == "1"


def _in_test_proc() -> bool:
    """在 unittest / pytest 进程里为 True。"""
    return ("unittest" in sys.modules) or ("pytest" in sys.modules)


class VibranceError(RuntimeError):
    """无 N 卡 / NVAPI 不可用 / 调用失败。"""


class _DvcInfoEx(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_uint32),
        ("currentLevel", ctypes.c_uint32),
        ("minLevel", ctypes.c_uint32),
        ("maxLevel", ctypes.c_uint32),
        ("defaultLevel", ctypes.c_uint32),
    ]


def _load_nvapi():
    if sys.platform != "win32":
        return None, None, ""
    dll = None
    used = ""
    for name in ("nvapi64.dll", "nvapi.dll"):
        try:
            dll = ctypes.WinDLL(name)
            used = name
            break
        except OSError:
            dll = None
    if dll is None:
        return None, None, ""
    try:
        query = dll.nvapi_QueryInterface
        query.argtypes = [ctypes.c_uint32]
        query.restype = ctypes.c_void_p
    except AttributeError:
        return dll, None, used
    return dll, query, used


def _loaded_path() -> str:
    try:
        import psutil
        for m in psutil.Process().memory_maps():
            if m.path.lower().endswith("nvapi64.dll"):
                return m.path
    except Exception:                          # noqa: BLE001
        pass
    return ""


class Vibrance:
    def __init__(self) -> None:
        self._query = None
        self._get_fn = None
        self._set_fn = None
        self._handles: List[int] = []
        self.get_id = 0
        self.set_id = 0
        self.nvapi_path = ""
        self._supported = False
        self._write_supported = False
        self._range = (0, 100)
        self._default = DEFAULT_LEVEL
        self.last_error = ""
        self._snapshot: Optional[dict] = None
        if os.environ.get("DONGYU_DISABLE_VIBRANCE") == "1":
            self.last_error = "已通过 DONGYU_DISABLE_VIBRANCE=1 禁用"
            return
        # ★ 测试进程默认不碰真 NVAPI：整套测试会因此变快，也不会改用户显示
        if _in_test_proc() and not _real_allowed():
            self.last_error = TEST_BLOCK_MSG
            return
        self._detect()

    # ── 探测 ────────────────────────────────────────────────────────────
    def _detect(self) -> None:
        dll, query, _mod = _load_nvapi()
        if dll is None:
            self.last_error = "未找到 nvapi64.dll（非 NVIDIA 环境）"
            return
        if query is None:
            self.last_error = "nvapi64.dll 没有 nvapi_QueryInterface"
            return

        init_ptr = query(INIT_ID)
        if not init_ptr:
            self.last_error = "拿不到 NvAPI_Initialize"
            return
        init = (ctypes.WINFUNCTYPE(ctypes.c_int)(init_ptr)
                if isinstance(init_ptr, int) else init_ptr)
        try:
            rc = init()
        except Exception as e:                 # noqa: BLE001
            self.last_error = f"NvAPI_Initialize 调用失败：{type(e).__name__}: {e}"
            return
        if rc != NVAPI_OK:
            self.last_error = f"NvAPI_Initialize 返回 {rc}"
            return

        self._query = query
        self.nvapi_path = _loaded_path()

        handles = self._enum_displays(query)
        if not handles:
            self.last_error = "未枚举到显示句柄"
            return
        self._handles = handles

        get_fn, get_id, probe_info, get_rc = self._select_get(query, handles[0])
        if get_fn is None:
            self.last_error = f"GetDVCInfoEx 全部失败（rc={get_rc}）"
            return
        self._get_fn, self.get_id = get_fn, get_id
        self._range = (int(probe_info.minLevel), int(probe_info.maxLevel))
        if self._range[1] <= self._range[0]:
            self._range = (0, 100)
        self._default = int(probe_info.defaultLevel) or DEFAULT_LEVEL

        set_fn, set_id = self._select_set(query)
        self._set_fn, self.set_id = set_fn, set_id
        self._write_supported = set_fn is not None

        self._supported = True
        self.last_error = (
            f"get_id=0x{get_id:08X} set_id="
            f"{('0x%08X' % set_id) if set_id else '无'}"
            f"；handle {len(self._handles)} 个；current={probe_info.currentLevel} "
            f"min={self._range[0]} max={self._range[1]} default={probe_info.defaultLevel}")

    @staticmethod
    def _fn(query, fid, *argtypes):
        ptr = query(fid)
        if not ptr:
            return None
        return ctypes.WINFUNCTYPE(ctypes.c_int, *argtypes)(ptr)

    @staticmethod
    def _enum_displays(query) -> List[int]:
        enum = Vibrance._fn(query, ENUM_DISPLAY_ID, ctypes.c_uint32,
                            ctypes.POINTER(ctypes.c_void_p))
        if enum is None:
            return []
        out: List[int] = []
        for i in range(64):
            h = ctypes.c_void_p(0)
            rc = enum(i, ctypes.byref(h))
            if rc == NVAPI_END_ENUMERATION or rc != NVAPI_OK or not h.value:
                break
            out.append(int(h.value))
        return out

    def _select_get(self, query, handle):
        last_rc = None
        for gid in GET_IDS:
            fn = self._fn(query, gid, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(_DvcInfoEx))
            if fn is None:
                continue
            info = _DvcInfoEx()
            info.version = DVC_VERSION
            rc = fn(handle, 0, ctypes.byref(info))
            if rc == NVAPI_OK:
                return fn, gid, info, 0
            last_rc = rc
        return None, 0, None, (last_rc if last_rc is not None else -999)

    def _select_set(self, query):
        for sid in SET_IDS:
            fn = self._fn(query, sid, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(_DvcInfoEx))
            if fn is not None:
                return fn, sid
        return None, 0

    # ── 读写 ────────────────────────────────────────────────────────────
    @property
    def supported(self) -> bool:
        return self._supported

    @property
    def write_supported(self) -> bool:
        return self._write_supported

    @property
    def display_handles(self) -> List[int]:
        return list(self._handles)

    @property
    def scale_range(self) -> tuple:
        return tuple(self._range)

    @property
    def default_level(self) -> int:
        return self._default

    def _require(self) -> None:
        if not self._supported:
            raise VibranceError(self.last_error or "数字震动不可用（无 NVIDIA GPU）")

    def _read(self, handle: int) -> _DvcInfoEx:
        info = _DvcInfoEx()
        info.version = DVC_VERSION
        rc = self._get_fn(handle, 0, ctypes.byref(info))
        if rc != NVAPI_OK:
            raise VibranceError(f"GetDVCInfoEx 失败，rc={rc}，handle=0x{handle:X}")
        return info

    def _clamp(self, level: int) -> int:
        lo, hi = self._range
        return max(lo, min(hi, int(level)))

    def get_level(self, handle: Optional[int] = None) -> int:
        self._require()
        return int(self._read(self._handles[0] if handle is None else handle).currentLevel)

    def get_all_levels(self) -> dict:
        self._require()
        return {h: int(self._read(h).currentLevel) for h in self._handles}

    def _write_one(self, handle: int, level: int) -> int:
        # 只有真的加载到 nvapi64.dll 的实例才拦；全 mock 的实例照常跑
        if self.nvapi_path and _in_test_proc() and not _real_allowed():
            raise RuntimeError(TEST_BLOCK_MSG)
        if self._set_fn is None:
            raise VibranceError("写接口不可用（write_supported=False）")
        info = _DvcInfoEx()
        info.version = DVC_VERSION
        info.currentLevel = level
        rc = self._set_fn(handle, 0, ctypes.byref(info))
        if rc != NVAPI_OK:
            raise VibranceError(f"SetDVCLevelEx 失败，rc={rc}，handle=0x{handle:X}")
        back = self._read(handle).currentLevel
        if int(back) != int(level):
            raise VibranceError(
                f"写后复读不一致：期望 {level}，实际 {back}，handle=0x{handle:X}")
        return 0

    def set_level(self, level: int) -> dict:
        """所有显示句柄各写一次，写后逐个复读；任一句柄失败即抛错。"""
        self._require()
        if not self._write_supported:
            raise VibranceError("写接口不可用（write_supported=False）")
        value = self._clamp(level)
        results = {}
        for h in self._handles:
            results[h] = self._write_one(h, value)
        return {"ok": True, "level": value, "results": results}

    def set_default(self) -> dict:
        return self.set_level(self._default)

    def snapshot(self) -> dict:
        self._require()
        levels = self.get_all_levels()
        self._snapshot = {"levels": levels}
        return {"levels": dict(levels)}

    def restore(self) -> bool:
        self._require()
        if not self._snapshot:
            return False
        results = {}
        for h, lv in self._snapshot["levels"].items():
            results[h] = self._write_one(int(h), self._clamp(int(lv)))
        return all(rc == 0 for rc in results.values())


def probe():
    """能力检测，返回 UI 需要的全部字段。"""
    try:
        v = Vibrance()
    except Exception as e:                     # noqa: BLE001
        return {"supported": False, "write_supported": False, "level": None,
                "min": None, "max": None, "default": None, "handles": [],
                "nvapi_path": "", "get_id": 0, "set_id": 0,
                "error": f"{type(e).__name__}: {e}"}
    out = {
        "supported": v.supported,
        "write_supported": v.write_supported,
        "level": None,
        "min": v.scale_range[0] if v.supported else None,
        "max": v.scale_range[1] if v.supported else None,
        "default": v.default_level if v.supported else None,
        "handles": v.display_handles,
        "nvapi_path": v.nvapi_path,
        "get_id": v.get_id,
        "set_id": v.set_id,
        "error": v.last_error,
    }
    if v.supported:
        try:
            out["level"] = v.get_level()
        except VibranceError as e:
            out["error"] = str(e)
    return out
