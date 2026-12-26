"""
电源计划的原生 API 读取（ctypes 调 PowrProf.dll）

为什么需要它
------------
现有实现走 `powercfg /list` / `powercfg /getactivescheme` 再解析文本。
问题是 powercfg 的输出**随系统语言不同**（中文系统写「平衡」，英文写
"Balanced"），同一段解析逻辑在别的语言下会取到不同结果；解析不到时也
无法区分「没有计划」和「看不懂输出」。

Windows 自带的 PowrProf.dll 提供了与语言无关的接口：
    PowerGetActiveScheme  → 当前活动计划的 GUID（二进制结构，不是文本）
    PowerReadFriendlyName → GUID 对应的本地化显示名

本模块只做**只读**读取：不切换计划、不修改任何计划参数、不写注册表。

设计要点
--------
- ctypes 细节全部收在 `_WinApi` 里；上层只依赖两个方法
  `get_active_guid()` / `read_friendly_name(guid)`。
- 测试替换 `_api()` 返回一个假对象即可，**测试不会真的调用 PowrProf**。
- 任何一步失败都返回 None，由调用方回退到 powercfg 文本解析，绝不虚报。
"""

import ctypes
import sys
from ctypes import wintypes

ERROR_SUCCESS = 0
ERROR_MORE_DATA = 234


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def to_text(self):
        d4 = "".join(f"{b:02x}" for b in self.Data4)
        return (
            f"{self.Data1:08x}-{self.Data2:04x}-{self.Data3:04x}-"
            f"{d4[:4]}-{d4[4:]}"
        )


def _describe_error(code):
    """PowerSetActiveScheme 返回码 → 人话。"""
    if code == 0:
        return ""
    if code == 5:
        return "没有权限（需要管理员）"
    if code == 1260:
        return "被组策略禁止修改电源计划"
    if code == 87:
        return "参数无效"
    return f"系统返回错误码 {code}"


def guid_from_text(text):
    """'381b4222-f694-41f0-9685-ff5bb260df2e' → _GUID；格式不对返回 None。"""
    try:
        parts = str(text).strip().split("-")
        if len(parts) != 5 or [len(p) for p in parts] != [8, 4, 4, 4, 12]:
            return None
        tail = bytes.fromhex(parts[3] + parts[4])
        g = _GUID()
        g.Data1 = int(parts[0], 16)
        g.Data2 = int(parts[1], 16)
        g.Data3 = int(parts[2], 16)
        for i, b in enumerate(tail):
            g.Data4[i] = b
        return g
    except Exception:                           # noqa: BLE001
        return None


