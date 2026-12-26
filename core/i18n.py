"""界面多语言（中 / 英）支持。

设计原则（与本项目「不碰真实系统、可全 mock、纯逻辑可锁死」一致）：
- 纯 Python、无 Qt 依赖、不读写任何系统设置 / 注册表 / 文件；
- 默认语言 zh（中文），与现有界面文案一致；
- 每个字符串以稳定 key 登记，含 zh 与可选 en 两种文案；
- ``_(key)`` 返回当前语言文案：当前语言缺失 → 回退 zh → 再缺失回退 key（开发者可见信号）；
- ``set_language(code)`` 切换当前语言并通知所有订阅者（页面用来即时重翻文字）；
- 持久化由调用方负责（全局设置页写 Config、main 启动读取），本模块保持无依赖、可单测；
- 页面模块可在导入时调用 ``register_strings(...)`` 增量登记自己的翻译，支持多轮接力补全。
"""

from typing import Callable, Dict, List

# 支持的语言：code -> 显示名
LANGUAGES: Dict[str, str] = {
    "zh": "中文",
    "en": "English",
}

DEFAULT_LANGUAGE = "zh"

# key -> {lang: text}
_STRINGS: Dict[str, Dict[str, str]] = {
    # ── 应用外壳 ──
    "app.title": {"zh": "咚咚游戏助手", "en": "Dongdong Game Assistant"},
    # ── 侧边栏导航 ──
    "nav.home": {"zh": "首页", "en": "Home"},
    "nav.automation": {"zh": "自动化", "en": "Automation"},
    "nav.iccfilter": {"zh": "ICC滤镜", "en": "ICC Filter"},
    "nav.optimize": {"zh": "一键优化", "en": "One-Click Optimize"},
    "nav.tools": {"zh": "实用工具", "en": "Utilities"},
    "nav.settings": {"zh": "全局设置", "en": "Global Settings"},
    "nav.log": {"zh": "日志", "en": "Logs"},
    "nav.about": {"zh": "关于", "en": "About"},
    # ── 侧边栏（ui/nav_bar.py）──
    "nav.section.main": {"zh": "主功能", "en": "MAIN"},
    "nav.section.system": {"zh": "系统", "en": "SYSTEM"},
    "nav.theme": {"zh": "主题", "en": "Theme"},
    "nav.status.idle": {"zh": "待机", "en": "Idle"},
    "nav.status.running": {"zh": "监控中", "en": "Monitoring"},
    "nav.profile.none": {"zh": "未选择档案", "en": "No profile"},
    "nav.profile.tip": {
        "zh": "打开自动化页面管理档案",
        "en": "Open the automation page to manage profiles",
    },
    "nav.accent.blue": {"zh": "蔚蓝", "en": "Blue"},
    "nav.accent.purple": {"zh": "罗兰紫", "en": "Purple"},
    "nav.accent.teal": {"zh": "青碧", "en": "Teal"},
    "nav.accent.green": {"zh": "青柠绿", "en": "Green"},
    "nav.accent.orange": {"zh": "琥珀橙", "en": "Orange"},
    "nav.accent.pink": {"zh": "玫瑰粉", "en": "Pink"},
    # ── 系统托盘（main_window）──
    "tray.open": {"zh": "打开主界面", "en": "Open Main Window"},
    "tray.status.idle": {"zh": "未开始监控", "en": "Not monitoring"},
    "tray.status.running": {"zh": "监控中", "en": "Monitoring"},
    "tray.tip.idle": {"zh": "{app} · 未监控", "en": "{app} · not monitoring"},
    "tray.tip.running": {"zh": "{app} · 监控中", "en": "{app} · monitoring"},
    "tray.start": {"zh": "▶ 启动监控", "en": "▶ Start Monitoring"},
    "tray.stop": {"zh": "■ 停止监控", "en": "■ Stop Monitoring"},
    "tray.monitor_started": {"zh": "已开始监控", "en": "Monitoring started"},
    "tray.monitor_stopped": {"zh": "已停止监控", "en": "Monitoring stopped"},
    "tray.monitor_running": {"zh": "监控已经在运行", "en": "Monitoring is already running"},
    "tray.monitor_idle": {"zh": "监控没有在运行", "en": "Monitoring is not running"},
    "tray.quit": {"zh": "完全退出", "en": "Quit Completely"},
    "tray.minimized_hint": {
        "zh": "已最小化到托盘：双击托盘图标可重新打开，右键可选「完全退出」",
        "en": "Minimized to tray - double-click the tray icon to reopen, "
              "right-click to quit",
    },
    # ── 第 186 轮：plus 托盘气泡（与 lite 触发点一一对应）──
    "tray.balloon.profile_switched": {"zh": "已切换到档案「{name}」",
                                      "en": "Switched to profile \"{name}\""},
    "tray.balloon.action_failed": {"zh": "动作失败：{name}",
                                   "en": "Action failed: {name}"},
    "tray.balloon.snapshot_pending": {
        "zh": "有 {n} 项系统设置待恢复，可从全局设置里处理",
        "en": "{n} system setting(s) pending restore — handle them in Global Settings",
    },
    # ── 全局设置页 ──
    "settings.title": {"zh": "全局设置", "en": "Global Settings"},
    "settings.subtitle": {
        "zh": "通知、启动、界面语言与系统恢复",
        "en": "Notifications, startup, language and system restore",
    },
    "settings.notifications": {"zh": "通知设置", "en": "Notifications"},
    "settings.notifications.hint": {
        "zh": "自动触发时才会弹窗；手动操作用界面内的提示。",
        "en": "Popups appear only on automated triggers; manual actions use in-UI hints.",
    },
    "settings.notify_each": {
        "zh": "每个动作完成后弹窗提醒（自动触发时生效）",
        "en": "Show a popup after each action (on automated triggers)",
    },
    "settings.notify_complete": {
        "zh": "整个序列完成 / 停止时弹窗提醒",
        "en": "Show a popup when the whole sequence finishes / stops",
    },
    "settings.language": {"zh": "界面语言", "en": "Interface language"},
    "settings.language.hint": {
        "zh": "切换后，已打开的页面会立即更新文字。",
        "en": "Open pages update their text immediately after switching.",
    },
    # ── 启动设置（第 76 轮） ──
    "settings.boot": {"zh": "启动", "en": "Startup"},
    "settings.boot.hint": {
        "zh": "勾选后立即生效，不用点下面的「保存设置」（管理员启动在下次启动生效）。",
        "en": "Changes apply immediately; no need to press Save "
              "(administrator start applies on the next launch).",
    },
    "settings.autostart": {"zh": "开机自启动", "en": "Start with Windows"},
    "settings.autostart_desc": {
        "zh": "登录 Windows 后自动打开本程序，点一下立即生效。",
        "en": "Open this app automatically after you sign in; applies immediately.",
    },
    "settings.autostart_tip": {
        "zh": "登录 Windows 后自动打开本程序。以管理员身份勾选时创建"
              "「最高权限计划任务」，开机直接是管理员、不弹 UAC；"
              "普通权限勾选只能退成普通启动项。",
        "en": "Launches this app after you sign in. When enabled as "
              "administrator it creates a highest-privilege scheduled task "
              "(no UAC at logon); otherwise it falls back to a normal Run entry.",
    },
    "settings.always_admin": {
        "zh": "总是以管理员身份启动",
        "en": "Always start as administrator",
    },
    "settings.always_admin_desc": {
        "zh": "管理员启动在下次启动生效；自动化动作中的关显示器、写电源计划需要管理员。",
        "en": "Applies on the next launch; actions such as turning off the display "
              "or writing the power plan need administrator rights.",
    },
    "settings.always_admin_tip": {
        "zh": "手动双击启动时自动申请管理员（会弹一次 UAC，点「是」即可）。"
              "关闭显示器、写系统电源计划等自动化动作需要管理员。"
              "通过计划任务开机自启时本来就是管理员，不会额外弹窗。",
        "en": "Ask for administrator rights on every manual launch (one UAC "
              "prompt). Needed by actions such as disabling the display or "
              "writing the system power plan. Scheduled-task autostart is "
              "already elevated and shows no prompt.",
    },
    "settings.auto_monitor": {
        "zh": "启动后自动启用监控",
        "en": "Enable monitoring on startup",
    },
    "settings.auto_monitor_desc": {
        "zh": "程序打开后自动检测档案里的游戏进程，不用手动点「开始监控」。",
        "en": "Starts watching the profiles' game processes automatically after launch.",
    },
    # ── 权限状态 / 一键提权（第 88 轮） ──
    "settings.privilege_admin": {
        "zh": "当前权限：管理员",
        "en": "Privileges: administrator",
    },
    "settings.privilege_user": {
        "zh": "当前权限：普通用户",
        "en": "Privileges: standard user",
    },
    "settings.relaunch_admin": {
        "zh": "以管理员重启",
        "en": "Restart as administrator",
    },
    "settings.relaunch_admin_tip": {
        "zh": "关闭显示器、写系统电源计划等操作需要管理员权限。"
              "点这里会弹一次 UAC，确认后本程序以管理员身份重新启动。",
        "en": "Disabling the display and writing the system power plan need "
              "administrator rights. Clicking here shows one UAC prompt and "
              "restarts the app elevated.",
    },
    "settings.relaunch_admin_failed": {
        "zh": "提权未完成（可能取消了 UAC），程序继续以当前权限运行。",
        "en": "Elevation did not complete (UAC may have been cancelled). "
              "The app keeps running with its current privileges.",
    },
    "settings.auto_monitor_tip": {
        "zh": "程序打开后自动开始检测档案里的游戏进程，不用再手动点「开始监控」。",
        "en": "Starts watching the profiles' game processes automatically.",
    },
    "settings.autostart_fail": {"zh": "设置自启动失败", "en": "Startup setting failed"},
    # ── 系统恢复（第 82 轮） ──
    "settings.recovery": {"zh": "系统恢复", "en": "System restore"},
    "settings.recovery.hint": {
        "zh": "程序异常退出时，可能留下没来得及还原的系统设置（分辨率 / ICC / 电源计划）。",
        "en": "An unexpected exit may leave system settings unrestored "
              "(resolution / ICC / power plan).",
    },
    "settings.restore_prompt": {
        "zh": "打开软件时检查并提示",
        "en": "Check and prompt on startup",
    },
    "settings.restore_prompt_desc": {
        "zh": "关掉后启动时不再弹恢复提示；待恢复项仍会保留，可随时点「立即检查」。",
        "en": "When off, no restore popup on startup. Pending items stay — "
              "use \"Check now\" anytime.",
    },
    "settings.restore_prompt_tip": {
        "zh": "关掉后启动时不再弹恢复提示；待恢复项仍会保留，"
              "随时可以点「立即检查」手动处理。",
        "en": "When off, no restore popup on startup. Pending items are kept — "
              "use \"Check now\" anytime.",
    },
    "settings.check_now": {"zh": "立即检查", "en": "Check now"},
    "settings.recovery_none": {
        "zh": "没有需要恢复的系统设置。",
        "en": "Nothing to restore.",
    },
    "settings.autostart_on": {
        "zh": "已开启开机自启动",
        "en": "Will start with Windows",
    },
    "settings.autostart_off": {
        "zh": "已关闭开机自启动",
        "en": "No longer starts with Windows",
    },
    "settings.theme": {"zh": "主题外观", "en": "Theme"},
    "settings.theme.hint": {
        "zh": "选择配色，即时生效并自动保存",
        "en": "Choose a color scheme — applies instantly and is saved",
    },
    "settings.glass": {"zh": "玻璃效果", "en": "Glass effect"},
    "settings.glass.hint": {
        "zh": "卡片半透明与背景模糊强度",
        "en": "Card translucency and background blur strength",
    },
    "settings.glass.off": {"zh": "关", "en": "Off"},
    "settings.glass.standard": {"zh": "标准", "en": "Standard"},
    "settings.glass.strong": {"zh": "强", "en": "Strong"},
    "theme.D1": {"zh": "默认浅色", "en": "Default Light"},
    "theme.D2": {"zh": "默认深色", "en": "Default Dark"},
    "theme.D1.desc": {"zh": "简洁中性 · 浅色", "en": "Clean neutral · Light"},
    "theme.D2.desc": {"zh": "石墨中性 · 深色", "en": "Neutral charcoal · Dark"},
    "theme.T1": {"zh": "晴岚", "en": "Zephyr"},
    "theme.T2": {"zh": "暖粉", "en": "Rose"},
    "theme.T3": {"zh": "暖杏", "en": "Apricot"},
    "theme.T4": {"zh": "鸢尾", "en": "Iris"},
    "theme.T5": {"zh": "夜航", "en": "Nightflight"},
    "theme.T6": {"zh": "极光", "en": "Aurora"},
    "theme.T1.desc": {"zh": "清冷蓝紫 · 浅色", "en": "Cool blue-violet · Light"},
    "theme.T2.desc": {"zh": "米白暖粉 · 浅色", "en": "Creamy blush · Light"},
    "theme.T3.desc": {"zh": "暖调杏桃 · 浅色", "en": "Warm apricot · Light"},
    "theme.T4.desc": {"zh": "柔雾鸢尾 · 浅色", "en": "Soft iris · Light"},
    "theme.T5.desc": {"zh": "暖暗梅子棕 · 深色", "en": "Warm plum carbon · Dark"},
    "theme.T6.desc": {"zh": "幽绿极光 · 深色", "en": "Teal aurora · Dark"},
    "theme.T7": {"zh": "流光沉浸", "en": "Lumina Immersive"},
    "theme.T8": {"zh": "石墨深灰", "en": "Graphite"},
    "theme.T7.desc": {"zh": "雾蓝玻璃 · 绯红", "en": "Blue-hour glass · crimson"},
    "theme.T8.desc": {"zh": "纯灰 · 亮蓝", "en": "Graphite · bright blue"},
    "settings.save": {"zh": "保存设置", "en": "Save Settings"},
    "settings.saved": {"zh": "设置已保存", "en": "Settings saved"},
    "settings.save_fail": {
        "zh": "设置没能写入磁盘，下次启动会恢复成上一次保存的内容",
        "en": "Settings could not be written to disk; the last saved values will "
              "come back on the next launch",
    },
    "settings.save_fail.title": {"zh": "保存失败", "en": "Save failed"},
    # ── 自动化页 ──
    "automation.title": {"zh": "自动化", "en": "Automation"},
    "automation.subtitle": {
        "zh": "进程检测 · 自动切换游戏环境",
        "en": "Process detection · auto-switching your game environment",
    },
    # ── 首页 ──
    "home.title": {"zh": "首页", "en": "Home"},
    "home.subtitle": {"zh": "系统概览 · 你的游戏指挥台", "en": "System overview · your game command deck"},
    "home.hero.eyebrow": {"zh": "今日状态", "en": "TODAY"},
    "home.hero.title": {
        "zh": "让每一次开局，都恰到好处。",
        "en": "Make every launch feel just right.",
    },
    "home.hero.subtitle": {
        "zh": "为游戏与桌面状态，编排你的专属流程",
        "en": "Choreograph your game and desktop state",
    },
    "home.hero.profile": {"zh": "当前档案", "en": "Profile"},
    "home.section.device": {"zh": "这台电脑", "en": "THIS PC"},
    "home.section.refresh": {"zh": "每 3 秒自动刷新", "en": "Auto refresh every 3s"},
    "home.info.os": {"zh": "设备与系统", "en": "Device & OS"},
    "home.info.cpu": {"zh": "处理器", "en": "Processor"},
    "home.info.gpu": {"zh": "显卡", "en": "Graphics"},
    "home.info.memory": {"zh": "内存", "en": "Memory"},
    "home.info.disk": {"zh": "存储", "en": "Storage"},
    "home.info.display": {"zh": "显示", "en": "Display"},
    "home.info.uptime": {"zh": "在线时长", "en": "Uptime"},
    "automation.profile_card": {"zh": "自动化档案", "en": "Automation Profiles"},
    "automation.profile_card_hint": {
        "zh": "选中一个档案，再编辑它的进入 / 退出动作",
        "en": "Pick a profile, then edit its entry / exit actions",
    },
    "automation.new_profile": {"zh": "+ 新建", "en": "+ New"},
    "automation.profile_settings": {"zh": "档案设置…", "en": "Profile Settings…"},
    "automation.rename": {"zh": "重命名", "en": "Rename"},
    "automation.delete_profile": {"zh": "删除档案", "en": "Delete Profile"},
    "automation.profile": {"zh": "档案", "en": "Profile"},
    "automation.action_list": {"zh": "动作列表", "en": "Action List"},
    "automation.action_list_hint": {
        "zh": "双击一行可直接编辑；「结束本脚本」应放在最后",
        "en": 'Double-click a row to edit; put "End Script" last',
    },
    "automation.enter_actions": {"zh": "进入动作", "en": "Entry Actions"},
    "automation.exit_actions": {"zh": "退出动作", "en": "Exit Actions"},
    "automation.add_action": {"zh": "添加动作", "en": "Add Action"},
    "automation.edit_action": {"zh": "编辑动作", "en": "Edit Action"},
    "automation.move_up": {"zh": "↑ 上移", "en": "↑ Move Up"},
    "automation.move_down": {"zh": "↓ 下移", "en": "↓ Move Down"},
    "automation.move_up_tip": {
        "zh": "把选中的动作往上移一位",
        "en": "Move the selected action up one step",
    },
    "automation.move_down_tip": {
        "zh": "把选中的动作往下移一位",
        "en": "Move the selected action down one step",
    },
    "automation.delete_action": {"zh": "删除动作", "en": "Delete Action"},
    "automation.delete_action_tip": {
        "zh": "删除当前选中的动作（会二次确认）",
        "en": "Delete the selected action (asks for confirmation)",
    },
    "automation.test_run": {"zh": "测试执行", "en": "Test Run"},
    "automation.stop_exec": {"zh": "停止执行", "en": "Stop"},
    "automation.start_monitor": {"zh": "▶  启动监控", "en": "▶  Start Monitoring"},
    "automation.stop_monitor": {"zh": "■  停止监控", "en": "■  Stop Monitoring"},
    "automation.check_interval": {"zh": "检测间隔", "en": "Check Interval"},
    "automation.status_idle": {"zh": "● 监控未启动", "en": "● Monitor not started"},
    "automation.status_running": {"zh": "● 监控运行中", "en": "● Monitoring"},
    "automation.status_testing": {"zh": "● 测试执行中…", "en": "● Testing…"},
    "automation.status_test_done": {"zh": "● 测试完成", "en": "● Test finished"},
    "automation.status_stopping": {"zh": "● 正在停止…", "en": "● Stopping…"},
    "automation.io_card": {"zh": "配置与脚本", "en": "Config & Scripts"},
    "automation.io_card_hint": {
        "zh": "把规则备份成文件、导入别人分享的规则，或导出成可双击运行的独立监控",
        "en": "Back up rules to a file, import shared rules, or export a "
             "standalone monitor you can double-click to run",
    },
    "automation.export_script": {"zh": "导出脚本…", "en": "Export Script…"},
    "automation.export_script_tip": {
        "zh": "把当前档案的监控目标和动作导出成独立的运行器，双击即可运行，不用打开主程序",
        "en": "Export the current profile's targets and actions into a "
             "standalone runner you can double-click to run, without "
             "opening the main app",
    },
    "automation.export_config": {"zh": "导出配置…", "en": "Export Config…"},
    "automation.export_config_tip": {
        "zh": "把自动化规则存成 JSON 文件（不含密码等敏感信息）",
        "en": "Save automation rules to a JSON file (no passwords or other "
             "sensitive data)",
    },
    "automation.import_config": {"zh": "导入配置…", "en": "Import Config…"},
    "automation.import_config_tip": {
        "zh": "从 JSON 文件导入规则；导入前会先预览，不会自动执行",
        "en": "Import rules from a JSON file; a preview is shown first and "
             "nothing runs automatically",
    },
    "automation.export_hint_unsupported": {
        "zh": "导出的脚本自带轻量运行器，运行时不加载主界面；「{list}」这几类动作暂不支持独立运行。",
        "en": "Exported scripts bundle a lightweight runner (no main UI); "
             "these action types cannot run standalone yet: {list}.",
    },
    "automation.export_hint_all": {
        "zh": "导出的脚本自带轻量运行器，运行时不加载主界面，所有动作都能独立运行。",
        "en": "Exported scripts bundle a lightweight runner (no main UI); "
             "all actions can run standalone.",
    },
    "automation.interval_1": {"zh": "1 秒（高精度）", "en": "1s (high precision)"},
    "automation.interval_3": {"zh": "3 秒（推荐）", "en": "3s (recommended)"},
    "automation.interval_5": {"zh": "5 秒（省资源）", "en": "5s (saves resources)"},
    "automation.interval_10": {"zh": "10 秒（极省）", "en": "10s (minimal)"},
    # ── 自动化页：弹窗 / 文件对话框 / 运行时状态（第 50 轮补齐 66 条渲染路径） ──
    # 说明：zh 一律照抄改造前的字面量，逐字一致（test_automation_ui /
    # test_automation_flow 断言这些中文字串）；带插值的用 {name}/{n}/{err} 占位。
    "automation.title_hint": {"zh": "提示", "en": "Notice"},
    "automation.title_confirm_delete": {
        "zh": "确认删除",
        "en": "Confirm Delete",
    },
    "automation.new_profile_title": {"zh": "新建档案", "en": "New Profile"},
    "automation.new_profile_label": {
        "zh": "请输入档案名称：",
        "en": "Enter a profile name:",
    },
    "automation.rename_title": {"zh": "重命名", "en": "Rename"},
    "automation.rename_label": {"zh": "输入新名称：", "en": "Enter a new name:"},
    "automation.confirm_delete_profile": {
        "zh": "确定删除档案「{name}」吗？",
        "en": 'Delete the profile "{name}"?',
    },
    "automation.keep_one_profile": {
        "zh": "至少要保留一个档案。",
        "en": "At least one profile must be kept.",
    },
    "automation.select_row_first": {
        "zh": "请先选中一行",
        "en": "Select a row first",
    },
    "automation.select_up_first": {
        "zh": "请先选中要上移的动作",
        "en": "Select the action to move up first",
    },
    "automation.select_down_first": {
        "zh": "请先选中要下移的动作",
        "en": "Select the action to move down first",
    },
    "automation.select_delete_first": {
        "zh": "请先选中要删除的动作",
        "en": "Select the action to delete first",
    },
    "automation.confirm_delete_action": {
        "zh": "确定删除选中的动作吗？此操作可以撤回：先重新添加即可。",
        "en": "Delete the selected action? You can undo this — add it again.",
    },
    "automation.no_actions": {
        "zh": "当前列表没有动作",
        "en": "This list has no actions",
    },
    "automation.busy_running": {
        "zh": "已有动作在执行中",
        "en": "Actions are already running",
    },
    "automation.fail_title": {"zh": "动作执行失败", "en": "Action Failed"},
    "automation.fail_text": {"zh": "「{name}」执行失败", "en": '"{name}" failed'},
    "automation.fail_body": {
        "zh": "{msg}\n\n跳过此项：继续执行后面的动作。\n"
              "停止执行：中止剩余动作（已记录的系统设置仍会自动恢复）。",
        "en": "{msg}\n\nSkip This: continue with the remaining actions.\n"
              "Stop: abort the remaining actions (system settings already "
              "applied are still restored automatically).",
    },
    "automation.fail_skip": {"zh": "跳过此项", "en": "Skip This"},
    "automation.fail_stop": {"zh": "停止执行", "en": "Stop"},
    "automation.reason_started": {"zh": "已启动", "en": "started"},
    "automation.reason_closed": {"zh": "已关闭", "en": "closed"},
    "automation.kind_entry": {"zh": "进入", "en": "entry"},
    "automation.kind_exit": {"zh": "退出", "en": "exit"},
    "automation.status_action_running": {
        "zh": "● 「{name}」{reason}，{kind}动作执行中…",
        "en": '● "{name}" {reason}, running {kind} actions…',
    },
    "automation.no_export_rules_title": {
        "zh": "没有可导出的规则",
        "en": "Nothing to Export",
    },
    "automation.no_export_rules_body": {
        "zh": "先新建一个自动化档案，再来导出。",
        "en": "Create an automation profile first, then export.",
    },
    "automation.export_scope_all": {
        "zh": "全部规则（{n} 条）",
        "en": "All rules ({n})",
    },
    "automation.export_scope_one": {
        "zh": "仅当前档案「{name}」",
        "en": 'Current profile only ("{name}")',
    },
    "automation.export_scope_one_plain": {
        "zh": "仅当前档案",
        "en": "Current profile only",
    },
    "automation.export_range_title": {"zh": "导出范围", "en": "Export Scope"},
    "automation.export_range_label": {
        "zh": "要导出哪些规则？",
        "en": "Which rules do you want to export?",
    },
    "automation.no_export_content_title": {
        "zh": "没有可导出的内容",
        "en": "Nothing to Export",
    },
    "automation.no_export_content_body": {
        "zh": "选中的范围里没有规则。",
        "en": "The selected scope contains no rules.",
    },
    "automation.export_config_title": {
        "zh": "导出自动化配置",
        "en": "Export Automation Config",
    },
    "automation.file_filter_json": {
        "zh": "配置文件 (*.json)",
        "en": "Config files (*.json)",
    },
    "automation.export_failed_title": {"zh": "导出失败", "en": "Export Failed"},
    "automation.export_write_failed": {
        "zh": "写入文件失败：{err}",
        "en": "Failed to write the file: {err}",
    },
    "automation.scope_all": {"zh": "全部规则", "en": "All rules"},
    "automation.scope_current": {"zh": "当前档案", "en": "Current profile"},
    "automation.stripped_fields": {
        "zh": "\n已排除敏感字段：{fields}",
        "en": "\nSensitive fields excluded: {fields}",
    },
    "automation.export_done_title": {"zh": "导出完成", "en": "Export Complete"},
    "automation.export_done_body": {
        "zh": "已导出 {n} 条规则（{scope}）。\n\n{path}"
              "\n\n文件里不含密码、令牌等敏感信息。{extra}",
        "en": "Exported {n} rules ({scope}).\n\n{path}"
              "\n\nThe file contains no passwords, tokens or other sensitive "
              "data.{extra}",
    },
    "automation.import_config_title": {
        "zh": "导入自动化配置",
        "en": "Import Automation Config",
    },
    "automation.import_invalid_title": {"zh": "无法导入", "en": "Cannot Import"},
    "automation.import_invalid_body": {
        "zh": "这个文件不能导入：\n\n· {errors}",
        "en": "This file cannot be imported:\n\n· {errors}",
    },
    "automation.import_backup": {
        "zh": "\n\n原配置已备份：{name}",
        "en": "\n\nThe previous config was backed up: {name}",
    },
    "automation.import_done_title": {"zh": "导入完成", "en": "Import Complete"},
    "automation.import_done_body": {
        "zh": "{msg}。\n\n导入的规则不会自动启用，请先检查「监控目标」和动作是否正确，"
              "再点「启动监控」。{backup}",
        "en": "{msg}.\n\nImported rules are not enabled automatically — check the "
              "monitoring targets and actions first, then click "
              '"Start Monitoring".{backup}',
    },
    "automation.import_failed_title": {"zh": "导入失败", "en": "Import Failed"},
    "automation.no_export_profile_title": {
        "zh": "没有可导出的档案",
        "en": "No Profile to Export",
    },
    "automation.no_export_profile_body": {
        "zh": "先新建一个自动化档案。",
        "en": "Create an automation profile first.",
    },
    # ── 日志页 ──
    "log.title": {"zh": "日志", "en": "Logs"},
    "log.subtitle": {
        "zh": "记录所有操作 · 每天一个文件",
        "en": "Every operation logged · one file per day",
    },
    "log.auto_refresh": {"zh": "自动刷新", "en": "Auto Refresh"},
    "log.refresh": {"zh": "刷新", "en": "Refresh"},
    "log.open_folder": {"zh": "打开文件夹", "en": "Open Folder"},
    "log.copy_all": {"zh": "复制全部", "en": "Copy All"},
    "log.clear_today": {"zh": "清空今日", "en": "Clear Today"},
    "log.lines": {"zh": "共 {n} 行 · {file}", "en": "{n} lines · {file}"},
    "log.copied": {"zh": "✓ 已复制到剪贴板", "en": "✓ Copied to clipboard"},
    "log.clear_no_file": {
        "zh": "今天还没有日志文件，无需清空",
        "en": "No log file for today yet; nothing to clear",
    },
    "log.clear_missing": {
        "zh": "今天的日志文件不存在，可能已被手动删除",
        "en": "Today's log file doesn't exist; it may have been deleted manually",
    },
    "log.clear_failed": {
        "zh": "清空失败：日志文件可能正被其他程序占用",
        "en": "Clear failed: the log file may be in use by another program",
    },
    "log.confirm_clear_title": {"zh": "确认", "en": "Confirm"},
    "log.confirm_clear_body": {
        "zh": "确定清空今天的日志吗？",
        "en": "Clear today's log?",
    },
    # ── 关于页 ──
    "about.title": {"zh": "关于", "en": "About"},
    "about.subtitle": {
        "zh": "咚咚游戏助手 · Dongdong Game Assistant",
        "en": "Dongdong Game Assistant · Dongdong Game Assistant",
    },
    "about.app_name": {"zh": "咚咚游戏助手", "en": "Dongdong Game Assistant"},
    "about.version": {"zh": "版本 {v}", "en": "Version {v}"},
    "about.author": {"zh": "作者：小雨", "en": "Author: Xiaoyu"},
    # ── 一键优化页（游戏优化） ──
    "optimize.title": {"zh": "游戏优化", "en": "Game Optimization"},
    "optimize.subtitle": {
        "zh": "只读取设置、不改系统 · 改之前会先记下原样 · 随时能一键还原",
        "en": "Read-only scan · original values recorded before changes · "
              "restore anytime",
    },
    "optimize.scan": {"zh": "扫描状态", "en": "Scan Status"},
    "optimize.apply_selected": {"zh": "应用所选优化", "en": "Apply Selected"},
    "optimize.apply_selected_n": {
        "zh": "应用所选优化（{count}）",
        "en": "Apply Selected ({count})",
    },
    "optimize.restore_selected": {"zh": "恢复所选设置", "en": "Restore Selected"},
    "optimize.status_not_detected": {"zh": "● 尚未检测", "en": "● Not scanned"},
    "optimize.game_hint": {
        "zh": "扫描只是看一看、不会改动任何设置；内核隔离与游戏模式要看你的电脑配置和用途，扫描后不会自动勾选，请点「说明」对照建议自行决定。",
        "en": "Scan only looks, changes nothing. Memory Integrity and Game Mode "
              "depend on your hardware and usage: they are never auto-checked. "
              "Open Details to compare the guidance and decide yourself.",
    },
    "optimize.state_decide": {"zh": "自行决定", "en": "Your call"},
    "optimize.row_info": {"zh": "说明", "en": "Details"},
    # ── 优化项详情对话框（可停留、可滚动，替代 4 秒即消失的 Toast）──
    "optimize.info.title": {"zh": "优化项详情", "en": "Item details"},
    "optimize.info.subtitle": {
        "zh": "下面按电脑配置与用途列出判断依据，是否修改由你自己决定。",
        "en": "Guidance below is grouped by hardware and usage. You decide.",
    },
    "optimize.info.effect": {"zh": "作用", "en": "What it does"},
    "optimize.info.current": {"zh": "当前状态", "en": "Current status"},
    "optimize.info.applies": {"zh": "适用", "en": "Applies to"},
    "optimize.info.hint": {"zh": "提示", "en": "Hint"},
    "optimize.info.risk": {"zh": "风险", "en": "Risk"},
    "optimize.info.restore": {"zh": "恢复", "en": "Restore"},
    "optimize.info.advice": {
        "zh": "什么电脑 / 什么配置该开，什么该关",
        "en": "Which machines should enable it, which should disable it",
    },
    "optimize.info.advice_principle": {"zh": "原理与代价", "en": "How it works"},
    "optimize.info.advice_on": {"zh": "建议开启", "en": "Enable when"},
    "optimize.info.advice_off": {"zh": "建议关闭", "en": "Disable when"},
    "optimize.info.advice_default": {"zh": "默认倾向", "en": "Default"},
    "optimize.info.advice_notes": {"zh": "补充说明", "en": "Notes"},
    "optimize.info.no_advice": {
        "zh": "该项有统一的推荐做法，不需要按配置逐条判断。",
        "en": "This item has one clear recommendation; no per-machine trade-off.",
    },
    "optimize.info.close": {"zh": "关闭", "en": "Close"},
    "optimize.row_toggle": {"zh": "开关", "en": "Toggle"},
    "optimize.row_apply": {"zh": "应用", "en": "Apply"},
    "optimize.row_restore": {"zh": "恢复", "en": "Restore"},
    "optimize.restore_yes": {"zh": "可恢复", "en": "Restorable"},
    "optimize.restore_none": {"zh": "暂无可恢复记录", "en": "No restore record"},
    "optimize.restore_unsupported": {"zh": "不可恢复", "en": "Not restorable"},
    "optimize.restore_na": {"zh": "无需恢复", "en": "Nothing to restore"},
    "optimize.status_scan_error": {
        "zh": "● 检测异常，未取得任何结果（详见日志）",
        "en": "● Scan error, no result (see log)",
    },
    "optimize.status_done_recommend": {
        "zh": "● 检测完成 · {rec} 项建议优化",
        "en": "● Scan done · {rec} items recommended",
    },
    "optimize.status_done_ok": {
        "zh": "● 检测完成 · 无需优化",
        "en": "● Scan done · nothing to optimize",
    },
    "optimize.status_exec_error": {
        "zh": "● 执行异常，未取得任何结果（详见日志）",
        "en": "● Execution error, no result (see log)",
    },
    "optimize.hint_title": {"zh": "提示", "en": "Tip"},
    "optimize.pick_optimize_items": {
        "zh": "请先勾选要优化的项目。",
        "en": "Please check the items you want to optimize.",
    },
    "optimize.no_optimizable_title": {
        "zh": "没有可优化的项目",
        "en": "Nothing to optimize",
    },
    "optimize.no_optimizable_body": {
        "zh": "勾选的项目现在都优化不了（已经是最佳状态、状态读不出来，或暂不支持），所以什么都没改。",
        "en": "The checked items can't be optimized right now (already optimal, "
              "unreadable, or unsupported), so nothing was changed.",
    },
    "optimize.pick_restore_items": {
        "zh": "请先勾选要恢复的项目。",
        "en": "Please check the items you want to restore.",
    },
    "optimize.no_restore_title": {
        "zh": "没有可恢复的项目",
        "en": "Nothing to restore",
    },
    "optimize.no_restore_body": {
        "zh": "勾选的项目没有本软件记录过的原值（或该项不修改持久设置），未做任何修改。",
        "en": "The checked items have no recorded original values (or don't change "
              "persistent settings), so nothing was changed.",
    },
    "optimize.confirm_optimize_title": {
        "zh": "确认优化",
        "en": "Confirm Optimization",
    },
    "optimize.confirm_optimize": {"zh": "确认优化", "en": "Confirm"},
    "optimize.confirm_restore_title": {
        "zh": "确认恢复",
        "en": "Confirm Restore",
    },
    "optimize.confirm_restore": {"zh": "确认恢复", "en": "Confirm"},
    "optimize.confirm_info": {
        "zh": "修改前会自动记录原值，可随时在本页恢复；不保证提升帧率。",
        "en": "Original values are recorded before changes and can be restored "
              "anytime; no guarantee of better FPS.",
    },
    "optimize.cancel": {"zh": "取消", "en": "Cancel"},
    "optimize.toggle_intro": {
        "zh": "内存完整性是系统安全功能（基于虚拟化的代码完整性）。\n"
              "开启可加强防护；关闭会降低防护。执行时会自动申请管理员权限"
              "（UAC 弹窗），并在重启电脑后生效。\n请选择要执行的操作：",
        "en": "Memory Integrity is a system security feature (virtualization-based "
              "code integrity).\nEnabling strengthens protection; disabling lowers "
              "it. Admin rights are requested automatically (UAC prompt) and "
              "the change takes effect after a reboot.\nChoose an action:",
    },
    "optimize.toggle_on": {"zh": "开启内存完整性", "en": "Enable Memory Integrity"},
    "optimize.toggle_off": {"zh": "关闭内存完整性", "en": "Disable Memory Integrity"},
    # ── ICC 滤镜页 ──
    "common.tip": {"zh": "提示", "en": "Notice"},
    # 通用对话框按钮：无边框外壳（InputDialog / ChoiceDialog）共用
    "common.ok": {"zh": "确定", "en": "OK"},
    "common.cancel": {"zh": "取消", "en": "Cancel"},
    "common.delete": {"zh": "删除", "en": "Delete"},
    "common.clear": {"zh": "清空", "en": "Clear"},
    "common.replace": {"zh": "替换", "en": "Replace"},
    "icc.title": {"zh": "ICC 滤镜", "en": "ICC Filter"},
    "icc.subtitle": {
        "zh": "管理 ICC 色彩配置文件：加入文件库后可一键应用 / 取消 / 删除；也可在下方直接选一个作为当前配置。",
        "en": "Manage ICC color profiles: add them to the library to apply / cancel / delete with one click, or pick one below as the current profile.",
    },
    "icc.basic_card": {"zh": "系统默认 ICC", "en": "System Default ICC"},
    "icc.basic_hint": {
        "zh": "记录本机的原始色彩配置，只作记录、不会被自动应用。"
              "记错了可以用「用当前配置」或「选择文件…」改；点「恢复为默认」可改回它。",
        "en": "A record of this machine's original color profile. It is never applied "
              "automatically. If it was recorded wrong, use \"Use current\" or "
              "\"Choose file…\" to fix it; \"Restore default\" switches back to it.",
    },
    "icc.default.none": {
        "zh": "还没有记录（读不到显示器关联项）。点「重新检测」再试一次。",
        "en": "Not recorded yet (could not read the display association). "
              "Click Detect again to retry.",
    },
    "icc.default.empty": {
        "zh": "这台机器原本没有给显示器挂任何 ICC 配置文件。",
        "en": "This machine had no ICC profile attached to the display.",
    },
    "icc.default.found": {
        "zh": "默认：{names}（记录于 {time}）",
        "en": "Default: {names} (recorded {time})",
    },
    "icc.default.restore": {"zh": "恢复为默认", "en": "Restore default"},
    "icc.default.use_current": {"zh": "用当前配置", "en": "Use current"},
    "icc.default.pick": {"zh": "选择文件…", "en": "Choose file…"},
    "icc.default.updated": {"zh": "默认 ICC 已更新", "en": "Default ICC updated"},
    "icc.default.pick_fail": {"zh": "没能设置默认 ICC", "en": "Could not set default ICC"},
    "icc.default.no_current": {
        "zh": "读不到系统当前 ICC，请用「选择文件…」手动指定。",
        "en": "Cannot read the current system ICC; pick a file manually.",
    },
    "icc.default.detect": {"zh": "重新检测", "en": "Detect again"},
    "icc.default.is_current": {
        "zh": "当前已经在用这个配置",
        "en": "This profile is already active",
    },
    "icc.icc_ph": {
        "zh": r"例如 C:\Windows\System32\spool\drivers\color\xxx.icc",
        "en": r"e.g. C:\Windows\System32\spool\drivers\color\xxx.icc",
    },
    "icc.browse": {"zh": "浏览…", "en": "Browse…"},
    "icc.current_icc": {"zh": "当前 ICC 文件", "en": "Current ICC profile"},
    "icc.save": {"zh": "保存配置", "en": "Save Configuration"},
    "icc.lib_card": {"zh": "ICC 文件库", "en": "ICC Library"},
    "icc.lib_hint": {
        "zh": "点「添加文件」，或直接把 .icc / .icm 文件拖进本页任意位置。",
        "en": 'Click "Add File", or drag an .icc / .icm file anywhere onto this page.',
    },
    "icc.add_file": {"zh": "添加文件", "en": "Add File"},
    "icc.open_dir": {"zh": "打开目录", "en": "Open Folder"},
    "icc.pick_icc": {"zh": "选择 ICC 文件", "en": "Select ICC Profile"},
    "icc.filter_icc": {
        "zh": "色彩配置文件 (*.icc *.icm);;所有文件 (*.*)",
        "en": "Color profiles (*.icc *.icm);;All files (*.*)",
    },
    "icc.added_n": {"zh": "已加入 {n} 个 ICC 文件", "en": "Added {n} ICC file(s)"},
    "icc.none_to_add": {
        "zh": "没有可加入的 ICC 文件（格式须为 .icc / .icm）",
        "en": "No ICC files to add (format must be .icc / .icm)",
    },
    "icc.partial_fail_title": {"zh": "部分文件加入失败", "en": "Some files failed to add"},
    "icc.partial_fail_body": {
        "zh": "已加入 {added} 个；{n} 个失败：\n{detail}",
        "en": "Added {added}; {n} failed:\n{detail}",
    },
    "icc.add_fail_title": {"zh": "加入失败", "en": "Failed to add"},
    "icc.apply_fail": {"zh": "应用失败", "en": "Failed to apply"},
    "icc.cancel_fail": {"zh": "取消失败", "en": "Failed to cancel"},
    "icc.delete_fail": {"zh": "删除失败", "en": "Failed to delete"},
    "icc.saved": {"zh": "设置已保存", "en": "Settings saved"},
    "icc.active": {"zh": "应用中", "en": "Active"},
    "icc.apply": {"zh": "应用", "en": "Apply"},
    "icc.cancel": {"zh": "取消", "en": "Cancel"},
    "icc.delete": {"zh": "删除", "en": "Delete"},
    # ── 还原自己原来的 ICC（第 71 轮） ──
    "icc.restore_orig": {"zh": "还原原来的 ICC", "en": "Restore Original ICC"},
    "icc.restore_btn": {"zh": "还原", "en": "Restore"},
    "icc.restore_confirm": {
        "zh": "将把显示器的色彩配置还原成你原来的：{profiles}。\n"
              "画面颜色会立刻变化。确定继续？",
        "en": "The display colour profile will be restored to your original: "
              "{profiles}.\nOn-screen colours change immediately. Continue?",
    },
    "icc.restore_informative": {
        "zh": "这是本程序第一次改动这台机器之前记录下的配置，之后可以反复还原。",
        "en": "This is what was recorded before this program first changed "
              "anything on this machine; you can restore it again at any time.",
    },
    "icc.restore_none": {
        "zh": "还没有记录「原来的 ICC」。打开过本页后程序才会记录基线；"
              "如果配置目录里的 icc_assoc_backup.json 被删掉，也无法还原。\n"
              "可以到系统「颜色管理」里手动切回。",
        "en": "No original ICC has been recorded yet. The baseline is captured "
              "when this page is opened; if icc_assoc_backup.json was deleted "
              "from the config folder, it cannot be restored.\n"
              "You can switch back manually in Windows Color Management.",
    },
    "icc.elevated_hint": {
        "zh": "以管理员身份运行时，从资源管理器拖入文件可能被系统拦截；"
              "拖不进来就点上面的「添加文件」。",
        "en": "When running as administrator, dragging files from Explorer may "
              "be blocked by Windows; use the Add File button instead.",
    },
    "icc.curve_bad_tag": {"zh": "暗部裁切", "en": "Black crush"},
    "icc.curve_warn_title": {
        "zh": "这个 ICC 会让画面出现色带",
        "en": "This profile will cause banding",
    },
    "icc.curve_warn_body": {
        "zh": "检测到它的校准曲线有这些问题：\n\n{reasons}\n\n"
              "屏幕上的表现通常是暗部一片死黑、渐变区有条纹或颗粒感"
              "（很多人会描述成「噪点」）。\n\n"
              "这是 ICC 文件本身的数据问题，不是程序出错。仍然要应用吗？",
        "en": "Its calibration curve has these problems://n//n{reasons}//n//n"
              "On screen this usually looks like crushed blacks and grainy or "
              "banded gradients.\n\nThis is the profile's own data, not an app "
              "error. Apply anyway?",
    },
    "icc.curve_warn_ok": {"zh": "仍然应用", "en": "Apply anyway"},
    "icc.export_diag": {"zh": "导出诊断包", "en": "Export Diagnostics"},
    "icc.export_diag_tip": {
        "zh": "把环境、ICC 关联、显卡曲线、profile 曲线、日志和一张截图打成一个 zip，"
              "遇到画面异常时发回来定位",
        "en": "Bundles environment, ICC associations, GPU curve, profile curves, "
              "logs and a screenshot into one zip for troubleshooting",
    },
    "icc.diag_saved": {
        "zh": "诊断包已保存到：\n{path}\n\n文件夹已经打开，把整个 zip 发回来即可。",
        "en": "Diagnostics saved to://n{path}//n//nThe folder is open; send the whole zip back.",
    },
    "icc.diag_fail": {"zh": "导出失败", "en": "Export failed"},
    "icc.restore_confirm_empty": {
        "zh": "这台机器原本没有给显示器设过 ICC，所以「原来的配置」是：\n"
              "不加载任何 ICC 文件，用系统默认色彩。\n"
              "还原后画面会立刻变化。确定继续？",
        "en": "This machine never had an ICC profile set for the display, so "
              "\"the original\" means: no profile at all, system default colour.\n"
              "The screen changes immediately. Continue?",
    },
    "icc.restore_fail": {"zh": "还原失败", "en": "Restore failed"},
    "icc.curve_dev": {
        "zh": "校准曲线 · 改动 {n}%",
        "en": "Calibration curve · {n}% shift",
    },
    "icc.no_curve": {
        "zh": "无校准曲线 · 应用后画面不会变",
        "en": "No calibration curve · screen won't change",
    },
    "icc.undo_last": {"zh": "撤销上一次应用", "en": "Undo Last Apply"},
    "icc.undo_btn": {"zh": "撤销", "en": "Undo"},
    "icc.undo_confirm": {
        "zh": "退回到上一次应用 ICC 之前的状态。\n"
              "如果刚应用完画面不对，用这个一步回滚。确定继续？",
        "en": "Go back to the state right before the last ICC was applied.\n"
              "Use this to roll back in one step if the screen looks wrong. "
              "Continue?",
    },
    # ── 选择性恢复对话框 ──
    "recovery.title": {"zh": "恢复系统设置", "en": "Restore System Settings"},
    "recovery.info": {
        "zh": "检测到上次运行时有未恢复的系统设置\n"
              "（可能因为软件异常退出）。\n\n"
              "勾选要恢复的具体项，未勾选的会保留；\n"
              "或选择「全部恢复」/「放弃恢复」。",
        "en": "Unrestored system settings were detected from the last run\n"
              "(the app may have exited unexpectedly).\n\n"
              "Check the items to restore; unchecked ones are kept;\n"
              'or choose "Restore All" / "Discard".',
    },
    "recovery.select_all": {"zh": "全选", "en": "Select All"},
    "recovery.select_none": {"zh": "全不选", "en": "Select None"},
    "recovery.restore_selected": {"zh": "恢复选中项", "en": "Restore Selected"},
    "recovery.restore_all": {"zh": "全部恢复", "en": "Restore All"},
    "recovery.discard": {"zh": "放弃恢复", "en": "Discard"},
    "recovery.later": {"zh": "稍后处理", "en": "Later"},
    "recovery.no_prompt": {
        "zh": "以后不再弹出这个提示",
        "en": "Don't show this prompt again",
    },
    "recovery.no_prompt_tip": {
        "zh": "之后仍可在「全局设置 → 系统恢复」里点「立即检查」手动处理。",
        "en": "You can still check manually in Global Settings → System restore.",
    },
    "recovery.no_selection_title": {"zh": "未选择", "en": "Nothing selected"},
    "recovery.no_selection_body": {
        "zh": "请至少勾选一项要恢复的设置。",
        "en": "Please check at least one setting to restore.",
    },
    "recovery.confirm_title": {"zh": "确认恢复", "en": "Confirm Restore"},
    "recovery.confirm_body": {
        "zh": "确定要恢复以下 {n} 项设置吗？\n\n{names}",
        "en": "Restore the following {n} item(s)?\n\n{names}",
    },
    "recovery.confirm_all_title": {"zh": "确认全部恢复", "en": "Confirm Restore All"},
    "recovery.confirm_all_body": {
        "zh": "确定要恢复全部待恢复的系统设置吗？",
        "en": "Restore all pending system settings?",
    },
    "recovery.confirm_discard_title": {"zh": "确认放弃", "en": "Confirm Discard"},
    "recovery.confirm_discard_body": {
        "zh": "放弃后，这些设置将不会被自动恢复（需你手动改回）。确定吗？",
        "en": "After discarding, these settings won't be restored automatically "
              "(you'll need to revert them manually). Continue?",
    },
    "recovery.item_fmt": {
        "zh": "{kind}（{name}）：{desc}",
        "en": "{kind} ({name}): {desc}",
    },
    "recovery.item_name_fmt": {
        "zh": "· {kind}（{name}）",
        "en": "· {kind} ({name})",
    },
    # ── 运行中程序扫描对话框 ──
    "scan.title": {"zh": "选择要监控的程序", "en": "Choose a Program to Watch"},
    "scan.subtitle": {
        "zh": "按任务管理器的顺序排的：最前台的应用在最上面，下面是后台程序，再下面是装过的。"
              "「前台」= 当前焦点窗口，「可见」= 窗口还在屏幕上但没焦点。"
              "列表每秒更新状态；新开或关掉的程序按「刷新」重新排。",
        "en": "Ordered like Task Manager: the app in front comes first, then "
              "background programs, then installed ones. Pick the one you "
              "recognize — no file name needed.",
    },
    "scan.search_ph": {
        "zh": "搜索程序名，如 steam、崩坏、壁纸…（可留空看全部）",
        "en": "Search by name, e.g. steam, cyberpunk… (leave empty for all)",
    },
    "scan.badge.running": {"zh": "运行中", "en": "Running"},
    "scan.badge.foreground": {"zh": "前台", "en": "Foreground"},
    "scan.badge.visible": {"zh": "可见", "en": "On screen"},
    "scan.badge.minimized": {"zh": "已最小化", "en": "Minimized"},
    "scan.badge.exited": {"zh": "已退出", "en": "Exited"},
    "scan.refresh_pending": {"zh": "刷新 · {n} 个变动", "en": "Refresh · {n} changed"},
    "scan.badge.installed": {"zh": "已安装", "en": "Installed"},
    "scan.refresh": {"zh": "刷新", "en": "Refresh"},
    "scan.refreshed": {"zh": "已刷新 {time}", "en": "Refreshed {time}"},
    "scan.refresh_tip": {
        "zh": "重新扫描正在运行的程序和已安装列表（F5）",
        "en": "Rescan running programs and the installed list (F5)",
    },
    "scan.detail_display": {"zh": "显示名：{display}", "en": "Display name: {display}"},
    "scan.cancel": {"zh": "取消", "en": "Cancel"},
    "scan.use_this": {"zh": "选这个", "en": "Use This"},
    "scan.no_match": {"zh": "（没有匹配的程序）", "en": "(No matching programs)"},
    "scan.dir_unreadable": {"zh": "（路径无法读取）", "en": "(Path unreadable)"},
    "scan.dir_unreadable_short": {"zh": "无法读取", "en": "Unreadable"},
    "scan.detail_name": {"zh": "程序名：{name}", "en": "Name: {name}"},
    "scan.detail_path": {"zh": "所在位置：{path}", "en": "Location: {path}"},
    "scan.detail_title": {"zh": "窗口标题：{title}", "en": "Window title: {title}"},
    "scan.detail_inaccessible": {
        "zh": "⚠ 该程序路径读不到（可能权限不足）。选它只会填程序名；建议改用「浏览」选文件，检测更可靠。",
        "en": "⚠ The program path can't be read (possibly insufficient permission). "
              'Selecting it only fills the name; using "Browse" to pick the file '
              "is more reliable.",
    },
    "scan.scan_failed": {
        "zh": "扫描失败：{e}。可以改用右侧「浏览」手动选择程序文件。",
        "en": 'Scan failed: {e}. You can use "Browse" on the right to pick the program file manually.',
    },
    # ── 第 202 轮：后台扫描 / 主题切换加载提示 ──
    "scan.loading": {"zh": "正在扫描程序列表…", "en": "Scanning programs…"},
    "theme.switching": {"zh": "正在切换主题…", "en": "Switching theme…"},
    # ── 实用工具页 ──
    "tools.title": {"zh": "实用工具", "en": "Utilities"},
    "tools.subtitle": {
        "zh": "辅助工具都在这里 · 点卡片进入详情",
        "en": "All helper tools live here · click a card for details",
    },
    "tools.back": {"zh": "← 返回", "en": "← Back"},
    "tools.detail.shutdown": {
        "zh": "定时关机 / 取消关机",
        "en": "Timed Shutdown / Cancel",
    },
    "tools.detail.memory": {
        "zh": "内存工作集回收",
        "en": "Working-Set Cleanup",
    },
    "tools.detail.monitor": {"zh": "监视器开关", "en": "Monitor On/Off"},
    "tools.detail.power": {"zh": "电源计划", "en": "Power Plans"},
    "tools.detail.timesync": {"zh": "系统时间同步", "en": "System Time Sync"},
    "tools.card.timesync": {"zh": "时间同步", "en": "Time Sync"},
    "tools.card.timesync_sub": {
        "zh": "与 Windows 时间服务同步",
        "en": "Sync with the Windows time service",
    },
    "tools.timesync.current": {
        "zh": "当前系统时间：{now}",
        "en": "Current system time: {now}",
    },
    "tools.timesync.last_none": {
        "zh": "上次同步：尚未同步过",
        "en": "Last sync: never synced yet",
    },
    "tools.timesync.last": {
        "zh": "上次同步：{ts}　{result}",
        "en": "Last sync: {ts}　{result}",
    },
    "tools.timesync.res_ok": {
        "zh": "已同步（{method}，偏差 {offset}）",
        "en": "Synced ({method}, offset {offset})",
    },
    "tools.timesync.res_accurate": {
        "zh": "已准确（偏差 {offset}）",
        "en": "Already accurate (offset {offset})",
    },
    "tools.timesync.res_fail": {"zh": "失败", "en": "Failed"},
    "tools.timesync.res_fail_fmt": {
        "zh": "失败（{reason}）", "en": "Failed ({reason})",
    },
    "tools.timesync.res_no_admin": {
        "zh": "需要管理员权限", "en": "Administrator required",
    },
    "tools.timesync.res_no_admin_fmt": {
        "zh": "需要管理员权限（偏差 {offset}）",
        "en": "Administrator required (offset {offset})",
    },
    "tools.timesync.res_blocked": {
        "zh": "被安全闸门拦下", "en": "Blocked by safety gate",
    },
    "tools.timesync.res_blocked_fmt": {
        "zh": "被安全闸门拦下（偏差 {offset}）",
        "en": "Blocked by safety gate (offset {offset})",
    },
    "tools.timesync.method.w32tm": {
        "zh": "Windows 时间服务", "en": "Windows Time Service",
    },
    "tools.timesync.method.sntp": {"zh": "SNTP", "en": "SNTP"},
    "tools.timesync.sync": {"zh": "立即同步", "en": "Sync Now"},
    "tools.timesync.busy": {"zh": "● 正在同步…", "en": "● Syncing…"},
    "tools.timesync.auto": {
        "zh": "启动时自动同步", "en": "Sync automatically at startup",
    },
    "tools.timesync.hint": {
        "zh": "优先通过 Windows 时间服务（w32tm）同步，失败时回退 SNTP / "
              "HTTPS 校时。偏差超过 50 毫秒才写入，写入后读回校验；"
              "修改系统时间需要管理员权限。",
        "en": "Syncs via the Windows Time service (w32tm) first, falling "
              "back to SNTP / HTTPS. Writes only when the drift exceeds "
              "50 ms and verifies the result afterwards; administrator "
              "rights are required to change the system time.",
    },
    "tools.card.shutdown": {"zh": "定时关机", "en": "Timed Shutdown"},
    "tools.card.shutdown_sub": {
        "zh": "到点自动关机 / 取消关机",
        "en": "Auto shutdown at a set time / cancel it",
    },
    "tools.card.memory": {"zh": "内存回收", "en": "Memory Cleanup"},
    "tools.card.memory_sub": {
        "zh": "回收进程工作集，释放内存",
        "en": "Reclaim working sets to free memory",
    },
    "tools.card.monitor": {"zh": "监视器开关", "en": "Monitor On/Off"},
    "tools.card.monitor_sub": {
        "zh": "启用 / 禁用监视器设备",
        "en": "Enable / disable the monitor device",
    },
    "tools.card.winupdate": {"zh": "Windows 更新", "en": "Windows Update"},
    "tools.card.winupdate_sub": {
        "zh": "停止自动更新 / 随时恢复",
        "en": "Pause automatic updates / resume anytime",
    },
    "tools.detail.winupdate": {"zh": "Windows 更新", "en": "Windows Update"},
    "tools.card.vibrance": {"zh": "数字振动", "en": "Digital Vibrance"},
    "tools.card.vibrance_sub": {"zh": "调整 NVIDIA 画面饱和度", "en": "Adjust NVIDIA saturation"},
    "tools.detail.vibrance": {"zh": "数字振动", "en": "Digital Vibrance"},
    "tools.winupdate.info": {
        "zh": "停止后系统不再自动下载和安装更新，直到你点「恢复更新」。"
              "改的是更新服务和组策略，可逆，不删任何文件、不清更新缓存。"
              "需要管理员权限。",
        "en": "While stopped, Windows will not download or install updates until you "
              "resume. It only changes update services and policy, fully reversible, "
              "and never deletes files or the update cache. Administrator required.",
    },
    "tools.winupdate.stop": {"zh": "停止自动更新", "en": "Stop updates"},
    "tools.winupdate.resume": {"zh": "恢复自动更新", "en": "Resume updates"},
    "tools.winupdate.busy": {"zh": "正在{action}…", "en": "{action}…"},
    "tools.winupdate.state_stopped": {
        "zh": "已停止：系统不会自动下载安装更新",
        "en": "Stopped: Windows will not download or install updates",
    },
    "tools.winupdate.state_partial": {
        "zh": "部分生效：建议点一次「恢复」再重新停止",
        "en": "Partially applied: resume once, then stop again",
    },
    "tools.winupdate.state_on": {
        "zh": "未停止：系统会按计划自动更新",
        "en": "Active: Windows updates on its own schedule",
    },
    "tools.winupdate.ok_stop": {"zh": "已停止自动更新", "en": "Updates stopped"},
    "tools.winupdate.ok_resume": {"zh": "已恢复自动更新", "en": "Updates resumed"},
    "tools.winupdate.already": {"zh": "本来就是停止状态", "en": "Already stopped"},
    "tools.winupdate.need_admin": {
        "zh": "需要管理员权限：请先在「全局设置」里点「以管理员重启」，再回来操作。",
        "en": "Administrator required: use \"Relaunch as administrator\" in Settings first.",
    },
    "tools.winupdate.partial": {
        "zh": "部分项目没改成功（{items}），可能被系统保护策略拦住了。",
        "en": "Some items could not be changed ({items}); system protection may block them.",
    },
    "tools.winupdate.failed": {"zh": "操作没完成，请稍后重试。", "en": "Failed, please retry."},
    "tools.card.power": {"zh": "电源计划", "en": "Power Plans"},
    "tools.card.power_sub": {
        "zh": "切换 / 恢复系统电源计划",
        "en": "Switch / restore system power plans",
    },
    "tools.status.idle": {"zh": "● 空闲", "en": "● Idle"},
    # ── 实用工具：定时关机 ──
    "tools.shutdown.warn_title": {
        "zh": "⚠ 使用前请确认",
        "en": "⚠ Please read before use",
    },
    "tools.shutdown.warn_text": {
        "zh": "定时关机会关闭正在运行的程序，未保存的工作可能丢失"
              "（系统使用强制关机参数，来不及保存的文档不会弹出保存提示）。\n"
              "请先保存好文件再安排关机。本软件不会提权，也不会去结束其它进程。",
        "en": "A timed shutdown closes running programs, so unsaved work may be "
              "lost (the system uses forced-shutdown flags, so open documents "
              "won't prompt you to save).\nSave your files before scheduling it. "
              "This app does not elevate privileges and does not end other "
              "processes.",
    },
    "tools.shutdown.pick_title": {"zh": "选择关机时间", "en": "Choose Shutdown Time"},
    "tools.shutdown.custom_label": {"zh": "自定义分钟数", "en": "Custom minutes"},
    "tools.shutdown.range": {
        "zh": "可填 {low} - {high} 分钟（最长 7 天）",
        "en": "Enter {low} - {high} minutes (up to 7 days)",
    },
    "tools.shutdown.status_title": {"zh": "当前状态", "en": "Current Status"},
    "tools.shutdown.status_none": {
        "zh": "● 本软件没有记录待执行的关机计划",
        "en": "● This app has no pending shutdown record",
    },
    "tools.shutdown.detail_none_init": {
        "zh": "本软件只能看到自己安排的关机计划；系统重启或本软件重启后，"
              "这条记录会丢失，此时看不到计划并不代表系统里没有被别处安排的关机。",
        "en": "This app only sees the shutdown it scheduled itself; that record "
              "is lost after a system or app restart, so seeing no plan here "
              "does not mean nothing was scheduled elsewhere.",
    },
    "tools.shutdown.schedule": {"zh": "安排关机", "en": "Schedule Shutdown"},
    "tools.shutdown.cancel": {"zh": "取消关机", "en": "Cancel Shutdown"},
    "tools.shutdown.clear": {"zh": "清除本地记录", "en": "Clear Local Record"},
    "tools.shutdown.clear_tip": {
        "zh": "只清除本软件保存的过期/无效记录，不运行任何系统命令，"
              "也不会取消 Windows 里可能存在的关机。",
        "en": "Clears only this app's own expired/invalid record. It runs no "
              "system command and does not cancel any shutdown that may exist "
              "in Windows.",
    },
    # ── 实用工具：内存回收 ──
    "tools.memory.info": {
        "zh": "请求系统回收各进程占用的内存工作集：不结束进程、不改任何持久设置，"
              "不承诺提升帧率（个别程序可能短暂卡顿后自行恢复）。",
        "en": "Asks Windows to trim the working set of each process: no process "
              "is killed, no persistent setting is changed, and no FPS gain is "
              "promised (some apps may stutter briefly, then recover).",
    },
    "tools.memory.idle": {
        "zh": "● 点击「立即回收」释放内存",
        "en": '● Click "Reclaim Now" to free memory',
    },
    "tools.memory.reclaim": {"zh": "立即回收", "en": "Reclaim Now"},
    "tools.memory.read_fail": {
        "zh": "● 读取内存占用失败：{e}",
        "en": "● Failed to read memory usage: {e}",
    },
    "tools.memory.current": {
        "zh": "● 当前内存占用 {detail}",
        "en": "● Current memory usage {detail}",
    },
    "tools.memory.busy": {"zh": "● 正在回收…", "en": "● Reclaiming…"},
    "tools.memory.done": {"zh": "● {msg}", "en": "● {msg}"},
    "tools.memory.worker_fail": {"zh": "回收失败：{e}", "en": "Reclaim failed: {e}"},
    # ── 实用工具：监视器开关 ──
    "tools.monitor.info": {
        "zh": "一键启用 / 禁用全部监视器设备。⚠ 风险较高：「一键全关」会让所有屏幕"
              "同时黑屏，且没有可靠原状态可读回，因此执行前请先保存好工作。"
              "需要以管理员身份运行本软件。演练模式下只会模拟、不会改动你的电脑。",
        "en": "One-click enable / disable ALL monitor devices. ⚠ Risky: 'Turn All "
              "Off' blacks out every screen at once and the original state cannot "
              "be read back, so save your work first. Run this app as administrator. "
              "In dry-run mode it only simulates and changes nothing on your PC.",
    },
    "tools.monitor.idle": {
        "zh": "● 点击下方按钮执行监视器一键全开 / 全关",
        "en": "● Click a button to turn all monitors on / off",
    },
    "tools.monitor.all_on": {"zh": "一键全开", "en": "Turn All On"},
    "tools.monitor.all_off": {"zh": "一键全关", "en": "Turn All Off"},
    "tools.monitor.busy": {
        "zh": "● 正在{action}…",
        "en": "● {action}…",
    },
    # ── 实用工具：电源计划 ──
    "tools.power.info": {
        "zh": "切换系统电源计划：高性能计划可能让 CPU / 显卡更费电、更烫、风扇更响，"
              "还可能与电脑厂商自带的电源管理软件冲突，不保证游戏更流畅。"
              "本机若装有第三方计划，会被保留、内部参数不会被改动。"
              "切换前会记录当前计划，可随时「恢复原计划」。\n"
              "下方还可锁定计划防止被误改、一键应用常用预设。",
        "en": "Switch the system power plan: High Performance may draw more "
              "power, run hotter and spin the fans louder, can conflict with the "
              "vendor's own power software, and does not guarantee smoother "
              "gameplay. Third-party plans on this PC are kept and their "
              "internal settings are left alone. The current plan is recorded "
              "before switching, so you can restore it anytime.\nBelow you can "
              "also lock plans against accidental changes and apply a preset in "
              "one click.",
    },
    "tools.power.current_checking": {
        "zh": "当前活动：检测中…",
        "en": "Active: detecting…",
    },
    "tools.power.current": {"zh": "当前活动：{name}", "en": "Active: {name}"},
    "tools.power.unreadable": {"zh": "无法读取", "en": "unreadable"},
    "tools.power.combo_ph": {
        "zh": "请选择要切换到的电源计划…",
        "en": "Select a power plan to switch to…",
    },
    "tools.power.apply": {"zh": "应用所选计划", "en": "Apply Selected Plan"},
    "tools.power.restore": {"zh": "恢复原计划", "en": "Restore Original Plan"},
    "tools.power.lock_card": {
        "zh": "锁定 / 解锁电源计划",
        "en": "Lock / Unlock Power Plans",
    },
    "tools.power.lock_unknown": {
        "zh": "● 锁定状态：未检测",
        "en": "● Lock state: not checked",
    },
    "tools.power.lock": {"zh": "锁定电源计划", "en": "Lock Power Plans"},
    "tools.power.unlock": {"zh": "解锁电源计划", "en": "Unlock Power Plans"},
    "tools.power.lock_hint": {
        "zh": "锁定后本软件不再切换 / 克隆电源计划，避免被误改。",
        "en": "While locked, this app will not switch / clone power "
              "plans, so they cannot be changed by accident.",
    },
    "tools.power.lock_on": {
        "zh": "● 已锁定：本软件不会切换 / 克隆电源计划",
        "en": "● Locked: this app will not switch / clone power plans",
    },
    "tools.power.lock_hint_on": {
        "zh": "已锁定，解锁后可修改（切换 / 克隆 / 恢复都需先解锁）",
        "en": "Locked — unlock first to change anything (switch / clone "
              "/ restore all require unlocking)",
    },
    "tools.power.lock_off": {
        "zh": "● 未锁定：可正常切换 / 预设",
        "en": "● Unlocked: switching / presets all available",
    },
    "tools.power.locked_plain": {
        "zh": "电源计划已锁定，解锁后可修改",
        "en": "Power plans are locked; unlock first",
    },
    "tools.power.locked_dot": {
        "zh": "● 电源计划已锁定，解锁后可修改",
        "en": "● Power plans are locked; unlock first",
    },
    "tools.power.no_target": {
        "zh": "● 未选择目标电源计划",
        "en": "● No target power plan selected",
    },
    "tools.power.cancel_switch": {
        "zh": "● 已取消，未切换电源计划",
        "en": "● Cancelled; the power plan was not switched",
    },
    "tools.power.cancel_restore": {
        "zh": "● 已取消，未恢复电源计划",
        "en": "● Cancelled; the power plan was not restored",
    },
    "tools.power.cancel_lock": {
        "zh": "● 已取消，未锁定",
        "en": "● Cancelled; not locked",
    },
    "tools.power.cancel_create": {
        "zh": "已取消，未创建",
        "en": "Cancelled; nothing created",
    },
    "tools.power.cancel_rename": {
        "zh": "已取消，未重命名",
        "en": "Cancelled; not renamed",
    },
    "tools.power.cancel_preset": {
        "zh": "已取消，未应用预设",
        "en": "Cancelled; no preset applied",
    },
    "tools.power.confirm_switch_title": {
        "zh": "确认切换电源计划",
        "en": "Confirm Power Plan Switch",
    },
    "tools.power.confirm_switch_body": {
        "zh": "将把当前电源计划切换为：\n{name}\n\n"
              "高性能计划可能更费电、更烫、风扇更响，还可能与电脑厂商自带的电源管理软件冲突，"
              "不保证游戏更流畅。这个操作只切换计划，不会改动任何计划内部的设置。",
        "en": "The active power plan will be switched to:\n{name}\n\n"
              "High Performance may draw more power, run hotter and spin the "
              "fans louder, can conflict with the vendor's power software, and "
              "does not guarantee smoother gameplay. This only switches the "
              "plan; no settings inside any plan are changed.",
    },
    "tools.power.confirm_switch_ok": {"zh": "切换计划", "en": "Switch Plan"},
    "tools.power.result_switch": {"zh": "切换电源计划", "en": "Switch Power Plan"},
    "tools.power.confirm_restore_title": {
        "zh": "确认恢复电源计划",
        "en": "Confirm Power Plan Restore",
    },
    "tools.power.confirm_restore_body": {
        "zh": "将把电源计划恢复为本软件记录的原始活动计划。",
        "en": "The power plan will be restored to the original active plan "
              "recorded by this app.",
    },
    "tools.power.confirm_restore_ok": {"zh": "确认恢复", "en": "Confirm"},
    "tools.power.result_restore": {"zh": "恢复电源计划", "en": "Restore Power Plan"},
    "tools.power.confirm_lock_title": {
        "zh": "确认锁定电源计划",
        "en": "Confirm Locking Power Plans",
    },
    "tools.power.confirm_lock_body": {
        "zh": "锁定后，本软件将不再切换 / 克隆电源计划，"
              "避免正在游戏或渲染时被误改。\n解锁随时可以，不会改动任何计划。",
        "en": "While locked, this app will not switch / clone power "
              "plans, so they cannot be changed by accident during a game or a "
              "render.\nYou can unlock anytime; no plan is modified.",
    },
    "tools.power.confirm_lock_ok": {"zh": "锁定", "en": "Lock"},
    "tools.power.confirm_lock_info": {
        "zh": "锁定状态只记录在本软件里，不改动任何电源计划本身。",
        "en": "The lock is only recorded inside this app; no power plan itself "
              "is modified.",
    },
    "tools.power.preset_card": {"zh": "常用预设", "en": "Presets"},
    "tools.power.preset_hint": {
        "zh": "一键应用内置常用方案。每项的副作用都写在下面，看完再决定；"
              "本机没有对应计划时会如实说明，不会假装成功。",
        "en": "Apply a built-in preset in one click. Each one's side effects are "
              "listed below — read them first. If this PC lacks the plan, that is "
              "stated honestly instead of faking success.",
    },
    "tools.power.preset_ph": {"zh": "请选择常用方案…", "en": "Select a preset…"},
    "tools.power.preset_desc_ph": {
        "zh": "选择上方方案后，这里会显示它适合谁、有什么副作用。",
        "en": "Pick a preset above and this area explains who it suits and what "
              "side effects it has.",
    },
    "tools.power.preset_apply": {"zh": "应用预设", "en": "Apply Preset"},
    "tools.power.pick_preset": {
        "zh": "请先选择一个常用方案",
        "en": "Select a preset first",
    },
    "tools.power.side_effects": {"zh": "⚠ 副作用：{text}", "en": "⚠ Side effects: {text}"},
    "tools.power.preset_extra": {
        "zh": "\n（会先克隆「高性能」为新计划再切换，原计划保留）",
        "en": "\n(High Performance is cloned into a new plan first, then "
              "switched to; the original plan is kept)",
    },
    "tools.power.confirm_preset_title": {
        "zh": "确认应用预设「{name}」",
        "en": 'Confirm Applying Preset "{name}"',
    },
    "tools.power.confirm_preset_body": {
        "zh": "{desc}\n\n⚠ 副作用：{side}{extra}",
        "en": "{desc}\n\n⚠ Side effects: {side}{extra}",
    },
    "tools.power.confirm_preset_info": {
        "zh": "应用后当前计划会被记住，可随时在本页「恢复原计划」。",
        "en": "The current plan is remembered and can be restored here anytime "
              "with Restore Original Plan.",
    },
    # ── 实用工具：关机流程与状态 ──
    "tools.common.confirm_info": {
        "zh": "修改前会自动记录原值，可随时在本页恢复；不保证提升帧率。",
        "en": "Original values are recorded before changes and can be restored on "
              "this page anytime; no FPS gain is guaranteed.",
    },
    "tools.common.cancel": {"zh": "取消", "en": "Cancel"},
    "tools.duration_hours": {"zh": "{n} 小时", "en": "{n} h"},
    "tools.duration_minutes": {"zh": "{n} 分钟", "en": "{n} min"},
    "tools.status.selected": {
        "zh": "● 已选择 {text}后关机",
        "en": "● Selected: shut down in {text}",
    },
    "tools.status.custom": {"zh": "● 使用自定义时间", "en": "● Using custom time"},
    "tools.status.running": {"zh": "● 正在执行…", "en": "● Running…"},
    "tools.status.scheduled": {"zh": "● 已安排关机", "en": "● Shutdown scheduled"},
    "tools.status.schedule_fail": {
        "zh": "● 安排关机失败",
        "en": "● Failed to schedule shutdown",
    },
    "tools.status.cancelled": {"zh": "● 已取消关机", "en": "● Shutdown cancelled"},
    "tools.status.cancel_fail": {
        "zh": "● 取消关机失败",
        "en": "● Failed to cancel shutdown",
    },
    "tools.status.cancelled_op": {
        "zh": "● 已取消本次操作",
        "en": "● Operation cancelled",
    },
    "tools.status.cancelled_schedule": {
        "zh": "● 已取消，未安排关机",
        "en": "● Cancelled; nothing was scheduled",
    },
    "tools.status.record_cleared": {
        "zh": "● 已清除本地记录",
        "en": "● Local record cleared",
    },
    "tools.status.record_clear_fail": {
        "zh": "● 清除本地记录失败",
        "en": "● Failed to clear local record",
    },
    "tools.err.bad_time_title": {"zh": "时间无效", "en": "Invalid Time"},
    "tools.err.pick_time": {
        "zh": "请先选择一个常用时间，或输入自定义分钟数。",
        "en": "Pick a preset time first, or enter custom minutes.",
    },
    "tools.err.need_clear_title": {
        "zh": "请先清除本地记录",
        "en": "Clear the Local Record First",
    },
    "tools.err.need_clear_body": {
        "zh": "本软件保存有一条已过期或无效的关机记录。\n\n"
              "请先点「清除本地记录」把它删掉（不会运行任何系统命令），"
              "再安排新的关机计划。",
        "en": "This app holds an expired or invalid shutdown record.\n\n"
              'Click "Clear Local Record" to delete it first (that runs no system '
              "command), then schedule a new one.",
    },
    "tools.err.pending_title": {
        "zh": "已有待执行的计划",
        "en": "A Pending Shutdown Exists",
    },
    "tools.err.pending_body": {
        "zh": "本软件已经记录了一条待执行的关机计划。\n\n"
              "系统的关机计划同时只能存在一条，继续安排会用新的时间覆盖它。\n"
              "请先「取消关机」，或确认就是要改为新的时间。",
        "en": "This app already records a pending shutdown.\n\n"
              "Windows keeps only one shutdown at a time; scheduling again "
              "overwrites it with the new time.\n"
              'Click "Cancel Shutdown" first, or confirm you want the new time.',
    },
    "tools.confirm.schedule_title": {
        "zh": "确认安排关机",
        "en": "Confirm Shutdown",
    },
    "tools.confirm.schedule_body": {
        "zh": "确定要在 {text}后关机吗？\n\n计划执行时间：{time}",
        "en": "Shut down in {text}?\n\nScheduled time: {time}",
    },
    "tools.confirm.schedule_info": {
        "zh": "届时电脑会自动关机：\n"
              "· 正在运行的程序会被关闭，未保存的工作可能丢失；\n"
              "· 系统使用强制关机参数，不会逐个弹窗提醒保存；\n"
              "· 计划交给 Windows 执行，本软件退出也不会取消它。\n\n"
              "想反悔随时可以回到本页点「取消关机」。",
        "en": "The PC will shut down automatically:\n"
              "· Running programs are closed and unsaved work may be lost;\n"
              "· The system uses forced-shutdown flags and won't prompt each app to save;\n"
              "· Windows runs the schedule, so quitting this app won't cancel it.\n\n"
              'Changed your mind? Come back to this page and click "Cancel Shutdown".',
    },
    "tools.confirm.schedule_ok": {"zh": "确认安排关机", "en": "Schedule Shutdown"},
    "tools.confirm.cancel_title": {
        "zh": "确认取消关机",
        "en": "Confirm Cancelling Shutdown",
    },
    "tools.confirm.cancel_body_plan": {
        "zh": "将调用 Windows 的取消关机命令（shutdown /a），取消计划在 {time} 的关机。",
        "en": "This calls the Windows abort command (shutdown /a) to cancel the "
              "shutdown scheduled for {time}.",
    },
    "tools.confirm.cancel_body_none": {
        "zh": "本软件**没有记录**待执行的关机计划。\n"
              "本软件只能看到自己安排的计划，这不代表系统里没有被别处安排的关机。\n\n"
              "仍然要调用 Windows 的取消关机命令（shutdown /a）吗？",
        "en": "This app **has no record** of a pending shutdown.\n"
              "It only sees what it scheduled itself, which does not prove "
              "nothing was scheduled elsewhere.\n\n"
              "Still call the Windows abort command (shutdown /a)?",
    },
    "tools.confirm.cancel_info_tail": {
        "zh": "\n\n如果系统里没有等待中的计划，命令会失败，本软件会如实报告。",
        "en": "\n\nIf Windows has no pending schedule the command fails, and this "
              "app reports that honestly.",
    },
    "tools.confirm.cancel_ok": {"zh": "确认取消关机", "en": "Cancel Shutdown"},
    "tools.confirm.cancel_back": {"zh": "返回", "en": "Back"},
    "tools.result.scheduled": {"zh": "已安排关机", "en": "Shutdown Scheduled"},
    "tools.result.schedule_fail": {
        "zh": "安排关机失败",
        "en": "Failed to Schedule Shutdown",
    },
    "tools.result.schedule_fail_extra": {
        "zh": "\n\n没有创建关机计划，系统保持原样。",
        "en": "\n\nNo shutdown was created; the system is unchanged.",
    },
    "tools.result.cancelled": {"zh": "取消关机完成", "en": "Shutdown Cancelled"},
    "tools.result.cancel_fail": {
        "zh": "取消关机失败",
        "en": "Failed to Cancel Shutdown",
    },
    "tools.result.cancel_fail_extra": {
        "zh": "\n\n可以在命令行执行 shutdown /a 查看系统给出的原因。",
        "en": "\n\nRun shutdown /a in a command prompt to see the reason Windows gives.",
    },
    "tools.result.record_cleared": {
        "zh": "清除本地记录",
        "en": "Clear Local Record",
    },
    "tools.result.record_clear_fail": {
        "zh": "清除本地记录失败",
        "en": "Failed to Clear Local Record",
    },
    "tools.show.none_detail": {
        "zh": "本软件只能看到自己安排的关机计划，并会把它保存到配置文件，"
              "正常情况下本软件重启后仍能显示。\n"
              "但本软件无法查询 Windows 里真实的关机计划：看不到计划，"
              "不代表系统里没有被别处安排的关机。",
        "en": "This app only sees the shutdown it scheduled itself and stores it "
              "in its config, so it normally survives an app restart.\n"
              "It cannot query Windows for the real schedule: seeing no plan here "
              "does not mean nothing was scheduled elsewhere.",
    },
    "tools.show.expired_title": {
        "zh": "● 计划已过期，Windows 实际状态未知",
        "en": "● Plan expired; actual Windows state unknown",
    },
    "tools.show.expired_detail": {
        "zh": "本软件记录的关机时间是 {time}，现在已经过了。\n"
              "电脑没有关机，说明它可能已被取消、被系统拒绝，或当时并未真的执行——"
              "本软件无法查询 Windows 的真实计划，这一点无法确定。\n"
              "这只是本软件保存的本地记录，不等于 Windows 里仍有待执行的关机。\n"
              "可以点「清除本地记录」把它删掉；那不会运行任何系统命令。",
        "en": "The shutdown this app recorded for {time} has already passed.\n"
              "The PC did not shut down, so it may have been cancelled, rejected "
              "by Windows, or never actually run — this app cannot query the real "
              "Windows schedule, so that cannot be determined.\n"
              "This is only the local record kept by this app; it does not mean "
              "Windows still has a pending shutdown.\n"
              'You can click "Clear Local Record" to delete it; that runs no '
              "system command.",
    },
    "tools.show.invalid_title": {
        "zh": "● 本地记录无效，Windows 实际状态未知",
        "en": "● Local record invalid; actual Windows state unknown",
    },
    "tools.show.invalid_detail": {
        "zh": "配置文件里保存的关机记录无法解析（缺少或错误的 deadline）。\n"
              "本软件无法据此判断 Windows 的实际状态，请以系统的实际行为为准。\n"
              "可以点「清除本地记录」把它删掉；那不会运行任何系统命令。",
        "en": "The shutdown record in the config cannot be parsed (missing or "
              "invalid deadline).\n"
              "This app therefore cannot tell what Windows is actually doing; "
              "trust the system's real behaviour.\n"
              'You can click "Clear Local Record" to delete it; that runs no '
              "system command.",
    },
    "tools.tick.countdown": {
        "zh": "● 距离关机还有 {duration}",
        "en": "● Shutting down in {duration}",
    },
    "tools.tick.detail": {
        "zh": "计划执行时间：{time}",
        "en": "Scheduled time: {time}",
    },
    "tools.tick.detail_suffix": {"zh": "（{text}）", "en": " ({text})"},
    "tools.tick.detail_tail": {
        "zh": "\n计划由 Windows 执行，本软件退出后依然有效，"
              "要取消请回到本页点「取消关机」。\n"
              "以上是本软件记录的计划；本软件无法确认 Windows 当前是否仍有该计划，"
              "也不会自动去查询或执行任何命令。",
        "en": "\nWindows runs the schedule, so it stays valid after this app "
              "quits; to cancel it, come back here and click \"Cancel Shutdown\".\n"
              "The above is this app's own record; it cannot confirm whether "
              "Windows still holds that schedule, and never queries or runs "
              "anything on its own.",
    },
    # ── 导入配置预览对话框 ──
    "imp.title": {"zh": "导入自动化配置", "en": "Import Automation Config"},
    "imp.subtitle": {
        "zh": "格式版本 {ver} · 导出时间 {time} · 文件内 {count} 条规则",
        "en": "Format v{ver} · exported {time} · {count} rule(s) in file",
    },
    "imp.unknown": {"zh": "未知", "en": "unknown"},
    "imp.policy_label": {
        "zh": "与现有规则重名时：",
        "en": "When a name already exists:",
    },
    "imp.policy_rename": {"zh": "自动重命名（安全）", "en": "Auto-rename (safe)"},
    "imp.policy_skip": {"zh": "跳过重名规则", "en": "Skip duplicates"},
    "imp.policy_overwrite": {"zh": "覆盖同名规则", "en": "Overwrite same-name rules"},
    "imp.cancel": {"zh": "取消", "en": "Cancel"},
    "imp.import": {"zh": "导入", "en": "Import"},
    "imp.summary": {
        "zh": "新增 {new} 条 · 重命名 {rename} 条 · 覆盖 {overwrite} 条 · 跳过 {skip} 条",
        "en": "{new} new · {rename} renamed · {overwrite} overwritten · {skip} skipped",
    },
    "imp.nothing_importable": {
        "zh": "· 按当前策略没有可导入的规则（全部被跳过）",
        "en": "· Nothing importable under this policy (everything is skipped)",
    },
    "imp.status_new": {"zh": "新增", "en": "New"},
    "imp.status_rename": {"zh": "重命名导入", "en": "Imported, renamed"},
    "imp.status_overwrite": {"zh": "覆盖现有", "en": "Overwrites existing"},
    "imp.status_skip": {"zh": "跳过", "en": "Skipped"},
    "imp.status_invalid": {"zh": "不可导入", "en": "Not importable"},
    "imp.unnamed": {"zh": "未命名", "en": "Unnamed"},
    "imp.cond_start": {"zh": "目标启动时", "en": "when the target starts"},
    "imp.cond_close": {"zh": "目标关闭时", "en": "when the target closes"},
    "imp.cond_manual": {"zh": "仅手动", "en": "manual only"},
    "imp.target_sep": {"zh": "、", "en": ", "},
    "imp.targets": {
        "zh": "监控目标：{targets}    ·    {condition}",
        "en": "Targets: {targets}    ·    {condition}",
    },
    "imp.targets_none": {"zh": "（未设置）", "en": "(none set)"},
    "imp.actions": {"zh": "进入动作：{names}", "en": "Entry actions: {names}"},
    "imp.overwrite_tip": {
        "zh": "⚠ 这条会替换当前同名规则的内容（原规则会被备份文件保护）",
        "en": "⚠ This replaces the same-name rule (the original is protected by "
              "a backup file)",
    },
    "imp.confirm_title": {"zh": "确认覆盖", "en": "Confirm Overwrite"},
    "imp.confirm_body": {
        "zh": "有 {n} 条规则会覆盖当前同名规则，确定继续吗？\n"
              "导入前会自动备份当前配置文件。",
        "en": "{n} rule(s) will overwrite same-name rules. Continue?\n"
              "The current config file is backed up before importing.",
    },
    # ── 导出自动化脚本向导 ──
    "exp.title": {"zh": "导出自动化脚本", "en": "Export Automation Script"},
    "exp.subtitle": {
        "zh": "导出后双击即可运行，不需要打开 DongyuTool 主界面",
        "en": "Double-click the exported file to run it — no need to open DongyuTool",
    },
    "exp.sec_python": {
        "zh": "Python 运行环境（必装）",
        "en": "Python runtime (required)",
    },
    "exp.env_checking": {
        "zh": "正在检测 Python 运行环境…",
        "en": "Detecting Python runtime…",
    },
    "exp.env_found": {
        "zh": "✓ 已检测到 Python {version}\n{exe}",
        "en": "✓ Python {version} detected\n{exe}",
    },
    "exp.env_missing": {
        "zh": "✗ 未检测到 Python 运行环境（导出的脚本将无法运行）",
        "en": "✗ No Python runtime found (exported scripts will not run)",
    },
    "exp.btn_install": {
        "zh": "一键安装 Python（下载最新版）",
        "en": "Install Python (download latest)",
    },
    "exp.btn_reinstall": {
        "zh": "重新下载最新版 Python",
        "en": "Download the latest Python again",
    },
    "exp.env_hint": {
        "zh": "本功能（导出的监控脚本）依赖 Python 运行环境。\n"
              "请自行安装，或点击上方按钮下载并安装最新版 Python。"
              "安装时务必勾选「Add python.exe to PATH」，否则导出的脚本将无法运行。",
        "en": "The exported monitoring script needs a Python runtime.\n"
              "Install it yourself, or use the button above to download and install "
              "the latest Python. During setup make sure \"Add python.exe to PATH\" "
              "is checked, otherwise the exported script cannot run.",
    },
    "exp.sec_target": {"zh": "运行目标", "en": "Target"},
    "exp.target_title": {"zh": "目标程序", "en": "Target programs"},
    "exp.targets_none": {"zh": "未选择", "en": "None selected"},
    "exp.target_sep": {"zh": "、", "en": ", "},
    "exp.sec_interval": {"zh": "扫描间隔", "en": "Scan interval"},
    "exp.interval_suffix": {"zh": " 秒", "en": " s"},
    "exp.interval_hint": {
        "zh": "可自定义（轮询间隔，不是硬实时）",
        "en": "Customisable (polling interval, not hard real-time)",
    },
    "exp.sec_mode": {"zh": "运行方式", "en": "Run mode"},
    "exp.mode_once": {"zh": "执行一次后退出", "en": "Run once, then exit"},
    "exp.mode_loop": {
        "zh": "持续监控，不驻留托盘",
        "en": "Keep monitoring, no tray icon",
    },
    "exp.mode_tray": {"zh": "持续监控，驻留托盘", "en": "Keep monitoring in the tray"},
    "exp.mode_hint": {
        "zh": "托盘模式：可在托盘菜单查看状态、暂停监控、打开日志、退出监控。\n"
              "不驻留托盘：完全不显示窗口，用「脚本名.bat /stop」停止。",
        "en": "Tray mode: view status, pause monitoring, open logs or quit from the "
              "tray menu.\n"
              "No tray: no window at all — stop it with \"scriptname.bat /stop\".",
    },
    "exp.sec_log": {"zh": "日志", "en": "Logging"},
    "exp.log_error": {"zh": "只记录错误（推荐）", "en": "Errors only (recommended)"},
    "exp.log_full": {"zh": "完整运行日志", "en": "Full run log"},
    "exp.log_off": {"zh": "不记录", "en": "Off"},
    "exp.log_hint": {
        "zh": "日志放在导出目录的 runner\\logs 下",
        "en": "Logs go to runner\\logs inside the export folder",
    },
    "exp.sec_actions": {"zh": "将执行的动作", "en": "Actions to run"},
    "exp.sec_output": {"zh": "导出文件", "en": "Export files"},
    "exp.browse": {"zh": "浏览…", "en": "Browse…"},
    "exp.name_placeholder": {
        "zh": "文件名（不用写扩展名）",
        "en": "File name (no extension needed)",
    },
    "exp.cancel": {"zh": "取消", "en": "Cancel"},
    "exp.export": {"zh": "导出", "en": "Export"},
    "exp.cond_start": {
        "zh": "目标程序启动时触发",
        "en": "Triggered when the target starts",
    },
    "exp.cond_close": {
        "zh": "目标程序关闭时触发",
        "en": "Triggered when the target closes",
    },
    "exp.summary": {
        "zh": "{condition} · {mode} · 导出内容：{content}",
        "en": "{condition} · {mode} · Bundle: {content}",
    },
    "exp.no_actions_row": {
        "zh": "这条规则还没有动作，导出的脚本什么都不会做。",
        "en": "This rule has no actions yet — the exported script will do nothing.",
    },
    "exp.unknown_action": {"zh": "未识别的动作", "en": "Unrecognised action"},
    "exp.err_manual": {
        "zh": "该档案的触发时机是「仅手动」，没有可监控的程序，无法导出脚本",
        "en": "This profile triggers on \"manual only\", so there is nothing to "
              "monitor and no script can be exported",
    },
    "exp.err_no_target": {
        "zh": "该档案还没有选择监控目标程序",
        "en": "This profile has no monitored target program yet",
    },
    "exp.err_action_blocked": {
        "zh": "「{name}」无法在独立运行器中执行：{reason}",
        "en": "\"{name}\" cannot run in the standalone runner: {reason}",
    },
    "exp.err_no_actions": {"zh": "这条规则还没有动作", "en": "This rule has no actions yet"},
    "exp.err_no_name": {"zh": "请填写文件名", "en": "Enter a file name"},
    "exp.err_dir_missing": {
        "zh": "导出目录不存在，请重新选择",
        "en": "The export folder does not exist — choose another one",
    },
    "exp.reuse_head": {
        "zh": "注意：这个目录里已经有一套导出的监控文件。",
        "en": "Note: this folder already contains a set of exported monitoring files.",
    },
    "exp.reuse_overwrite": {
        "zh": "继续导出会覆盖同名文件（启动器、规则、使用说明等）。",
        "en": "Continuing overwrites same-name files (launcher, rules, readme, etc.).",
    },
    "exp.reuse_clean_header": {
        "zh": "以下旧文件会被清理：",
        "en": "These old files will be cleaned up:",
    },
    "exp.reuse_confirm_later": {
        "zh": "导出前会再请你确认一次。",
        "en": "You will be asked to confirm again before exporting.",
    },
    "exp.icc_notice": {
        "zh": "注意：这条规则含有「ICC 滤镜」动作，运行时会切换显示器色彩配置。\n"
              "运行器会在应用前自动记录当前的原值；如需还原，请在动作列表里"
              "再加一个「恢复 ICC 滤镜」动作。",
        "en": "Note: this rule contains an \"ICC Filter\" action that switches the "
              "display colour profile at runtime.\n"
              "The runner records the current value automatically before applying "
              "it; to undo it, add a \"Restore ICC Filter\" action to the list.",
    },
    "exp.icc_tooltip": {
        "zh": "会切换显示器色彩配置。运行器会自动记录应用前的原值，"
              "可用「恢复 ICC 滤镜」动作还原。",
        "en": "Switches the display colour profile. The runner records the previous "
              "value automatically; restore it with a \"Restore ICC Filter\" action.",
    },
    "exp.confirm_title": {"zh": "替换已有的导出文件", "en": "Replace existing export"},
    "exp.confirm_body_head": {
        "zh": "这个目录里已经有一套导出的监控文件。",
        "en": "This folder already contains a set of exported monitoring files.",
    },
    "exp.confirm_overwrite_line": {
        "zh": "· 同名文件会被覆盖（启动器、规则、使用说明等）；",
        "en": "· Same-name files will be overwritten (launcher, rules, readme, etc.);",
    },
    "exp.confirm_clean_header": {
        "zh": "· 以下旧文件会被清理：",
        "en": "· These old files will be cleaned up:",
    },
    "exp.confirm_ask": {
        "zh": "确定要用本次导出替换吗？",
        "en": "Replace them with this export?",
    },
    "exp.fail_title": {"zh": "导出失败", "en": "Export failed"},
    "exp.done_title": {"zh": "导出完成", "en": "Export finished"},
    "exp.done_body": {
        "zh": "已生成以下文件：\n{files}\n\n位置：{dir}\n\n双击 {name}.bat 即可运行。",
        "en": "Created these files:\n{files}\n\nLocation: {dir}\n\n"
              "Double-click {name}.bat to run it.",
    },
    "exp.done_icc_note": {
        "zh": "\n\n注意：规则含「ICC 滤镜」动作，运行时会切换显示器色彩配置；"
              "原值会被自动记录，可用「恢复 ICC 滤镜」动作还原。",
        "en": "\n\nNote: the rule contains an \"ICC Filter\" action that switches the "
              "display colour profile at runtime; the previous value is recorded "
              "automatically and can be restored with a \"Restore ICC Filter\" action.",
    },
    "exp.done_cleaned": {
        "zh": "\n\n已清理旧文件：\n{list}",
        "en": "\n\nOld files cleaned up:\n{list}",
    },
    "exp.open_page_title": {"zh": "打开下载页", "en": "Open download page"},
    "exp.open_page_body": {
        "zh": "无法自动获取最新安装包地址，已为你打开 Python 官方下载页面，\n"
              "请下载并安装最新版 Windows installer（64-bit）。",
        "en": "Could not resolve the latest installer URL, so the official Python "
              "download page was opened.\n"
              "Download and install the latest Windows installer (64-bit).",
    },
    "exp.download_failed_title": {"zh": "下载失败", "en": "Download failed"},
    "exp.download_failed_body": {
        "zh": "自动下载失败：{error}\n"
              "请手动前往 https://www.python.org/downloads/windows/ 下载最新版。",
        "en": "Automatic download failed: {error}\n"
              "Download the latest version manually from "
              "https://www.python.org/downloads/windows/.",
    },
    "exp.install_started_title": {"zh": "开始安装", "en": "Installer started"},
    "exp.install_started_body": {
        "zh": "已启动 Python 官方安装程序。\n\n"
              "请在安装界面勾选「Add python.exe to PATH」，\n"
              "完成安装后回到本窗口，环境提示会自动更新（可再次点击检测）。",
        "en": "The official Python installer has been started.\n\n"
              "Tick \"Add python.exe to PATH\" in the installer,\n"
              "then come back to this window — the runtime status updates "
              "automatically.",
    },
    "exp.install_failed_title": {"zh": "启动失败", "en": "Failed to start"},
    "exp.install_failed_body": {
        "zh": "无法启动安装程序：{error}\n安装包已保存到：{path}",
        "en": "Could not start the installer: {error}\n"
              "The installer was saved to: {path}",
    },
    "exp.downloading": {
        "zh": "正在下载最新版 Python 安装包…",
        "en": "Downloading the latest Python installer…",
    },
    "exp.download_title": {"zh": "下载 Python", "en": "Download Python"},
    "exp.download_cancelled": {"zh": "已取消下载", "en": "Download cancelled"},
    "exp.empty_download": {"zh": "下载文件为空", "en": "The downloaded file is empty"},
    "exp.default_name_suffix": {"zh": "-监控", "en": "-monitor"},
    "exp.choose_dir": {"zh": "选择导出目录", "en": "Choose export folder"},
    # ── 内存完整性启用/禁用对话框 ──
    "vbs.title_on": {"zh": "启用内存完整性", "en": "Enable Memory Integrity"},
    "vbs.title_off": {"zh": "禁用内存完整性", "en": "Disable Memory Integrity"},
    "vbs.confirm_on": {"zh": "确认启用", "en": "Enable"},
    "vbs.confirm_off": {"zh": "确认禁用", "en": "Disable"},
    "vbs.cancel": {"zh": "取消", "en": "Cancel"},
    "vbs.unknown": {"zh": "未知", "en": "unknown"},
    "vbs.current": {"zh": "当前状态：{label}", "en": "Current state: {label}"},
    "vbs.result": {"zh": "结果：{label}\n{detail}", "en": "Result: {label}\n{detail}"},
    # ── 内存完整性：三选一无边框选择器 ──
    "vbs.choice.title": {
        "zh": "内存完整性（内核隔离）· 开关",
        "en": "Memory Integrity (Core Isolation) · Switch",
    },
    "vbs.choice.heading": {"zh": "选择要执行的操作", "en": "Choose an action"},
    # ── 添加 / 编辑动作对话框 ──
    # 注意：动作类型名与 hint 来自 core.profile.ACTION_TYPES（core 数据），
    # 按既定边界不翻译；本组键只管对话框自有文案。
    "act.title_add": {"zh": "添加动作", "en": "Add Action"},
    "act.title_edit": {"zh": "编辑动作", "en": "Edit Action"},
    "act.label_type": {"zh": "动作类型", "en": "Action type"},
    "act.label_param": {"zh": "参数", "en": "Parameter"},
    "act.browse": {"zh": "浏览…", "en": "Browse…"},
    "act.custom": {"zh": "自定义", "en": "Custom"},
    "act.wxh": {"zh": "宽x高", "en": "WxH"},
    "act.label_hz": {"zh": "刷新率", "en": "Refresh rate"},
    "act.hz_keep": {"zh": "保持当前", "en": "Keep current"},
    "act.cancel": {"zh": "取消", "en": "Cancel"},
    "act.ok": {"zh": "确定", "en": "OK"},
    "act.choose_program": {"zh": "选择程序", "en": "Choose program"},
    "act.filter_exe": {
        "zh": "可执行文件 (*.exe);;所有文件 (*.*)",
        "en": "Executables (*.exe);;All files (*.*)",
    },
    "act.choose_icc": {
        "zh": "选择 ICC 颜色配置文件",
        "en": "Choose an ICC color profile",
    },
    "act.filter_icc": {
        "zh": "颜色配置文件 (*.icc *.icm);;所有文件 (*.*)",
        "en": "Color profiles (*.icc *.icm);;All files (*.*)",
    },
    "act.err_title": {"zh": "还差一点", "en": "Almost there"},
    "act.bad_format_title": {"zh": "格式不对", "en": "Wrong format"},
    # 占位提示
    "act.ph_run": {
        "zh": "点击右侧「浏览…」选择程序（.exe）",
        "en": "Click \"Browse…\" on the right to pick a program (.exe)",
    },
    "act.run_path_help": {
        "zh": "路径从哪来：右键点中那个 .exe 文件 →「复制文件地址」→ 粘贴到上面。"
              "前后的引号会自动去掉，不用手动删；也可以点「浏览…」直接选。"
              "（以管理员身份运行时，Windows 不允许从资源管理器拖入，用复制地址即可。）",
        "en": "Where to get the path: right-click the .exe file itself → "
              "\"Copy as path\" → paste it above. Quotes are stripped "
              "automatically; you can also click \"Browse…\". (When running as "
              "administrator, Windows blocks drag-and-drop from Explorer — use "
              "copy-as-path instead.)",
    },
    "act.pick_process": {"zh": "选择运行中的程序…", "en": "Pick a running program…"},
    # ── 剪贴板内容库（第 93 轮） ──
    "clip.title": {"zh": "剪贴板内容", "en": "Clipboard content"},
    "clip.subtitle": {
        "zh": "提前放好文本 / 图片 / 文件；动作触发后直接 Ctrl+V 粘贴",
        "en": "Store text / images / files here; press Ctrl+V after the action runs",
    },
    "clip.add_text": {"zh": "添加文本…", "en": "Add text…"},
    "clip.add_image": {"zh": "添加图片…", "en": "Add image…"},
    "clip.add_files": {"zh": "添加文件…", "en": "Add files…"},
    "clip.delete": {"zh": "删除", "en": "Delete"},
    "clip.test": {"zh": "测试粘贴", "en": "Test paste"},
    "clip.test_tip": {
        "zh": "把选中的内容立刻放进剪贴板，然后去目标程序里 Ctrl+V 验证",
        "en": "Put the selected item on the clipboard right now, then paste it "
              "in the target app to verify",
    },
    "clip.close": {"zh": "完成", "en": "Done"},
    "clip.empty": {
        "zh": "还没有内容。点上面的按钮添加文本、图片或文件。",
        "en": "Nothing here yet. Use the buttons above to add text, an image or files.",
    },
    "clip.empty_short": {
        "zh": "（还没有内容，点「管理内容…」添加）",
        "en": "(empty — click \"Manage content…\" to add)",
    },
    "clip.text_title": {"zh": "添加文本", "en": "Add text"},
    "clip.text_subtitle": {
        "zh": "粘贴或输入内容；名称留空会自动取第一行",
        "en": "Paste or type the content; the name defaults to the first line",
    },
    "clip.name_label": {"zh": "名称（可留空）", "en": "Name (optional)"},
    "clip.name_ph": {"zh": "留空则取内容第一行", "en": "Defaults to the first line"},
    "clip.content_label": {"zh": "内容", "en": "Content"},
    "clip.content_ph": {
        "zh": "粘贴或输入要放进剪贴板的内容…",
        "en": "Paste or type what should go on the clipboard…",
    },
    "clip.char_count": {"zh": "{n} 字", "en": "{n} characters"},
    "clip.cancel": {"zh": "取消", "en": "Cancel"},
    "clip.ok": {"zh": "确定", "en": "OK"},
    "clip.empty_content": {"zh": "内容不能为空", "en": "Content cannot be empty"},
    "clip.added": {"zh": "已添加", "en": "Added"},
    "clip.need_select": {"zh": "先选中一条内容", "en": "Select an item first"},
    "clip.rename_title": {"zh": "修改名称", "en": "Rename"},
    "clip.rename_label": {"zh": "名称：", "en": "Name:"},
    "clip.deleted": {"zh": "（内容已删除）", "en": "(content deleted)"},
    "clip.manage": {"zh": "管理内容…", "en": "Manage content…"},
    "clip.action_help": {
        "zh": "文件类内容粘到资源管理器是「复制文件」，粘到聊天窗口是发附件；"
              "图片粘到任何能贴图的地方都能用。",
        "en": "File items paste as copies in Explorer and as attachments in chat "
              "apps; images work anywhere that accepts pasted pictures.",
    },
    "clip.act_required": {
        "zh": "还没有选择剪贴板内容。点「管理内容…」添加，然后在上面选中它。",
        "en": "No clipboard content selected. Click \"Manage content…\", add "
              "an item, then select it above.",
    },
    "clip.image_filter": {
        "zh": "图片文件 (*.png *.jpg *.jpeg *.bmp)",
        "en": "Images (*.png *.jpg *.jpeg *.bmp)",
    },
    "clip.file_filter": {"zh": "所有文件 (*.*)", "en": "All files (*.*)"},
    "clip.files_name": {"zh": "{n} 个文件", "en": "{n} files"},
    "clip.tip": {
        "zh": "双击条目可以修改（文本改内容，图片/文件改名称）。"
              "文件类内容写入的是「文件列表」：粘到资源管理器等于复制这些文件，"
              "粘到聊天窗口会作为附件发送。",
        "en": "File items are written as a file list: pasting into Explorer copies "
              "the files, pasting into a chat sends them as attachments. Images "
              "are written as bitmaps.",
    },
    "act.pick_process_tip": {
        "zh": "列出当前正在运行的进程，点一下自动填入进程名。只读，不会结束任何东西。",
        "en": "Lists running processes and fills in the process name. "
              "Read-only — nothing gets terminated.",
    },
    "act.ph_sleep": {"zh": "秒，例如 1", "en": "Seconds, e.g. 1"},
    "act.ph_kill": {"zh": "进程名，例如 notepad", "en": "Process name, e.g. notepad"},
    "act.ph_icc": {
        "zh": "下拉选择文件库里的 ICC 文件，或点「浏览…」选其它文件",
        "en": "Pick an ICC file from the library dropdown, or click "
              "\"Browse…\" for another file",
    },
    # ICC 下拉项
    "act.icc_placeholder": {"zh": "（请选择 ICC 文件）", "en": "(Select an ICC file)"},
    "act.icc_restore_item": {
        "zh": "恢复 ICC 滤镜（恢复原来的色彩配置）",
        "en": "Restore ICC filter (revert to the previous color setup)",
    },
    "act.icc_browse_item": {"zh": "＋ 浏览其它文件…", "en": "+ Browse other files…"},
    "act.icc_restore_text": {
        "zh": "（将恢复原来的 ICC 色彩配置）",
        "en": "(The previous ICC color settings will be restored)",
    },
    # 布尔下拉项
    # 动作表单字段名（plus 的 schema 驱动表单用；lite 也复用同一套文案）
    "act.field.resolution": {"zh": "分辨率", "en": "Resolution"},
    "act.field.monitor": {"zh": "监视器", "en": "Monitor"},
    "act.field.icc": {"zh": "ICC 文件", "en": "ICC file"},
    "act.field.run": {"zh": "程序路径", "en": "Program path"},
    "act.field.kill": {"zh": "进程名", "en": "Process name"},
    "act.field.clipboard": {"zh": "剪贴板内容", "en": "Clipboard content"},
    "act.field.sleep": {"zh": "等待秒数", "en": "Wait seconds"},
    "act.field.openurl": {"zh": "网址", "en": "URL"},
    "act.field.cleanmem": {"zh": "参数", "en": "Parameter"},
    "act.field.exit": {"zh": "参数", "en": "Parameter"},
    "automation.loading_actions": {"zh": "正在加载动作列表…", "en": "Loading actions…"},

    "act.monitor_enable": {"zh": "启用", "en": "Enable"},
    "act.monitor_disable": {"zh": "禁用", "en": "Disable"},
    # 动作说明（zh 与 ui/dialogs/action_dialog.ACTION_HELP 逐字一致）
    "act.help.resolution": {
        "zh": "进入游戏时把屏幕临时切换到这个分辨率，退出后会自动恢复到原来的设置。",
        "en": "Temporarily switch the display to this resolution while the game "
              "runs; it reverts to your original setting afterwards.",
    },
    "act.help.monitor": {
        "zh": "启用或禁用某个显示器（例如打游戏时关掉副屏以提升性能）。",
        "en": "Enable or disable a monitor (e.g. turn off a secondary screen "
              "while gaming for extra performance).",
    },
    "act.help.icc": {
        "zh": "选择一个 ICC 颜色配置文件（.icc/.icm）来校准屏幕颜色；也可以选「恢复 ICC 滤镜」还原到应用前的样子。",
        "en": "Pick an ICC color profile (.icc/.icm) to calibrate screen colors; "
              "or choose Restore ICC Filter to go back to the previous setup.",
    },
    "act.help.cleanmem": {
        "zh": "释放一部分内存，让系统更流畅。不需要填任何参数。",
        "en": "Free up some memory so the system runs smoother. "
              "No parameters needed.",
    },
    "act.help.run": {
        "zh": "启动一个程序（比如游戏平台或辅助工具）。右键点中 .exe →"
              "「复制文件地址」→ 粘贴，引号会自动去掉；或点「浏览…」选。"
              "（管理员运行时不能拖入。）",
        "en": "Launch a program (e.g. your game launcher or a helper tool). "
              "Right-click the .exe → \"Copy as path\" → paste it (quotes are "
              "stripped); or click \"Browse…\". (Drag-and-drop is blocked when "
              "running as administrator.)",
    },
    "act.help.openurl": {
        "zh": "用默认浏览器打开一个网页（比如攻略或直播）。",
        "en": "Open a web page in your default browser (e.g. a guide or a stream).",
    },
    "act.help.clipboard": {
        "zh": "提前放好一段文本 / 图片 / 文件，触发时放进系统剪贴板，"
              "你直接 Ctrl+V 就能粘贴。内容在「管理内容…」里维护。",
        "en": "Pre-store text / an image / files and put them on the system "
              "clipboard when the action runs — just press Ctrl+V. Manage the "
              "content via \"Manage content…\".",
    },
    "act.help.kill": {
        "zh": "结束一个正在运行的进程。只填进程名（例如 notepad.exe），"
              "不要填完整路径；任务管理器 →「详细信息」里的「名称」那一列就是，"
              "也可以点右侧「选择运行中的程序…」。",
        "en": "Terminate a running process. Enter only the process name "
              "(e.g. notepad.exe), not a full path. Find it in Task Manager → "
              "Details → Name, or click \"Pick a running program…\".",
    },
    "act.help.sleep": {
        "zh": "暂停指定的秒数，再执行下一个动作。常用于等程序启动完成。",
        "en": "Pause for the given number of seconds before the next action. "
              "Useful for waiting on a program to start.",
    },
    "act.help.exit": {
        "zh": "执行到这里就关闭本软件。一般请放在动作列表的最后。",
        "en": "Close this app when execution reaches here. "
              "Usually put it last in the action list.",
    },
    # 参数校验提示（zh 为唯一事实来源，渲染走 key）
    "act.v.res_required": {
        "zh": "请输入分辨率，格式为「宽x高」，例如 1920x1080。",
        "en": "Enter a resolution as width x height, e.g. 1920x1080.",
    },
    "act.v.res_format": {
        "zh": "分辨率格式不对：请写成「宽x高」的形式，例如 1920x1080"
              "（你输入的是「{value}」）。",
        "en": "Wrong resolution format: write it as width x height, "
              "e.g. 1920x1080 (you entered: {value}).",
    },
    "act.v.res_nan": {
        "zh": "分辨率的宽和高都必须是数字，例如 1920x1080。",
        "en": "Both width and height must be numbers, e.g. 1920x1080.",
    },
    "act.v.res_range": {
        "zh": "分辨率数值看起来不合理，请检查（例如 1920x1080）。",
        "en": "These resolution values look unreasonable — please double-check "
              "(e.g. 1920x1080).",
    },
    "act.v.hz_range": {
        "zh": "刷新率数值看起来不合理（你填的是 {value}Hz）。请填 1–1000 之间的整数。",
        "en": "The refresh rate looks unreasonable (you entered {value}Hz). "
              "Use an integer between 1 and 1000.",
    },
    "act.v.vibrance_nan": {
        "zh": "数字振动需要填 0~100 的整数。",
        "en": "Digital vibrance must be an integer between 0 and 100.",
    },
    "act.v.vibrance_range": {
        "zh": "数字振动范围是 0~100，请填这个区间内的整数。",
        "en": "Digital vibrance must be between 0 and 100.",
    },
    "act.v.dropdown": {
        "zh": "请选择「启用/禁用」或「开启/关闭」中的一个。",
        "en": "Choose either Enable / Disable.",
    },
    "act.v.run_required": {
        "zh": "请选择要启动的程序：点击右侧「浏览…」按钮选择 .exe 文件。",
        "en": "Choose the program to launch: click \"Browse…\" on the right "
              "and pick the .exe file.",
    },
    "act.v.sleep_required": {
        "zh": "请输入等待时间，单位是秒，例如 1。",
        "en": "Enter the wait time in seconds, e.g. 1.",
    },
    "act.v.sleep_nan": {
        "zh": "等待时间必须是数字（秒），例如 1。",
        "en": "The wait time must be a number of seconds, e.g. 1.",
    },
    "act.v.sleep_negative": {
        "zh": "等待时间不能是负数。",
        "en": "The wait time cannot be negative.",
    },
    "act.v.sleep_too_long": {
        "zh": "等待时间太长（超过 1 小时），请确认是否需要这么久。",
        "en": "That wait is too long (over 1 hour) — please confirm you really "
              "need it.",
    },
    "act.v.url_required": {
        "zh": "请输入要打开的网址，例如 https://www.example.com 。",
        "en": "Enter the URL to open, e.g. https://www.example.com .",
    },
    "act.v.url_format": {
        "zh": "网址格式不对：请写成以 http:// 或 https:// 开头的完整网址。",
        "en": "Wrong URL format: enter a full URL starting with http:// or "
              "https://.",
    },
    "act.v.kill_required": {
        "zh": "请输入要结束的进程名，例如 notepad。",
        "en": "Enter the process name to terminate, e.g. notepad.",
    },
    "act.v.icc_required": {
        "zh": "请选择一个 ICC 颜色配置文件（.icc 或 .icm），"
              "或选择「恢复 ICC 滤镜」。"
              "可以从下拉框选文件库里的文件，或点「浏览…」选择其它文件。",
        "en": "Select an ICC color profile (.icc or .icm), or choose Restore ICC "
              "Filter. Pick a file from the library dropdown, or click "
              "\"Browse…\" for another file.",
    },
    "act.v.icc_ext": {
        "zh": "ICC 配置文件格式不对：必须是 .icc 或 .icm 格式，"
              "你选的是「{ext}」。请重新选择。",
        "en": "Wrong ICC profile format: it must be .icc or .icm, but you "
              "selected {ext}. Please choose again.",
    },
    "act.v.icc_missing": {
        "zh": "找不到这个 ICC 文件：{path}。"
              "它可能已被移动或删除，请重新选择。",
        "en": "This ICC file cannot be found: {path}. It may have been moved "
              "or deleted — please choose again.",
    },
    "act.v.generic": {
        "zh": "请输入该动作需要的参数。",
        "en": "Enter the parameter this action needs.",
    },
    "act.v.no_ext": {"zh": "无扩展名", "en": "no extension"},
    # 列表级 / 浏览级警告
    "act.warn_exit_extra": {
        "zh": "第 {index} 个动作「结束本脚本」后面还有 {remaining} 个动作，"
              "它们不会被执行。建议把它放在最后。",
        "en": "Action #{index} is End Script but {remaining} action(s) follow "
              "it — they will never run. Move it to the end.",
    },
    "act.warn_icc_bad_ext": {
        "zh": "ICC 配置文件必须是 .icc 或 .icm 格式，你选择的是「{ext}」。"
              "请重新选择。",
        "en": "ICC profiles must be .icc or .icm files; you selected {ext}. "
              "Please choose again.",
    },
    # ── 动作类型名 / hint（第 49 轮：core.profile.ACTION_TYPES 改走 i18n）──
    # 约定：zh 必须与 core/profile.py 里 ACTION_TYPES 的 name/hint 逐字一致，
    # 由 tests/test_action_type_i18n.py 锁死；改文案时两处一起改。
    "act.type.resolution.name": {"zh": "改分辨率", "en": "Change Resolution"},
    "act.type.resolution.hint": {"zh": "宽x高，如 1920x1080", "en": "Width x height, e.g. 1920x1080"},
    "tools.vibrance.title": {"zh": "数字振动", "en": "Digital Vibrance"},
    "tools.vibrance.current": {"zh": "当前值", "en": "Current"},
    "tools.vibrance.range": {"zh": "范围", "en": "Range"},
    "tools.vibrance.apply": {"zh": "应用", "en": "Apply"},
    "tools.vibrance.reset": {"zh": "恢复默认（50）", "en": "Reset to 50"},
    "tools.vibrance.readonly": {
        "zh": "当前驱动不开放写入，只能查看数值",
        "en": "This driver does not allow writes; showing value only"},
    "tools.vibrance.nogpu": {"zh": "未检测到可用的 NVIDIA 数字振动接口",
                             "en": "No NVIDIA vibrance interface detected"},
    "tools.vibrance.verify_failed": {"zh": "写入后复读不一致", "en": "Read-back mismatch after write"},
    "tools.vibrance.applied": {"zh": "数字振动已设为 {level}", "en": "Vibrance set to {level}"},
    "snapshot.folded": {"zh": "另有 {n} 条历史已折叠", "en": "{n} older entries folded"},
    "vibrance.pending": {
        "zh": "上次异常退出，数字振动未恢复，是否恢复为原值 {level}？",
        "en": "Last exit was abnormal. Restore digital vibrance to {level}?"},
    "act.type.monitor.name": {"zh": "监视器", "en": "Monitor"},
    "act.type.monitor.hint": {
        "zh": "启用 / 禁用监视器设备（不等于关显示器电源，屏幕仍会亮着）",
        "en": "Enable / disable monitor devices (not the same as cutting power; "
              "the screen stays lit)"},
    "act.type.icc.name": {"zh": "ICC 滤镜", "en": "ICC Filter"},
    "act.type.icc.hint": {
        "zh": "选择 ICC 文件，或恢复原样",
        "en": "Pick an ICC file, or restore the original",
    },
    "act.type.vibrance.name": {"zh": "数字振动", "en": "Digital Vibrance"},
    "act.type.vibrance.hint": {
        "zh": "目标值 0~100（进入时应用，退出时自动恢复原值）",
        "en": "Target 0-100 (applied on enter, restored on exit)"},
    "act.type.cleanmem.name": {"zh": "清理内存", "en": "Free Memory"},
    "act.type.cleanmem.hint": {"zh": "无参数", "en": "No parameters"},
    "act.type.run.name": {"zh": "启动程序", "en": "Launch Program"},
    "act.type.run.hint": {"zh": "程序完整路径（.exe）", "en": "Full path to the .exe"},
    "act.type.openurl.name": {"zh": "打开网页", "en": "Open Web Page"},
    "act.type.openurl.hint": {"zh": "网址", "en": "URL"},
    "act.type.clipboard.name": {"zh": "剪贴板", "en": "Clipboard"},
    "act.type.clipboard.hint": {
        "zh": "选一条预设内容，触发后直接粘贴",
        "en": "Pick preset content, paste right after",
    },
    "act.type.kill.name": {"zh": "结束进程", "en": "End Process"},
    "act.type.kill.hint": {"zh": "进程名（如 notepad.exe）", "en": "Process name (e.g. notepad.exe)"},
    "act.type.sleep.name": {"zh": "等待", "en": "Wait"},
    "act.type.sleep.hint": {"zh": "秒数", "en": "Seconds"},
    "act.type.exit.name": {"zh": "结束本脚本", "en": "Exit This Script"},
    "act.type.exit.hint": {"zh": "无参数", "en": "No parameters"},
    # 动作参数摘要（core.profile.get_action_display_param）
    "act.param.restore": {"zh": "恢复原样", "en": "Restore original"},
    "act.param.on": {"zh": "开启", "en": "On"},
    "act.param.off": {"zh": "关闭", "en": "Off"},
    "act.param.seconds": {"zh": "{n} 秒", "en": "{n}s"},
    "act.vibrance.current": {"zh": "当前值 {n}", "en": "Current {n}"},
    # ── 档案设置对话框 ──
    # 注：core.proc_query 的状态/建议文案属数据型中文，不翻译。
    "pset.title": {"zh": "档案设置", "en": "Profile Settings"},
    "pset.subtitle": {
        "zh": "选择要监控的程序和触发时机",
        "en": "Choose the programs to monitor and when to trigger",
    },
    # 卡片小标题（第 54 轮：表单按「程序 / 触发与行为」拆成两张卡）
    "pset.card.programs": {"zh": "要监控的程序", "en": "Programs to watch"},
    "pset.card.behavior": {"zh": "触发与行为", "en": "Trigger & behavior"},
    "pset.lbl.launcher": {"zh": "启动器程序", "en": "Launcher program"},
    "pset.lbl.game": {"zh": "游戏程序", "en": "Game program"},
    "pset.lbl.extra": {"zh": "附加程序", "en": "Extra programs"},
    "pset.lbl.trigger": {"zh": "触发时机", "en": "Trigger"},
    # 校验提示里用的短标签
    "pset.lbl.launcher_short": {"zh": "启动器", "en": "Launcher"},
    "pset.lbl.game_short": {"zh": "游戏", "en": "Game"},
    "pset.ph.launcher": {
        "zh": "如 Steam.exe，可留空",
        "en": "e.g. Steam.exe, optional",
    },
    "pset.ph.game": {
        "zh": "如 NarakaBladepoint.exe",
        "en": "e.g. NarakaBladepoint.exe",
    },
    "pset.ph.extra": {
        "zh": "多个用分号分隔，如 anticheat.exe",
        "en": "Separate with semicolons, e.g. anticheat.exe",
    },
    "pset.help.launcher": {
        "zh": "用来打开游戏客户端（如 Steam、Epic）。直接双击游戏图标启动的话可留空。",
        "en": "The client that opens your game (e.g. Steam, Epic). Leave empty "
              "if you start the game by double-clicking its icon.",
    },
    "pset.help.game": {
        "zh": "游戏主程序：点「选择程序」挑游戏的 *.exe 本体，启动或关闭时自动执行动作。"
              "列表里带图标和名字，里面没有就点「浏览…」翻文件夹。",
        "en": 'Game executable: click "Pick from list" and choose the game. '
              "The list shows icons and names; if it is not there, use "
              '"Browse…" to find the file.',
    },
    "pset.help.extra": {
        "zh": "附加程序（可选）：其它要一起监测的进程，多个用分号分隔，"
              "只写进程名：anti.exe;voice.exe",
        "en": "Extra programs (optional): other processes to watch. "
              "Semicolon-separated names only: anti.exe;voice.exe",
    },
    "pset.trig.ph": {"zh": "请选择触发时机（必选）", "en": "Choose a trigger (required)"},
    "pset.trig.start": {"zh": "程序启动时", "en": "When the program starts"},
    "pset.trig.close": {"zh": "程序全部关闭时", "en": "When all programs close"},
    "pset.trig.manual": {"zh": "仅手动", "en": "Manual only"},
    "pset.trig.help.start": {
        "zh": "启动检测：游戏或启动器一打开，就立刻执行「进入动作」"
              "（如调高画质、关后台）；它们全部关闭后，再执行「退出动作」还原。",
        "en": "Start detection: as soon as the game or launcher opens, entry "
              "actions run (e.g. higher graphics, close background apps); once "
              "they all close, exit actions restore things.",
    },
    "pset.trig.help.close": {
        "zh": "关闭检测：游戏全部关掉时才执行「进入动作」"
              "（适合「关了游戏才做优化 / 清理」的场景）；一打开就执行「退出动作」。",
        "en": "Close detection: entry actions run only after all programs are "
              "closed (good for optimizing / cleaning up after gaming); exit "
              "actions run when they open.",
    },
    "pset.trig.help.manual": {
        "zh": "仅手动：不在游戏开关时自动触发，只在你点「立即执行」时运行。",
        "en": "Manual only: nothing triggers on game start or close — it runs "
              "only when you click Run Now.",
    },
    "pset.trig.help.empty": {
        "zh": "还没选。请选一个：游戏启动时触发，还是全部关闭时触发。",
        "en": "Nothing selected yet. Pick one: trigger when the game starts, "
              "or when all programs close.",
    },
    "pset.cb_exit": {
        "zh": "序列完成后退出本软件",
        "en": "Quit this app after the sequence finishes",
    },
    "pset.tip.cb_exit": {
        "zh": "勾选后，本档案的进入+退出动作全部跑完，助手会自动关闭。",
        "en": "When ticked, the assistant closes itself once this profile's "
              "entry and exit actions have all run.",
    },
    "pset.help.exit": {
        "zh": "进入与退出动作全部跑完后，助手自动关闭。适合「打完这局就收工」。",
        "en": "The assistant closes itself after the entry and exit actions "
              "have all run. Good for one-last-round sessions.",
    },
    "pset.cb_restore": {
        "zh": "退出时自动还原我改过的设置（分辨率 / ICC 色彩）",
        "en": "Restore the settings I changed on exit (resolution / ICC color)",
    },
    "pset.tip.cb_restore": {
        "zh": "勾选后，退出时把分辨率和 ICC 色彩改回原样，"
              "避免下次开机还是游戏时的状态。",
        "en": "When ticked, resolution and ICC color are reverted on exit so "
              "the next boot is not left in gaming state.",
    },
    "pset.help.restore": {
        "zh": "退出时把分辨率、ICC 色彩改回原样，避免下次开机还是游戏状态。"
              "监视器开关等暂不支持。",
        "en": "Resolution and ICC color are reverted on exit so the next boot "
              "isn't left in gaming state. Monitor on/off isn't restored yet.",
    },
    "pset.status_title": {"zh": "当前运行状态", "en": "Current status"},
    "pset.refresh": {"zh": "刷新", "en": "Refresh"},
    "pset.scan": {"zh": "选择程序…", "en": "Choose…"},
    "pset.browse": {"zh": "浏览…", "en": "Browse…"},
    "pset.cancel": {"zh": "取消", "en": "Cancel"},
    "pset.ok": {"zh": "确定", "en": "OK"},
    "pset.tip.scan": {
        "zh": "打开程序列表：正在运行的和装过的都在里面，认得出就能选，不用知道文件名",
        "en": "Open the program list: running and installed programs are both there — "
              "pick the one you recognize, no file name needed",
    },
    "pset.choose_program": {"zh": "选择程序文件", "en": "Choose program file"},
    "pset.filter_exe": {
        "zh": "程序文件 (*.exe);;所有文件 (*.*)",
        "en": "Program files (*.exe);;All files (*.*)",
    },
    "pset.hint": {
        "zh": "任一程序匹配即触发。动作在「自动化」页配：进入一套、退出一套。",
        "en": "Any matching program triggers it. Actions live on the Automation "
              "page: one set for entry, one for exit.",
    },
    "pset.programs.hint": {
        "zh": "认不出进程名？点「选择程序…」从正在运行 / 已安装的程序里挑一个。",
        "en": "Not sure of the process name? Click Choose and pick from running "
              "or installed programs.",
    },
    "pset.path_selected": {
        "zh": "已选文件：{name}",
        "en": "Selected file: {name}",
    },
    "pset.path_in": {
        "zh": "已选文件：{name}（位于 {folder}）",
        "en": "Selected file: {name} (in {folder})",
    },
    "pset.status_empty": {
        "zh": "还没选择要检测的程序。点「浏览」选一个就行。",
        "en": "No program selected yet. Click Browse to pick one.",
    },
    "pset.advice.item": {"zh": "· {prefix}：{message}", "en": "· {prefix}: {message}"},
    "pset.advice.empty_name": {"zh": "（空）", "en": "(empty)"},
    "pset.advice.missing_path": {
        "zh": "· {label}的文件已不在原位置：{name}",
        "en": "· {label} file is no longer at its original location: {name}",
    },
    "pset.advice.missing_hint": {
        "zh": "  可能被移动、改名或卸载了，请重新「浏览」选择。",
        "en": "  It may have been moved, renamed or uninstalled — click Browse "
              "to pick it again.",
    },
    "pset.save.blocked": {
        "zh": "保存前发现以下问题，改好就能继续：\n",
        "en": "Fix the following problems to continue:\n",
    },
    "pset.v.bad_chars": {
        "zh": "「{name}」含有不能用于程序名的字符（{chars}）。"
              "程序名不能带这些符号，请只填名字，例如 game.exe。",
        "en": "\"{name}\" contains characters that cannot be used in a program "
              "name ({chars}). Program names must not include these symbols; "
              "enter just the name, e.g. game.exe.",
    },
    "pset.v.trigger_required": {
        "zh": "请先选择「触发时机」：游戏启动时，还是全部关闭时。",
        "en": "Choose a trigger first: when the game starts, or when all "
              "programs close.",
    },
    "pset.v.prefixed": {"zh": "{label}：{msg}", "en": "{label}: {msg}"},
}

