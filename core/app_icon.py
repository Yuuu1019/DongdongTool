"""应用图标与 Windows 任务栏身份（AppUserModelID）统一处理。

目标：
- 让 `python main.py` 启动时，Windows 任务栏显示「咚咚游戏助手」自己的图标，
  而不是 python.exe 的默认图标。
- 主窗口、QApplication、系统托盘统一使用同一份图标资源。

正式图标文件：<项目根>/res/dongdong.ico（多分辨率 ICO，几何 D 标记）。
若该文件缺失，会直接用 `core.brand` 程序化绘制同一枚 D 标记兜底。
"""

import os
import sys

from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor
from PySide6.QtCore import Qt, QRectF

from core.logger import Logger

ICON_FILENAME = "dongdong.ico"
# 稳定的、专属于 DongyuTool 的 Windows 应用身份。
# 只要不变更它，任务栏分组与图标缓存就能保持稳定。
APP_USER_MODEL_ID = "DongyuTool.GameAssistant"


def project_root():
    """项目根目录（main.py 所在目录），不依赖当前终端工作目录。"""
    # app_icon.py 位于 core/ 下，根目录为上一级
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def formal_icon_path():
    """正式图标应放置的完整路径。"""
    return os.path.join(project_root(), "res", ICON_FILENAME)


def _procedural_brand_icon():
    """内置品牌图标（几何 D）：正式 ICO 缺失时兜底，和侧栏 logo 同源。"""
    from core.brand import build_icon
    return build_icon()


def load_app_icon():
    """加载应用图标（始终返回非空 QIcon）。

    优先使用正式 ICO；缺失或加载失败时回退到内置品牌图标。
    """
    path = formal_icon_path()
    if os.path.exists(path):
        icon = QIcon(path)
        if not icon.isNull():
            return icon
        Logger.error(
            f"图标文件存在但 QIcon 加载失败（可能已损坏）：{path}\n"
            f"  已改用内置品牌图标（几何 D）。"
        )
    else:
        Logger.warn(
            f"未找到正式应用图标：{path}\n"
            f"  任务栏/托盘当前使用内置品牌图标（几何 D）。\n"
            f"  把多分辨率 ICO 放到该路径即可替换。"
        )
    return _procedural_brand_icon()


def set_app_user_model_id():
    """在创建 QApplication 之前调用，设置稳定的 Windows 应用身份。

    这样 `python main.py` 启动的窗口不会被 Windows 归入 python.exe 的分组，
    任务栏才会使用本程序自己的图标，而不是 Python 默认图标。

    仅 Windows 平台执行；任何失败都不影响程序启动。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [
            ctypes.c_wchar_p
        ]
        hr = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APP_USER_MODEL_ID
        )
        if hr != 0:
            Logger.warn(
                f"设置 AppUserModelID 返回非零结果（0x{hr & 0xFFFFFFFF:08X}），"
                f"任务栏图标可能仍受 Python 影响"
            )
    except Exception as e:  # noqa: BLE001
        Logger.warn(f"设置 AppUserModelID 失败（已忽略，不影响启动）：{e}")
