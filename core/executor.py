"""
动作执行器
"""

import os
import subprocess
import threading
import time
import ctypes

from core.workers import Event, Worker

# ★ 动作逻辑只有一份，见 core/actions.py（导出的独立运行器同样使用它）
from core import actions as core_actions
from core.config import Config
from core.logger import Logger
from core import sys_settings
from core.optimize import clean_memory
from core.snapshot import SnapshotStore
from core import proc_text
from core import icc_library
from core import clipboard_store


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def dry_run_enabled():
    """演练模式：DONGYU_DRY_RUN=1 时，所有会真正写显示设置的动作一律不执行。

    ★ 为什么需要它（真实事故）：自动化测试跑的是真的 ActionExecutor 线程，
      一旦 mock 的生命周期没盖住线程（线程比 with patch 活得久），
      分辨率/ICC/监视器开关就会打到**开发者真实的显示器**上。
      2026-10-17 04:29 就是这么把显示器改成 1920x1080@60Hz 的。
      设了这个环境变量，写显示设置的动作一律跳过并记日志，
      读取、快照、其余动作照旧，流程逻辑仍然完整可测。
    """
    return os.environ.get("DONGYU_DRY_RUN") == "1"


def _dry_run_skip(what):
    Logger.info(f"演练模式（DONGYU_DRY_RUN=1）：跳过真实的{what}写入")
    return True, f"演练模式：已跳过{what}的实际修改（显示器未被改动）"


# ── Win32 函数原型（避免 64 位句柄被截断成 32 位；分辨率/ICC 的
#    原型在 core/sys_settings.py 里声明）──
def _win32_prototypes():
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.SetProcessWorkingSetSizeEx.restype = ctypes.c_int
        kernel32.SetProcessWorkingSetSizeEx.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_ulong
        ]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    except Exception:
        pass


_win32_prototypes()


