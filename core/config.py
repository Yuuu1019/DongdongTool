"""
配置管理：读写 config.json
- 版本号 + 深合并默认值：老配置缺字段也能正常启动
- 原子写入：先写临时文件再替换，避免写一半崩溃导致配置全丢
- 损坏文件自动备份：不静默丢弃用户数据
"""

import os
import json
import sys
from pathlib import Path
from datetime import datetime

CONFIG_VERSION = 1

# ★ 已移除功能（DLSS 板块）的旧配置字段：加载时自动清理
LEGACY_KEYS = (
    "dlss_global_preset", "dlss_indicator_on", "dlss_game_presets",
    "dlss_games", "next_dlss_id", "npi_path",
    # 第 66 轮：ICC 改为直接写显示器关联表，ArgyllCMS dispwin 通路已删除
    "dispwin_path",
)


def _log_config_error(message):
    """配置层错误：优先写日志，日志不可用退回 stdout，绝不抛。"""
    try:
        from core.logger import Logger
        Logger.error(message)
    except Exception:                                  # noqa: BLE001
        try:
            print(message)
        except Exception:                              # noqa: BLE001
            pass


def _deep_merge(base: dict, override: dict) -> dict:
    """把 override 合并进 base（嵌套 dict 递归合并）"""
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def resolve_data_dir():
    """应用数据目录（配置 / 日志 / ICC 清单 / 快照都放这里）。

    ★ 第 67 轮：默认放 `%APPDATA%\\DongyuTool`，不再往 exe 旁边扔文件。
    之前是「exe 目录可写就用 exe 目录」，结果用户双击一次桌面上的 exe，
    旁边立刻多出 `logs\\`、`config.json`、`icc_library.json` 三样东西。

    便携模式仍然保留：如果 exe 旁边**已经有** config.json（用户自己放的，
    或从别处拷过来的），就认定这是便携用法，继续就地读写，配置跟着文件夹走。
    """
    exe_dir = None
    try:
        if getattr(sys, "frozen", False):
            exe_dir = Path(os.path.abspath(sys.executable)).parent
        else:
            exe_dir = Path(os.path.dirname(os.path.abspath(__file__))).parent
    except Exception:                              # noqa: BLE001
        exe_dir = None

    if exe_dir is not None:
        try:
            if (exe_dir / "config.json").is_file() and os.access(exe_dir, os.W_OK):
                return exe_dir
        except Exception:                          # noqa: BLE001
            pass

    appdata = Path(os.environ.get("APPDATA") or Path.home())
    d = appdata / "DongyuTool"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:                              # noqa: BLE001 - 建不出来让调用方报错
        pass
    return d


class Config:
    _data = {}
    _path = ""
    # 是否已经完成过一次初始化（ensure_init 用它避免重复加载把内存改动冲掉）
    _inited = False

    @classmethod
    def init(cls, path_override=None):
        """初始化配置。path_override 仅用于测试。"""
        if path_override is not None:
            cls._path = Path(path_override)
        else:
            cls._path = resolve_data_dir() / "config.json"

        cls._data = cls._defaults()
        cls._inited = True
        if cls._path.exists():
            cls._load()

    @classmethod
    def ensure_init(cls):
        """确保配置已初始化（幂等，且不会覆盖已加载/已修改的内存数据）。"""
        if not cls._inited:
            cls.init()

    @classmethod
    def _load(cls):
        try:
            with open(cls._path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError("配置根节点不是对象")
            _deep_merge(cls._data, loaded)
            cls._data["config_version"] = CONFIG_VERSION
            cls._strip_legacy()
        except Exception as e:
            # 配置损坏：先备份原文件，保留用户数据，再用默认值
            print(f"配置加载失败：{e}（已备份损坏文件）")
            cls._backup_corrupt()

    @classmethod
    def _strip_legacy(cls):
        """清理已废弃功能留下的旧字段"""
        for key in LEGACY_KEYS:
            cls._data.pop(key, None)
        for p in cls._data.get("profiles", []):
            if isinstance(p, dict):
                p.pop("npi_profile_name", None)

    @classmethod
    def _backup_corrupt(cls):
        try:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = cls._path.with_name(
                f"{cls._path.stem}.json.corrupt-{ts}"
            )
            os.replace(cls._path, backup)
            print(f"损坏的配置文件已备份为：{backup}")
        except Exception as e:
            print(f"备份损坏配置失败：{e}")

    @classmethod
    def _defaults(cls):
        return {
            "config_version": CONFIG_VERSION,
            "theme": "T7",
            "glass_level": "standard",
            "profiles": [],
            "next_profile_id": 1,
            "current_profile_id": None,
            "icc_profile": "",
            "notify_each_action": True,
            "notify_on_complete": True,
            "check_interval": 3,
        }

    @classmethod
    def get(cls, key, default=None):
        return cls._data.get(key, default)

    @classmethod
    def config_dir(cls):
        """配置文件所在目录（恢复状态等文件放同一目录）"""
        return cls._path.parent if cls._path else None

    @classmethod
    def config_path(cls):
        """配置文件完整路径（导入前备份要用它）"""
        return str(cls._path) if cls._path else ""

    @classmethod
    def set(cls, key, value):
        cls._data[key] = value

    @classmethod
    def save(cls):
        """保存配置；成功返回 True，失败返回 False 并记日志。

        ★ 第 70 轮：原来失败只 print，GUI（--windowed）里根本看不见，
        用户以为存上了、重启后配置全丢。现在失败一律进日志，调用方可以据此提示。
        """
        if not cls._path:
            _log_config_error("配置路径未初始化，跳过保存")
            return False
        try:
            # 原子写入：先写同目录临时文件，再一次性替换
            tmp_path = cls._path.with_name(cls._path.name + ".tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cls._data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, cls._path)
            return True
        except Exception as e:
            _log_config_error(f"配置保存失败（{cls._path}）：{e}")
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            return False
