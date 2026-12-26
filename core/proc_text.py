"""
控制台命令输出的解码（与系统语言/代码页无关）

为什么需要它
------------
Python 3.14 起默认开启 UTF-8 模式（PEP 686），`subprocess.run(text=True)`
会用 UTF-8 解码子进程输出。而 Windows 自带工具（powercfg / netsh / dism /
wmic）按**控制台代码页**输出，简体中文系统是 GBK（cp936）。

结果：解码在 subprocess 的读取线程里抛 UnicodeDecodeError，异常被吞掉，
`stdout` 直接变成 `None`。表面现象是「命令成功返回 0，但没有任何输出」，
上游只能看到空列表——本项目的「电源计划」下拉曾因此整列为空。

做法
----
统一按字节捕获，再按「先 UTF-8，再本机 ANSI 代码页，最后替换非法字节」
的顺序解码。任何一步失败都不会抛异常，也不会把结果变成 None。
"""

import locale
import subprocess


def decode_console(raw):
    """把控制台原始字节解成 str；空输入返回空字符串，绝不返回 None。"""
    if not raw:
        return ""
    if isinstance(raw, str):        # 已经是文本（测试或上层已解码）
        return raw
    candidates = ["utf-8-sig"]
    try:
        preferred = locale.getpreferredencoding(False)
        if preferred:
            candidates.append(preferred)
    except Exception:               # noqa: BLE001 - 取不到区域设置不影响主流程
        pass
    candidates.extend(["mbcs", "cp936", "utf-16"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def run_text(args, timeout=15, creationflags=0):
    """执行命令并返回 (returncode, stdout_text, stderr_text)。

    stdout/stderr 永远是可用的字符串（解码失败也不为 None），
    returncode 异常时返回 -1，调用方据此区分「命令失败」与「没输出」。
    """
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=timeout,
            creationflags=creationflags,
        )
        return (
            result.returncode,
            decode_console(getattr(result, "stdout", b"")),
            decode_console(getattr(result, "stderr", b"")),
        )
    except Exception as e:          # noqa: BLE001 - 超时/找不到程序都算失败
        return -1, "", str(e)