class ActionExecutor(Worker):
    progress = Event()                     # (text)
    # ★ D3b：结构化事件（UI 按 index 定位行，不靠文案匹配）
    action_start = Event()                 # (index, type, display)
    action_finished = Event()              # (index, type, ok, msg, duration_ms)
    finished_one = Event()                 # (动作名, 成功?, 消息)
    finished_all = Event()                 # ()
    summary_ready = Event()                # (标题, 正文, 失败数, 图标)
    request_exit = Event()                 # 序列结束时请求退出软件（壳决定怎么退）
    decision_required = Event()            # (动作名, 错误信息)

    def __init__(self, actions, silent: bool = False,
                 profile_name: str = "", exit_after_complete: bool = False,
                 parent=None, profile_id: str = None,
                 auto_restore: bool = False, ask_on_failure: bool = True):
        super().__init__(parent)
        self.actions = actions
        self.silent = silent
        self.profile_name = profile_name
        self.exit_after_complete = exit_after_complete
        # ★ 快照归属：record 时记录到该档案名下；退出序列开始时自动恢复
        self.profile_id = profile_id
        self.auto_restore = auto_restore
        self.ask_on_failure = ask_on_failure
        self._running = False
        self._results = []
        # ★ 失败决策：run() 在工作线程等待，UI 线程用 submit_decision() 唤醒
        self._decision = None
        self._decision_event = threading.Event()

    def run(self):
        self._running = True
        aborted = False

        if self.auto_restore and self.profile_id:
            self._do_auto_restore()

        total = len(self.actions)

        Logger.info(f"==== 开始执行「{self.profile_name}」（{total} 个动作） ====")

        for i, action in enumerate(self.actions):
            if not self._running:
                aborted = True
                Logger.warn(f"  用户中止（已完成 {i}/{total}）")
                break

            action_type = action.get("type", "")
            param = action.get("param", "")
            disp_name = self._display_name(action_type)

            self.progress.emit(f"执行中 ({i+1}/{total})：{disp_name}")
            self.action_start.emit(i, action_type, disp_name)

            _t0 = time.perf_counter()
            ok, msg = self._dispatch(action_type, param)
            _dur = round((time.perf_counter() - _t0) * 1000)
            self.action_finished.emit(i, action_type, ok, msg, _dur)
            self._results.append((disp_name, ok, msg))
            self.finished_one.emit(disp_name, ok, msg)

            # ★ 日志
            if ok:
                Logger.info(f"  [{i+1}/{total}] {disp_name}：{msg}")
            else:
                Logger.error(f"  [{i+1}/{total}] {disp_name} 失败：{msg}")
                if self.ask_on_failure and self._ask_failure_decision(disp_name, msg) == "stop":
                    aborted = True
                    break

            for _ in range(3):
                if not self._running:
                    aborted = True
                    break
                time.sleep(0.1)

        self.finished_all.emit()

        if aborted:
            Logger.info(f"==== 「{self.profile_name}」已中止 ====")
        else:
            Logger.info(f"==== 「{self.profile_name}」执行完成 ====")
            # ★ 「完成后退出本软件」：仅监控触发时生效（silent=测试执行不退出）
            if self.exit_after_complete and not self.silent:
                self.request_exit.emit()

        if not self.silent and Config.get("notify_on_complete", True):
            self._emit_summary(aborted)

    def stop(self):
        self._running = False
        self._decision = None
        self._decision_event.set()   # 唤醒正在等待失败决策的线程

    def submit_decision(self, decision: str):
        """UI 线程调用：提交用户在「动作失败」弹窗中的选择
        decision: "skip"=跳过此项继续 / "stop"=中止剩余动作"""
        self._decision = decision
        self._decision_event.set()

    def _ask_failure_decision(self, name, msg):
        """动作失败后暂停，等待用户选择；线程停止或超时轮询到 _running=False 时按「停止」处理"""
        self._decision = None
        self._decision_event.clear()
        self.decision_required.emit(name, msg)
        while self._running:
            if self._decision_event.wait(0.1):
                break
        if self._decision == "skip":
            Logger.info("  用户选择：跳过此项，继续执行后续动作")
        elif self._decision == "stop":
            Logger.info("  用户选择：中止剩余动作")
        return self._decision or "stop"

    def _do_auto_restore(self):
        """退出序列开始前：恢复本档案修改过的系统设置"""
        if dry_run_enabled():
            # ★ 恢复同样会写真实的分辨率/ICC，演练模式下一并跳过；
            #   快照留在磁盘上不动，方便事后查看本该恢复成什么。
            Logger.info(
                f"  演练模式（DONGYU_DRY_RUN=1）：跳过「{self.profile_name}」"
                f"的系统设置恢复（快照保留）"
            )
            return

        Logger.info(f"  —— 开始自动恢复「{self.profile_name}」的系统设置 ——")
        restored = SnapshotStore.restore_for_profile(self.profile_id)
        for name, ok, msg in restored:
            self._results.append((name, ok, msg))
            self.finished_one.emit(name, ok, msg)
            if ok:
                Logger.info(f"  [恢复] {name}：{msg}")
            else:
                Logger.error(f"  [恢复] {name} 失败：{msg}")
        if not restored:
            Logger.info("  （没有需要恢复的设置）")

    def _emit_summary(self, aborted):
        if not self._results:
            return

        total = len(self._results)
        ok_count = sum(1 for _, ok, _ in self._results if ok)
        fail_count = total - ok_count

        lines = []
        for name, ok, msg in self._results:
            mark = "✓" if ok else "✗"
            short_msg = msg if len(msg) <= 40 else msg[:37] + "..."
            lines.append(f"{mark}  {name}  ·  {short_msg}")

        if aborted:
            lines.append("")
            lines.append(f"⚠ 用户中止（已完成 {total} 项）")

        lines.append("")
        lines.append(f"共 {total} 项 · {ok_count} 成功 · {fail_count} 失败")

        body = "\n".join(lines)

        if aborted:
            title = f"已中止 · {self.profile_name}" if self.profile_name else "已中止"
            icon = "⚠"
        elif fail_count == 0:
            title = f"执行完成 · {self.profile_name}" if self.profile_name else "执行完成"
            icon = "✓"
        else:
            title = (f"执行完成（{fail_count} 项失败）· {self.profile_name}"
                     if self.profile_name else f"执行完成（{fail_count} 项失败）")
            icon = "⚠"

        # ★ 第 91 轮：小提示（单个动作）加长，总结大弹窗反而收一点 ——
        #   大弹窗内容多但用户通常只扫一眼，小提示更需要看清。
        try:
            from core.notifier import estimate_duration
            duration = estimate_duration(
                body, base=7000 if fail_count > 0 else 5000, cap=12000)
        except Exception:                              # noqa: BLE001
            duration = 7000 if fail_count > 0 else 5000

        self.summary_ready.emit(title, body, duration, icon)

    def _ctx(self):
        """把 Config / Logger / SnapshotStore 适配成 actions.ActionContext。

        ★ 适配层而不是复制实现：动作逻辑只有一份（core/actions.py），
          主程序与导出的独立运行器都走它。
        """
        return _ExecutorContext(self)

    def _dispatch(self, action_type, param):
        # 无 GUI 依赖的动作品种：统一走 core/actions.py（与导出运行器同源）
        if action_type in core_actions.RUNNER_ACTIONS:
            return core_actions.dispatch(self._ctx(), action_type, param)

        try:
            if action_type == "resolution":
                return self._do_resolution(param)
            elif action_type == "monitor":
                return self._do_monitor(param)
            elif action_type == "icc":
                return self._do_icc(param)
            elif action_type == "vibrance":
                return self._do_vibrance(param)
            elif action_type == "cleanmem":
                return self._do_cleanmem()
            elif action_type == "clipboard":
                return self._do_clipboard(param)
            else:
                return False, f"这个动作类型无法识别（{action_type}）。请检查该动作的设置是否正确。"
        except Exception as e:
            Logger.error(f"_dispatch {action_type} 处理异常：{e}")
            return False, "处理这个动作时程序出错，已跳过。请查看日志了解详情，或重试该档案。"

    # ══════ 数字振动 ══════
    def _do_vibrance(self, param):
        """进入：快照当前值 → 设置目标；退出：param="restore" 恢复到快照。

        param 支持 {"level": 0..100} / "70" / "restore"。
        """
        if dry_run_enabled():
            return _dry_run_skip("数字振动")

        try:
            from core.vibrance import Vibrance, VibranceError
        except Exception as e:                 # noqa: BLE001
            return False, f"数字振动模块不可用：{e}"

        v = Vibrance()
        if not v.supported:
            return False, f"数字振动不可用（{v.last_error}）"

        mode = param
        if isinstance(param, dict):
            if "level" in param:
                mode = param["level"]
            elif param.get("mode") == "restore":
                mode = "restore"

        if isinstance(mode, str):
            mode = mode.strip()
            if mode == "restore":
                if not v.write_supported:
                    return False, "数字振动写接口不可用，无法恢复"
                try:
                    from core.snapshot import SnapshotStore
                    done = SnapshotStore.restore_for_kind(self.profile_id, "vibrance")
                    return True, "数字振动已恢复"
                except Exception as e:         # noqa: BLE001
                    return False, f"数字振动恢复失败：{e}"

        try:
            level = int(mode)
        except (TypeError, ValueError):
            return False, f"数字振动参数不对（你填的是：{param}）。请填 0~100 的整数，或恢复。"

        if not v.write_supported:
            return False, "数字振动写接口不可用（当前驱动不暴露 SetDVCLevelEx）"

        try:
            before = v.get_level()
        except VibranceError as e:
            return False, f"读取当前数字振动失败：{e}"

        try:
            out = v.set_level(level)
        except VibranceError as e:
            return False, f"设置数字振动失败：{e}"

        if self.profile_id:
            from core.snapshot import SnapshotStore
            SnapshotStore.capture(self.profile_id, self.profile_name, "vibrance",
                                  {"level": before})
        return True, f"数字振动已设为 {out['level']}（原值 {before}）"

    # ══════ 改分辨率 ══════
    def _do_resolution(self, param):
        if dry_run_enabled():
            return _dry_run_skip("分辨率")

        parsed = sys_settings.parse_resolution_full(param)
        if parsed is None:
            return False, f"分辨率写法不对（你填的是：{param}）。请改成「宽x高」的格式，例如 1920x1080；需要指定刷新率可写成 1920x1080@144。"
        target_w, target_h, target_hz = parsed

        cur = sys_settings.get_current_resolution()
        if not cur:
            return False, "无法读取当前显示模式，已取消（未修改系统）"

        # 用户显式指定了刷新率且该分辨率支持 → 用它；否则沿用当前刷新率，
        # 目标分辨率不支持当前刷新率时取该分辨率最高刷新率。
        if target_hz is not None:
            supported_hz = {m["hz"] for m in sys_settings.list_modes(target_w, target_h)}
            if target_hz not in supported_hz:
                target_hz = sys_settings.preferred_hz(target_w, target_h, cur["hz"])
        else:
            target_hz = sys_settings.preferred_hz(target_w, target_h, cur["hz"])
        if target_hz is None:
            return False, f"你的显示器不支持 {target_w}x{target_h} 这个分辨率。请在档案里换一个显示器支持的分辨率。"

        will_change = (
            cur["w"] != target_w or cur["h"] != target_h or cur["hz"] != target_hz
        )

        # ★ 先记录原值（快照），再真正修改；快照失败则放弃本次修改，
        #   否则会出现「改了却无法恢复」的状态（此前快照在改后记录，存在漏洞）。
        if will_change and self.profile_id:
            if not SnapshotStore.capture(
                self.profile_id, self.profile_name, "resolution", cur
            ):
                return False, "原值快照保存失败，已取消（未修改系统）"

        ok, msg = sys_settings.set_resolution(target_w, target_h, target_hz)
        return ok, msg

    def _do_monitor(self, param):
        if dry_run_enabled():
            return _dry_run_skip("监视器启停")

        enable = (param == "enable")

        # ★ 第 88 轮：不再要求「整个程序必须以管理员运行」。用户说「我启动就是
        #   管理员却提示没权限」，实际进程往往是开机自启（HKCU Run）或单实例
        #   复用的旧进程，普通权限。
        #   enable（恢复显示）→ 按需单次 UAC 提权即可；
        #   disable（关闭显示）→ 仍要求管理员（改的是 PnP 设备状态）。
        #   ★ 第 92 轮按用户要求移除了「90 秒自动恢复」看门狗：
        #     用户明确不需要自动恢复，也不想看到那条提示。
        as_admin = is_admin()
        if not enable and not as_admin:
            return False, ("关闭显示器需要管理员权限。"
                           "请右键「以管理员身份运行」后重试，"
                           "或在设置里打开「总是以管理员身份启动」。")

        watch = None
        try:
            from core import monitor_watchdog as watch
        except Exception as e:                         # noqa: BLE001
            Logger.warn(f"显示器模块不可用：{e}")

        ids_ok_before = []
        if not enable and watch is not None:
            ids_ok_before = watch.list_active_monitors()
        # 启用是幂等的：当前没有「被禁用」的显示器就直接算成功，
        # 避免对不存在的问题设备发 Enable 命令后被驱动的报错带成「启用失败」
        if enable and watch is not None and not watch.disabled_monitor_ids():
            return True, "没有需要启用的显示器（监视器当前已启用）"

        # ★ 第 89 轮：只处理「真正被禁用的设备」（Problem=22），不再把
        #   Error/Unknown/Degraded 全塞给 Enable-PnpDevice。虚拟显示驱动报
        #   「常规故障」就是因为那些设备不是被禁用，压根不能启用。
        if watch is not None:
            script = watch.ENABLE_SCRIPT if enable else watch.DISABLE_SCRIPT
        else:
            script = (
                "Get-PnpDevice -Class Monitor | "
                "Where-Object { $_.Status -eq 'Error' -and $_.Problem -eq 22 } | "
                "ForEach-Object { try { Enable-PnpDevice -InstanceId $_.InstanceId "
                "-Confirm:$false -ErrorAction Stop } catch { } }; exit 0"
                if enable else
                "Get-PnpDevice -Class Monitor -Status OK | "
                "ForEach-Object { try { Disable-PnpDevice -InstanceId $_.InstanceId "
                "-Confirm:$false -ErrorAction Stop } catch { } }; exit 0"
            )

        if as_admin:
            try:
                proc_text.run_text(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-Command", script],
                    timeout=30,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except subprocess.TimeoutExpired:
                return False, "切换监视器状态超时，请稍后重试。"
            except Exception as e:
                Logger.error(f"monitor 动作异常：{e}")
                return False, "切换监视器状态时出错。请查看日志了解详情，或重试。"
        else:
            # 普通权限：单次 UAC 提权执行（复用监视器那套已跑通的提权通路）
            try:
                from core.monitor import _run_elevated_powershell
            except Exception as e:                     # noqa: BLE001
                Logger.error(f"提权通路不可用：{e}")
                return False, ("这个操作需要管理员权限，但提权组件不可用。"
                               "请右键选择「以管理员身份运行」本程序后重试。")
            _rc, err = _run_elevated_powershell(script, timeout=60)
            if err:
                Logger.warn(f"monitor 动作提权未完成：{err}")
                if "取消" in err:
                    return False, "已取消管理员授权（UAC），本次监视器切换未执行。"
                return False, f"提权执行监视器切换失败：{err}。可稍后重试。"

        # ★ 判定看最终状态，不看 PowerShell 的 stderr：
        #   单台设备报错时 stderr 会非空，但其它设备可能已经成功。
        if enable:
            if watch is not None:
                remaining = watch.disabled_monitor_ids()
                watch.clear_pending()
                if remaining:
                    Logger.warn(f"仍有显示器未启用：{'、'.join(remaining)}")
                    return False, (
                        f"还有 {len(remaining)} 个显示器未能启用。可能是虚拟"
                        "显示器或驱动异常（这类设备本来就无法启用），可以到"
                        "设备管理器里手动处理。"
                    )
            return True, "监视器已启用"

        # 禁用：按「状态正常的显示器数量是否减少」判定。
        # ★ 第 92 轮：不再起看门狗、不写 pending、不提示「90 秒后恢复」——
        #   用户明确不需要自动恢复。禁用就是禁用，直到用户自己启用。
        if watch is not None:
            after_ok = watch.list_active_monitors()
            if not after_ok or len(after_ok) < len(ids_ok_before):
                return True, "监视器已禁用"
            return False, ("没能关闭显示器。可能是虚拟机 / 虚拟显示器环境，"
                           "或者显示驱动拒绝了 PnP 操作，详见日志。")
        return True, "监视器已禁用"

    def _do_icc(self, param):
        if dry_run_enabled():
            return _dry_run_skip("ICC 色彩")

        # ── 参数解析 ──
        # 序列化格式（自动化动作存为 {"type":"icc","param": ...}）：
        #   ★ 旧格式（向后兼容）：param 为字符串 "on" / "off"
        #       - "on"  → 应用 Config 里设置的 icc_profile（退回旧语义）
        #       - "off" → 取消 / 清校准（不记录原值）
        #   ★ 新格式（推荐）：param 直接是 .icc/.icm 绝对路径字符串，应用该文件
        #   ★ 新格式（备选）：param 为字典 {"path": "..."}（导出/导入候选结构）
        #   ★ 恢复语义：param = "restore" → 恢复到上次应用前的 ICC
        #       （主程序侧原值由 core.icc_library 的文件库 JSON 记录，
        #         与独立运行器包内 icc_previous.json 各记各的、语义一致）
        # 无论哪种，绝不直接写 HKLM：路径模式委托 core.icc_library（它再委托
        # sys_settings）；旧 on/off 模式复用下方 _icc_via_dispwin / _icc_via_api。
        if isinstance(param, dict):
            target_path = (param.get("path") or "").strip()
            mode = "path"
        else:
            raw = (param or "").strip()
            if raw == "on":
                mode = "on"
                target_path = ""
            elif raw == "off":
                mode = "off"
                target_path = ""
            elif raw == "restore":
                mode = "restore"
                target_path = ""
            else:
                mode = "path"
                target_path = raw

        # ── 旧语义：应用 Config 里的 icc_profile ──
        if mode == "on":
            icc_path = Config.get("icc_profile", "")
            if not icc_path or not os.path.exists(icc_path):
                Logger.error(f"ICC 调色文件不存在：{icc_path}")
                return False, ("找不到你设置的 ICC 文件（调色文件）。"
                               "请检查档案里「ICC 文件路径」是否填写正确，文件是否已被移动或删除。")
            before = sys_settings.get_current_icc()
            # 第 66 轮：dispwin 通路已移除（它只认 v2、中文路径装不上、
            # 还会绕过读回校验直接写注册表）。统一走 sys_settings → icc_apply。
            ok, msg = self._icc_via_api(icc_path, "on")
            if ok and self.profile_id and before:
                if os.path.normcase(before) != os.path.normcase(icc_path):
                    SnapshotStore.capture(
                        self.profile_id, self.profile_name, "icc", before
                    )
            return ok, msg

        # ── 旧语义：取消 / 清校准 ──
        if mode == "off":
            return self._icc_via_api("", "off")

        # ── 恢复语义：回到应用前的 ICC ──
        # ★ 第 90 轮：先回「最初基线」（用户原本的 ICC），没有基线时才退到
        #   「撤销上一次应用」。旧实现只走 undo_last：一旦上一次的「应用前状态」
        #   本身就包含目标 ICC（比如重复应用同一个文件），撤销就是原地打转，
        #   用户看到的就是「选了恢复 ICC，但什么都没恢复」。
        if mode == "restore":
            from core import icc_apply
            ok, msg = icc_apply.restore_icc()
            if ok:
                return True, msg
            Logger.warn(f"ICC 基线还原不可用，退回撤销上一次应用：{msg}")
            return icc_library.cancel_icc()

        # ── 新模式：应用指定的 ICC 文件 ──
        # 委托 core.icc_library（校验存在/扩展名、记录 previous、调用 sys_settings），
        # 绝不写 HKLM。这里额外做 SnapshotStore 捕获，让档案级自动恢复/恢复对话框可工作。
        before = sys_settings.get_current_icc()
        ok, msg = icc_library.apply_icc(target_path)
        if ok and self.profile_id and before:
            if os.path.normcase(before) != os.path.normcase(target_path):
                SnapshotStore.capture(
                    self.profile_id, self.profile_name, "icc", before
                )
        return ok, msg

    def _icc_via_api(self, icc_path, param):
        # 统一走 sys_settings，和恢复快照系统共用同一实现
        if param == "on":
            ok, msg = sys_settings.set_icc(icc_path)
            if ok:
                return True, f"ICC 已开启（{os.path.basename(icc_path)}）"
            return False, msg
        ok, msg = sys_settings.set_icc("")
        if ok:
            return True, "ICC 已关闭"
        return False, msg

    def _do_clipboard(self, param):
        """把预设内容放进系统剪贴板，用户随后直接 Ctrl+V。"""
        if dry_run_enabled():
            return _dry_run_skip("剪贴板")
        item_id = (param or "").strip()
        if not item_id:
            return False, ("没有选择剪贴板内容。请在动作编辑器里点「管理内容…」，"
                           "添加一条文本 / 图片 / 文件，然后在上面选中它。")
        return clipboard_store.apply_item(item_id)

    def _do_cleanmem(self):
        # 与一键优化共用同一实现（core.optimize.clean_memory）
        return clean_memory(should_stop=lambda: not self._running)

    # ══════ 其余动作：委托给 core/actions.py（与导出运行器同源）══════
    def _do_run(self, path):
        return core_actions.do_run(self._ctx(), path)

    def _do_openurl(self, url):
        return core_actions.do_openurl(self._ctx(), url)

    def _do_kill(self, proc_name):
        return core_actions.do_kill(self._ctx(), proc_name)

    def _do_sleep(self, param):
        return core_actions.do_sleep(self._ctx(), param)

    def _do_exit(self):
        return core_actions.do_exit(self._ctx())

    @staticmethod
    def _display_name(action_type):
        return core_actions.display_name(action_type)


class _ExecutorContext(core_actions.ActionContext):
    """ActionExecutor → actions.ActionContext 的适配层"""

    def __init__(self, executor):
        self._ex = executor

    def cancelled(self):
        # 与旧实现一致：序列未在运行（或被 stop()）时视为已取消
        return not self._ex._running

    def log(self, level, msg):
        if level == "error":
            Logger.error(msg)
        elif level == "warn":
            Logger.warn(msg)
        else:
            Logger.info(msg)

    def request_exit(self):
        # ★ 第 149 轮：core 不碰 UI。这里只发信号，谁来退出由壳决定
        #   （lite 连 QApplication.quit，plus 走自己的退出流程）。
        self._ex.request_exit.emit()
