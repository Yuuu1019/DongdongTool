"""结果反馈轻提示（toast）便捷封装。

替代「只需点确定」的结果反馈类弹窗：操作成功 / 失败 / 完成反馈，
用程序内轻提示（ui.toast.Toast），几秒后自动渐隐，不打断操作流。
默认居中到当前板块页面，因为这类反馈都由用户在该页面上的点击触发。

后台事件（监控触发、动作执行、最小化到托盘）不属于这一类，
走 core.notifier.Notifier，默认固定屏幕右下角。

★ 显示时长按文字量自适应（第 90 轮）：原来固定 4~6 秒，动作结果一多行
  根本读不完。现在「基础时长 + 按字数加时」，上限 15 秒；调用方显式传
  duration 时仍以传入值为准，不覆盖。

危险操作（删除前确认、退出确认、恢复确认、Yes/No 选择、skip/stop 选择）
仍用 QMessageBox 模态对话框，不在这里处理。
"""

from PySide6.QtWidgets import QApplication

from ui.toast import Toast

#: 阅读速度：中文按 8 字/秒估算，留 1.5 秒反应时间
_CHARS_PER_SECOND = 8
_REACTION_MS = 1500
_MAX_MS = 15000


def read_time(message, base=6000, cap=_MAX_MS):
    """按文字量算一个「够读完」的显示时长（毫秒）。

    空消息直接用 base；短消息不会低于 base；超长消息封顶 cap。
    """
    text = (message or "").strip()
    if not text:
        return base
    need = int(len(text) / _CHARS_PER_SECOND * 1000) + _REACTION_MS
    return max(base, min(need, cap))


def _app_alive():
    return QApplication.instance() is not None


def notify_info(title, message, duration=None, corner=False):
    """成功 / 中性反馈（对应原 QMessageBox.Information）。

    默认居中到当前板块页面；corner=True 则固定屏幕右下角。
    后台事件（监控触发、动作执行、最小化到托盘）请直接用 core.notifier.Notifier，
    它默认就是右下角；这里只管用户在页面上点按钮产生的即时反馈。
    """
    if _app_alive():
        ms = read_time(message, base=6000) if duration is None else duration
        Toast(title, message, duration=ms, icon="✓", corner=corner)


def notify_warn(title, message, duration=None, corner=False):
    """非致命失败 / 警告反馈（对应原 QMessageBox.Warning）。"""
    if _app_alive():
        ms = read_time(message, base=7000) if duration is None else duration
        Toast(title, message, duration=ms, icon="⚠", corner=corner)


def notify_error(title, message, duration=None, corner=False):
    """致命失败反馈（对应原 QMessageBox.Critical）。"""
    if _app_alive():
        ms = read_time(message, base=8000) if duration is None else duration
        Toast(title, message, duration=ms, icon="✕", corner=corner)


# —— 右下角便捷入口（关闭窗口 / 最小化到托盘等场景，保持旧风格，不依赖主窗口几何）——
def notify_corner_info(title, message, duration=None):
    notify_info(title, message, duration=duration, corner=True)


def notify_corner_warn(title, message, duration=None):
    notify_warn(title, message, duration=duration, corner=True)


def notify_corner_error(title, message, duration=None):
    notify_error(title, message, duration=duration, corner=True)
