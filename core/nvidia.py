"""
NVIDIA 显卡信息检测（通用能力，供各模块复用）
"""

import subprocess
import winreg

from core import proc_text


def is_nvidia_name(gpu_name: str) -> bool:
    """根据显卡名称判断是否为 NVIDIA 显卡（纯函数，可测试）"""
    upper = (gpu_name or "").upper()
    return any(k in upper for k in ("NVIDIA", "GEFORCE", "RTX", "GTX"))


def get_gpu_info():
    """返回 (显卡名, 驱动版本)，检测失败返回空字符串"""
    name = ""
    driver = ""

    try:
        rc, stdout, stderr = proc_text.run_text(
            ["nvidia-smi", "--query-gpu=name,driver_version",
             "--format=csv,noheader"],
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        if rc == 0 and stdout.strip():
            line = stdout.strip().split("\n")[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                name = parts[0]
                driver = parts[1]
    except Exception:
        pass

    if not name:
        try:
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Class"
                r"\{4d36e968-e325-11ce-bfc1-08002be10318}\0000"
            )
            try:
                name, _ = winreg.QueryValueEx(key, "DriverDesc")
            except Exception:
                pass
            try:
                driver, _ = winreg.QueryValueEx(key, "DriverVersion")
            except Exception:
                pass
            winreg.CloseKey(key)
        except Exception:
            pass

    return name, driver


def is_nvidia_gpu():
    name, _ = get_gpu_info()
    return is_nvidia_name(name)