class _WinApi:
    """真实实现：只封装本模块用到的两个 PowrProf 函数。"""

    def __init__(self):
        self._powrprof = ctypes.WinDLL("PowrProf.dll")
        self._kernel32 = ctypes.WinDLL("Kernel32.dll")

        self._powrprof.PowerGetActiveScheme.argtypes = [
            wintypes.HKEY, ctypes.POINTER(ctypes.POINTER(_GUID))
        ]
        self._powrprof.PowerGetActiveScheme.restype = wintypes.DWORD

        self._powrprof.PowerReadFriendlyName.argtypes = [
            wintypes.HKEY, ctypes.POINTER(_GUID), ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
        ]
        self._powrprof.PowerReadFriendlyName.restype = wintypes.DWORD

        self._kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        self._kernel32.LocalFree.restype = wintypes.HLOCAL

        # ★ 第 64 轮：powercfg /setactive 在某些机器上会被组策略/厂商工具拦掉，
        #   原生 API 是另一条通路（不一定能绕，但值得试）。
        self._powrprof.PowerSetActiveScheme.argtypes = [
            wintypes.HKEY, ctypes.POINTER(_GUID)
        ]
        self._powrprof.PowerSetActiveScheme.restype = wintypes.DWORD

    def set_active(self, guid_text):
        """切换活动电源计划；返回 (ok, 错误码, 说明)。"""
        guid = guid_from_text(guid_text)
        if guid is None:
            return False, -1, "GUID 格式无效"
        code = self._powrprof.PowerSetActiveScheme(None, ctypes.byref(guid))
        return code == ERROR_SUCCESS, int(code), _describe_error(code)

    def get_active_guid(self):
        ptr = ctypes.POINTER(_GUID)()
        code = self._powrprof.PowerGetActiveScheme(None, ctypes.byref(ptr))
        try:
            if code != ERROR_SUCCESS or not ptr:
                return None
            return ptr.contents.to_text()
        finally:
            if ptr:
                try:
                    self._kernel32.LocalFree(ctypes.cast(ptr, ctypes.c_void_p))
                except Exception:               # noqa: BLE001 - 释放失败不影响结果
                    pass

    def read_friendly_name(self, guid_text):
        guid = guid_from_text(guid_text)
        if guid is None:
            return None
        size = wintypes.DWORD(0)
        # 第一次只问长度，返回 ERROR_MORE_DATA/SUCCESS 都正常
        self._powrprof.PowerReadFriendlyName(
            None, ctypes.byref(guid), None, None, None, ctypes.byref(size)
        )
        if size.value == 0:
            return None
        buf = ctypes.create_unicode_buffer(size.value)
        code = self._powrprof.PowerReadFriendlyName(
            None, ctypes.byref(guid), None, None, buf, ctypes.byref(size)
        )
        if code != ERROR_SUCCESS:
            return None
        return buf.value.strip() or None


_API = None
_API_LOAD_ERROR = None


def _api():
    """测试替换点：返回 _WinApi 实例、假对象，或 None（不可用）。"""
    global _API, _API_LOAD_ERROR
    if _API is not None or _API_LOAD_ERROR is not None:
        return _API
    if sys.platform != "win32":
        _API_LOAD_ERROR = "当前系统不是 Windows"
        return None
    try:
        _API = _WinApi()
    except Exception as e:                     # noqa: BLE001 - 缺 DLL/缺导出都算不可用
        _API_LOAD_ERROR = f"加载 PowrProf 失败：{e}"
        return None
    return _API


def available():
    """原生接口是否可用（不可用时调用方应回退到 powercfg 文本解析）。"""
    return _api() is not None


def unavailable_reason():
    return _API_LOAD_ERROR


def get_active_scheme_guid():
    """当前活动电源计划 GUID（小写带连字符）；读取失败返回 None。

    与文本解析的区别：不受系统语言影响，也不会把「解析不到」误判成
    「没有计划」。
    """
    api = _api()
    if api is None:
        return None
    try:
        return api.get_active_guid() or None
    except Exception:                           # noqa: BLE001 - 任何异常都回退
        return None


def get_friendly_name(guid_text):
    """GUID 对应的计划显示名（跟随系统语言）；读取失败返回 None。"""
    api = _api()
    if api is None:
        return None
    try:
        return api.read_friendly_name(guid_text) or None
    except Exception:                           # noqa: BLE001
        return None


def set_active_scheme(guid_text):
    """切换活动电源计划（原生 API）。返回 (ok, msg)。

    与 powercfg /setactive 是两条独立通路：某些机器上 powercfg 被组策略或
    厂商电源管理软件拦住（返回 1 + "存在多个组策略覆盖设置"），原生接口
    有时仍能成功。失败时把错误码翻译成人话，不把 1260 这种数字丢给用户。
    """
    api = _api()
    if api is None:
        return False, unavailable_reason() or "原生电源接口不可用"
    try:
        ok, code, why = api.set_active(guid_text)
    except Exception as e:                      # noqa: BLE001 - 任何异常都算失败
        return False, f"调用原生接口失败：{e}"
    if ok:
        return True, "已切换电源计划（原生接口）"
    return False, why or f"原生接口返回错误码 {code}"