_current = DEFAULT_LANGUAGE
_listeners: List[Callable[[str], None]] = []


def available_languages() -> Dict[str, str]:
    """返回语言 code -> 显示名 的拷贝。"""
    return dict(LANGUAGES)


def current_language() -> str:
    return _current


def is_valid_language(code: str) -> bool:
    return code in LANGUAGES


def set_language(code: str) -> bool:
    """切换当前语言。

    返回 False 表示 code 非法（不修改任何状态）；返回 True 表示已切换或本就是该语言。
    切换成功后会逐个通知订阅者（忽略单个订阅者抛出的异常，避免一个页面坏掉拖垮整体）。
    """
    global _current
    if code not in LANGUAGES:
        return False
    if code == _current:
        return True
    _current = code
    for fn in list(_listeners):
        try:
            fn(code)
        except Exception:
            pass
    return True


def _(key: str) -> str:
    """取当前语言文案；缺失回退 zh，再缺失回退 key 本身（开发者可见信号）。"""
    entry = _STRINGS.get(key)
    if entry is None:
        return key
    return entry.get(_current) or entry.get(DEFAULT_LANGUAGE) or key


def text(key: str, lang: str = None) -> str:
    """按**指定语言**取词（不改全局语言）。

    plus 的界面语言独立于 core 的当前语言：同一份数据要能按前端 lang 取名字，
    所以这里不能用 `_()`（它跟随全局状态）。
    """
    entry = _STRINGS.get(key)
    if entry is None:
        return key
    return entry.get(lang or _current) or entry.get(DEFAULT_LANGUAGE) or key


def tr(key: str, **kwargs) -> str:
    """``_`` 的格式化版本：``tr("x", n=3)``。格式化失败原样返回模板串。"""
    s = _(key)
    if kwargs:
        try:
            return s.format(**kwargs)
        except Exception:
            return s
    return s


def register_strings(strings: Dict[str, Dict[str, str]]) -> None:
    """增量登记翻译条目（页面模块导入时调用，支持多轮接力补全）。"""
    for key, langs in strings.items():
        if not isinstance(langs, dict):
            continue
        entry = _STRINGS.setdefault(key, {})
        entry.update(langs)


def register_listener(fn: Callable[[str], None]) -> None:
    """订阅语言切换事件（fn(code)）。重复订阅只记一次。"""
    if fn not in _listeners:
        _listeners.append(fn)


def unregister_listener(fn: Callable[[str], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def reset_for_test() -> None:
    """测试用：恢复默认语言并清空订阅者，保证用例间互不污染。"""
    global _current
    _current = DEFAULT_LANGUAGE
    _listeners.clear()
