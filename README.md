<div align="center">
  <img src="docs/assets/icon.png" width="96" alt="咚咚游戏助手图标">
  <h1>咚咚游戏助手</h1>
  <p><strong>DongdongTool · 把游戏环境切换，变成自动发生的事</strong></p>
  <p>一个为 Windows 打造的本地游戏辅助与桌面自动化工具</p>
  <p>
    <img src="https://img.shields.io/badge/版本-v1.0.0-2f81f7?style=flat-square" alt="版本 v1.0.0">
    <img src="https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-2ea44f?style=flat-square&logo=windows&logoColor=white" alt="Windows 10 | 11 x64">
    <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
    <a href="LICENSE"><img src="https://img.shields.io/badge/协议-MIT-f5c542?style=flat-square" alt="MIT License"></a>
    <a href="../../releases/latest"><img src="https://img.shields.io/badge/下载-Releases-brightgreen?style=flat-square" alt="下载 Releases"></a>
  </p>
  <p>
    <a href="#功能亮点">功能亮点</a> ·
    <a href="#界面截图">界面截图</a> ·
    <a href="#下载与安装">下载与安装</a> ·
    <a href="#从源码运行">从源码运行</a> ·
    <a href="#安全与恢复">安全与恢复</a>
  </p>
</div>

> **当前版本：v1.0.0（lite）**　本仓库包含当前桌面版的完整源码。早期用 AutoHotkey 编写的 v0.0.1 雏形已归档在 [v0.0.1](https://github.com/Yuuu1019/DongdongTool/releases/tag/v0.0.1)，仅供回顾，**不建议使用**。

## 为什么会有这个工具

开游戏前改分辨率、关副屏、套 ICC、切电源计划，打完再一项项改回来——这些操作单个都很简单，连起来却琐碎又容易漏。

**咚咚游戏助手**把这些步骤收进「自动化档案」：检测到游戏进程启动就执行进入动作，退出时执行退场动作；也可以全部关闭后再触发，或保留为手动执行。它不只服务于游戏，常驻托盘后也可以当作一套轻量的 Windows 自动化小工具。

## 功能亮点

| 模块 | 可以做什么 |
| --- | --- |
| **自动化档案** | 监听进程启动、退出或全部关闭，按顺序执行你编排的动作；支持多个档案、附加进程与手动测试。 |
| **丰富的动作** | 改分辨率、启用/禁用显示器、应用 ICC、清理内存、启动程序、打开网页、结束进程、写入剪贴板、等待、退出脚本。 |
| **ICC 滤镜** | 管理 ICC 文件库并应用、撤销或还原色彩配置；支持 ICC v2/v4，并在写入显卡 LUT 前后做校验与回滚保护。 |
| **一键优化** | 只读扫描系统设置，逐项给出说明和建议，由你决定是否修改，不替你做预设结论。 |
| **实用工具** | 定时关机、内存回收、NVIDIA 数字振动、显示器开关、电源计划、时间同步、Windows 更新管理。 |
| **本地优先** | 配置、日志和应用数据都放在本机；不需要账号，不附带遥测，也不会上传你的使用记录。 |

### 自动化，从一次进程启动开始

- **触发方式**：进程启动时、进程全部关闭时，或仅手动执行。
- **进入 / 退出动作**：每个档案分别保存「启动时做什么」和「结束时做什么」。
- **可组合**：一个档案里连续执行多个动作，支持等待与「结束本脚本」。
- **可随时接管**：监控、启停、测试执行都在界面里，日志按天保存。

### 调过头了，也要退得回来

ICC 滤镜不是只改一个下拉框：应用前会保存原状态，插入非法曲线会被拒绝，写入后会读回比对，不一致立即回滚。第一次打开 ICC 页时会记录这台机器的原始基线，之后随时可以「还原原来的 ICC」。

## 界面截图

<p align="center">
  <img src="docs/assets/settings.png" alt="全局设置：八套主题与玻璃效果" width="100%">
  <br>
  <sub>八套内置主题，默认是深色，也可以切成清爽的浅色。</sub>
</p>

<table>
<tr>
<td width="50%"><img src="docs/assets/tools.png" alt="实用工具界面"></td>
<td width="50%"><img src="docs/assets/icc-filter.png" alt="ICC 滤镜界面"></td>
</tr>
<tr>
<td align="center"><sub>实用工具</sub></td>
<td align="center"><sub>ICC 滤镜与色彩基线</sub></td>
</tr>
</table>

## 下载与安装

前往 **[Releases](https://github.com/Yuuu1019/DongdongTool/releases/latest)** 下载 v1.0.0：

- **便携版**：下载 `DongdongTool_1.0.0_lite_portable.exe`，双击即可使用，不需要安装。
- **安装版**：下载 `DongdongTool_1.0.0_lite_setup.exe`，按向导安装，带卸载程序。
- 附带两份说明：上手教程与软件说明书。源码压缩包由 GitHub 在每个 Release 下自动提供（Source code zip / tar.gz）。

系统要求：**Windows 10 1703 及以上 / Windows 11，64 位**。程序默认请求管理员权限；如果以普通权限运行，改分辨率、ICC、显示器等部分动作会提示权限不足，可以在「全局设置 → 启动」中调整。

> 请从本仓库的 Releases 下载可执行文件。第三方转发的文件无法保证未被改动。

## 从源码运行

需要 Python 3.10+ 和 Windows 10/11 64 位环境。

```powershell
git clone https://github.com/Yuuu1019/DongdongTool.git
cd DongdongTool
py -m pip install -r requirements.txt
py main.py
```

也可以直接双击 `打包.bat` 构建单文件 exe（脚本会安装 PyInstaller 并读取本机 Qt 翻译文件），产物位于 `dist\咚咚游戏助手.exe`。

### 项目结构

```text
core/        业务逻辑、配置、监控、执行器、ICC、优化与工具
ui/          PySide6 界面、主题、对话框和各页面
res/         图标、启动画面等资源
tests/       lite 版的回归测试
main.py      应用入口
打包.bat      Windows 单文件打包脚本
上手教程.txt  从第一次启动开始的快速上手
关于软件的说明.txt  权限、ICC、电源、配置位置与排错细节
```

> 第一次使用建议先看 [上手教程.txt](上手教程.txt)；涉及 ICC、禁用显示器或系统设置时，也请阅读 [关于软件的说明.txt](关于软件的说明.txt)。

## 安全与恢复

- **自动化由你定义**：只有你配置的档案会触发动作；不会偷偷接管系统。
- **管理员权限只做必要操作**：程序默认整体以管理员启动，省去动作执行到一半才弹 UAC；该选项可在设置中关闭。
- **可恢复的系统改动**：ICC 有基线、LUT 备份、撤销与失败回滚；电源计划提供恢复，显示器禁用后可在工具页重新启用。其他设置改动前请留意界面提示。
- **本地数据**：默认位于 `%APPDATA%\DongyuTool\`（`config.json`、`logs\`、`icc_library.json` 等）。把 `config.json` 放到 exe 同目录即可启用便携模式。
- **发现异常**：先撤销上次 ICC / 恢复原来的 ICC，再重启。自定义 ICC 与禁用显示器可能让画面暂时不可用，请先读说明并保留恢复路径。

安全细节、配置备份、卸载方法和常见问题都写在 [关于软件的说明.txt](关于软件的说明.txt) 里。

## 反馈与贡献

发现 bug 或有想法，欢迎到 [Issues](https://github.com/Yuuu1019/DongdongTool/issues) 反馈；提交 Issue 时附上复现步骤、系统版本和相关日志会更快定位。Pull Request 也欢迎，请保持改动聚焦、遵守现有 Python/PySide6 结构，并保留原作者署名。

也可以加入 **QQ 交流群：1139280186**，交流使用经验、反馈问题。

## 许可证与署名

本项目采用 **MIT License**，详见 [LICENSE](LICENSE)。

你可以自由使用、修改、再发布；**再发布或衍生发布时，请保留原作者署名「小雨（Yuuu1019）」以及 MIT 许可证中的版权声明**。

## 致谢

- README 的排版思路参考了 [Ray-lea/Argus](https://github.com/Ray-lea/Argus)。本项目为 Python + PySide6 的独立实现，与该项目的代码无关。
- 软件界面设计参考了 [i-han9/PureTune](https://github.com/i-han9/PureTune)，感谢作者提供的界面设计灵感。
- 感谢所有使用、反馈和帮助改进咚咚游戏助手的人。

---

<p align="center"><sub>作者：小雨 · <a href="https://github.com/Yuuu1019">@Yuuu1019</a> · 最后更新：2026-12-26</sub></p>
