# Windows 本地窗口连接 WSL 管理器

[方案总览](00-方案总览与分支决策.md) · [扩展说明](../../extensions/vscode/README.md) · [原生窗口验收方法](06-开发与验收记录.md) · [交互设计](07-界面与交互改版记录.md)

## 日常使用

开发者可以在 Windows 本地 VS Code 中打开盘符下的工程，直接使用 Ubuntu 内已有的 remote-mng。工程仍由 Windows 编辑，管理器继续在 WSL 里管理设备、终端、任务、验证记录、资源锁和凭据。这样可以保留现有的 Windows 编译工具和本地扩展。由 remote-mng 工作流发起的本机命令在管理器环境执行，选择 WSL 后需要在那里准备工具链。

**版本要求**　从 [v0.44.0 预览版](https://github.com/LX-Cel/remote-mng/releases/tag/v0.44.0) 获取插件和配套的 CLI、管理器。v0.43.0 及更早版本无法核对预检选择的全部设备，请同步更新 WSL 里的管理器。看到版本号相同也要以实际协议检查为准。VSIX 不含管理器，不会替换日常安装、迁移数据或结束现有会话。

| 在 VS Code 中打开的工程 | 扩展进程 | 管理器 | 工程和文件选择 |
|---|---|---|---|
| Windows 本地 | Windows | Windows 当前用户 | 本地盘符 |
| Windows 本地，选择 WSL | Windows | 选定的发行版和 Linux 用户 | Windows 选取，映射至同一文件在 WSL 的路径 |
| WSL 工作区 | Linux | 当前发行版和用户 | 当前工作区可见的 Linux 路径 |
| Remote SSH 工作区 | Linux 开发机 | 登录账户的安装 | 开发机可见的路径 |

Windows 本地直连无需在 Windows 安装 rmg，也无需打开 Remote - WSL 工作区。在管理器选择器选择 Remote SSH 会调用 Microsoft Remote - SSH 的主机选择器，在新窗口打开开发机。开发者本人选择连接对象，并在开发机侧启用扩展。该入口不代填密码，不会把当前 Windows 工程复制到开发机。

### 第一次连接

1. 在 Windows 本地窗口安装已核验的 VSIX，打开受信任的工程。活动栏选择 remote-mng，点击「选择管理器」。已有连接时，点击工程名下方的账户行，或在命令面板运行「remote-mng · 选择管理器…」。
2. 选择已有安装的发行版，例如「WSL · Ubuntu」。默认使用发行版默认登录账户、该账户主目录下的 `.local/share/remote-mng` 和安装记录中的状态目录。如果网页端使用其他账户或自定义目录，选择「指定 WSL 账户与目录…」。这些输入接受 Linux 绝对路径，留空即可使用默认值。
3. 若发行版没有运行，确认是否启动发行版。对照平时运行 `rmg ui` 的环境，核对发行版、账户、版本、安装目录、状态目录以及工程的两种路径。核对通过后仅检查管理器状态。若管理器已停止，另行选择是否启动它。
4. 打开「管理安装与设置」核对进程和状态目录。可在相同 WSL 账户下使用 `rmg --json server status` 核对进程号。自定义状态目录时应明确使用相同的 `--home`。双方都显示同一个任务编号，打开原会话会从同一输出游标继续观察。
5. 保存选择后，重新打开当前工作区会核对同一个账户。切换回 Windows 请明确选择「Windows 本机」。首次选择、重选以及安装身份变化会触发核对。取消选择保留当前环境。确认切换会关闭插件面板并停止续租，请先保存草稿，主动归还已接管的终端。

安装与状态目录不同、工作区不同、同名但不同代次的设备，都可能导致看到的内容不同。通过「刷新设备与任务」读取网页端的新变更。用户界面会按需刷新，共享终端有独立的只读输出流。网页筛选、VS Code 页签、工作区选择、本地回执索引和各窗口的配对授权单独保留。查看同一终端不会获得输入权，配对仍须本人在原控制台完成。

## 实现边界

```text
Windows 本地窗口
├─ 用户选文件、查看本地路径、计算输入摘要、编辑本地工程
└─ workspace 扩展宿主
   └─ 系统 wsl.exe → 指定发行版 / 指定账户
      ├─ 受管 rmg CLI → 同一状态目录的管理器 ← 网页控制台 / Agent
      └─ rmg editor ↔ 原共享终端与配对通道
```

- [连接选择](../../extensions/vscode/src/connections.ts)将选择保存在 VS Code 的工作区私有存储中。仓库中的 `.vscode/settings.json` 无法更换发行版、Linux 账户或受管安装。窗口位于 WSL 或 SSH 时直接使用当前宿主。Windows 受管目录设置继续只对 Windows 原生有效。不同窗口共享业务数据时，应选择同一管理器。
- [WSL 桥接](../../extensions/vscode/src/wsl.ts)使用系统目录的 `wsl.exe`，枚举发行版时兼容 UTF-16LE 和 UTF-8。仅对选定的发行版使用固定脚本和独立参数，启动目录固定为 Linux 根目录，随后切换到已核对的安装目录。不会把工程提供的字符串拼接进命令。保留原有 JSON 和长连接的标准输入输出，不传递 Windows 的 WSLENV、Agent 身份及解释器选项。
- 目标侧使用 `/bin/sh`、`wslpath`、`id`、`sha256sum`、`stat`、`realpath` 等常用 Linux 工具。核对账户、数字 UID、可读的系统标识摘要、安装记录、版本指针、启动器摘要、程序和目录。每次执行前在同一次 Linux 进程调用中复核，安装记录或启动器变化时停止。无常驻桥接服务，无新增网络监听，无需提供网页访问链接。
- [运行时](../../extensions/vscode/src/runtime.ts)核对 CLI schema、管理器版本、状态目录及编辑器能力。WSL 状态目录按 Linux 大小写精确比较。明确请求启动之外的日常命令使用 `--no-autostart`。后台读取先检查选定发行版是否运行，关闭后的发行版需要重新选择。连接丢失时停止输入，恢复时按原会话、任务或请求编号查询。没有跨环境回退或自动重发。
- [文件选择与路径](../../extensions/vscode/src/scope.ts)保留 Windows 本地路径用于编辑器、文件选择及摘要计算。发送给管理器的目录、输入文件和输出目标使用 `wslpath` 往返核对，校验源文件或目标父目录。使用实际挂载位置，未写死 `/mnt/c`。UNC、网络共享、未挂载磁盘、路径重定向和不匹配的映射会被拒绝。WSL 原生文件建议在 WSL 窗口处理。
- [文件传输](../../extensions/vscode/src/files.ts)、[工作流](../../extensions/vscode/src/workflows.ts)、[验证方案](../../extensions/vscode/src/verification.ts)、任务导入导出、配置与设备包、测试记录回放和自定义 Skill 目录在各自的文件边界转换。只转换本机文件字段，保留设备路径、命令文本和参数。发送前显示实际去向，冲突处理按原文件与目标摘要核实。编辑器本地保存的报告继续写在 Windows。
- [回执索引](../../extensions/vscode/src/journal.ts)区分宿主、发行版、账户、安装、状态目录与实际工程。网页和 Agent 的原始记录仍由管理器维护。工作区切换不会移动或复制密钥、会话、任务、项目绑定或历史记录。管理器升级应遵守[更新与回退](../updates.md)的影响范围和确认流程。

参考 [Microsoft 的 WSL 命令说明](https://learn.microsoft.com/windows/wsl/basic-commands)、[Windows 与 Linux 文件系统互操作](https://learn.microsoft.com/windows/wsl/filesystems)及 [VS Code 扩展宿主模型](https://code.visualstudio.com/api/advanced-topics/extension-host)。实际映射和授权结果以当前账户及安装的检查为准。

## 用模拟设备同时试用插件和网页

试用需要本工作树的开发环境与已核验的预览 VSIX。日常管理器可以照常运行。在工作树根目录的 Windows PowerShell 中运行下列命令。将 Ubuntu 换成已准备好开发环境的实际发行版。

```powershell
.\.venv\Scripts\python.exe extensions\vscode\test\preview.py --wsl Ubuntu
```

1. 等待命令打印本轮的 Linux 账户和安装根目录。窗口内只选择新建的「工程 A」。打开 remote-mng，选「选择管理器」→「指定 WSL 账户与目录…」。填入打印的发行版、账户和安装根目录，状态目录留空。安装和状态目录都应包含本轮相同的 `bridge-…` 编号。直接点发行版默认项会查找日常安装。
2. 在同一 WSL 账户的私人终端运行预览程序打印的那条完整命令。它用本轮的专用启动器和 `--home` 访问隔离管理器，包含 `--no-autostart`。浏览器未自动打开时，访问地址仅供本人在私有浏览器中使用。不要将链接粘贴到插件、聊天或日志中。
3. 在插件的「常用任务」中查看「来自网页的任务」。在插件中另存一条测试任务，刷新网页并核对任务编号。打开 `lab-console` 的原共享终端，两端核对编号与输出。在一端观察不会改变输入方。
4. 关闭这个隔离窗口会停止本次模拟服务，默认存活上限为一小时。试用不应使用真实设备或凭据。再次试用会创建新的模拟数据。

## 在隔离环境复测

沿用[开发与验收记录](06-开发与验收记录.md)的锁定依赖。Windows 的工作树需要 `.venv`、扩展开发依赖及浏览器测试依赖，同一工作树在 Ubuntu 侧需要 `.venv-linux`。桥接产品自身不依赖 Python 测试环境。下列命令从工作树根目录执行，示例使用 Ubuntu 默认账户。

```powershell
npm.cmd test --prefix extensions/vscode
npm.cmd run test:webview --prefix extensions/vscode
npm.cmd run package --prefix extensions/vscode
.venv/Scripts/python.exe extensions/vscode/test/verify_vsix.py
.venv/Scripts/python.exe extensions/vscode/test/preview.py --wsl Ubuntu --adapter
.venv/Scripts/python.exe extensions/vscode/test/preview.py --wsl Ubuntu --test-window
```

最后一条会用新建的临时配置打开已安装的桌面 VS Code。可用 `--user` 指定测试账户，使用 `--code-root` 指定包含 Code.exe 的桌面安装目录。测试专用窗口在本机回环使用临时调试端口，常规手动预览应省略 `--test-window`。

记录输出的 `bridge-…` 配置名。使用另一个 Windows 终端运行 `node extensions/vscode/test/workbench.cjs 配置名 bridge`。脚本只接受隔离测试工程和匹配的安装信息，提交前会登记一次性标记。出现中断先查原记录，不能通过删除标记重跑写操作。完整测试通过后关闭该隔离窗口，预览程序会在关闭测试管理器前进行独立核对。核对结果保存在 `.test-state/vscode/配置名/` 下的 `manager-audit.json` 和 `dashboard-audit.json`。测试产生的本地记录、访问凭据和构建产物不进入 Git。

[隔离测试](../../extensions/vscode/test/bridge_lab.py)在 Linux 私有目录创建单独的受管安装和管理器，Windows 本地盘符下创建临时工程。网页 HTTP 测试客户端为同一个管理器对象挂载正式控制台路由，使用独立的测试授权。它先创建一条任务，扩展按编号验证。扩展随后另外保存一条任务，网页接口按编号读回，核对共享终端及其目标。整个过程不读取日常网页的登录状态或访问令牌。

## 本次验收记录

2026-12-28 UTC，开发包 `0.1.0-dev.1`，VS Code 1.147.0。四种组合安装的是相同的 VSIX，共 52 个文件，340,933 字节。SHA-256 为 `6f12711b5a099e76ad3a4a144519e82831b8fce9d2761a501a6e79c5862ba81e`。清单、入口、编译输出和离线资源均已回查。该开发包没有发布或签名。测试管理器沿用分支版本号 0.41.1，带分支新增的编辑器能力。当前分支基于 `beda86c`。验收期间主线另行发布 v0.41.2（`2beb837`），本轮未合并主线或调整发行版本。

四次桌面运行各有 24 个阶段。表中给出工作树 `.test-state/vscode/` 下的证据目录，以及连续 30 次刷新原报告的 p95 用时。忙碌提示和下一帧按 Webview 内事件计时。

| 窗口与管理器 | 证据目录 | 通过阶段 | 忙碌提示 | 下一帧回调 | 读回并刷新 |
|---|---|---:|---:|---:|---:|
| Windows 本机 | `preview-bab3614c5fc1` | 24/24 | 0.7 ms | 5.5 ms | 938.9 ms |
| Windows 本地工程 → WSL | `bridge-3c5eccbcec08` | 24/24 | 0.9 ms | 5.2 ms | 2,115.8 ms |
| WSL 工作区 | `bridge-wsl-01` | 24/24 | 0.8 ms | 5.6 ms | 1,998.1 ms |
| Remote SSH 工作区 | `bridge-ssh-01` | 24/24 | 0.6 ms | 5.5 ms | 1,422.6 ms |

- `manager-audit.json` 独立核对每组 9 次工作流，8 次成功，1 次按预期在回读版本不符时失败。每组 8 次 TI 均有本次执行证据。设备中转核对接收端实际字节和 SHA-256，冲突后原件和副本均存在。预检没有部署或保存绑定。两个未接管的回显终端都保持打开，模拟 Agent 仍持有自己的测试终端。分栏宽 541 像素，键盘展开步骤和返回焦点均通过。
- Windows 直连组的 `dashboard-audit.json`、`desktop-environment.json`、`desktop-template.json` 及 `reloaded.json` 核对双向任务编号、原终端编号、重新加载后的账户和路径。测试调用网页正式 HTTP 路由，网页与扩展连接同一隔离管理器。没有使用日常网页授权。
- 补充桌面切换试验 `bridge-568c51e68ad2` 使用独立的 Windows 和 WSL 管理器。先取消切换，核对原网页任务仍可打开。确认切换后，Windows 的任务列表中不包含 WSL 专属任务。两边恰好有同一编号的回显终端。保持 Windows 终端和底部观察区打开并切回 WSL，原面板关闭，重新打开的是 WSL 的原任务和终端。分别查两套管理器，原有各三次运行、输入游标和输入方均未改变。再次选择已停止的 Windows 管理器时显示启动选项，未自行启动或残留 WSL 设备。
- 两端 TypeScript 编译通过。Windows 和 Ubuntu 各通过 27 项契约测试和 19 项原生回环检查。Windows 直连 Ubuntu 通过 25 项适配器检查，见 `bridge-e8a0aef48503/adapter.log`。覆盖中文、空格、引号与特殊字符文件名，变更输入包后拒绝提交，上传和下载，任务导出与导入预览，配置与设备包导回预览。后两者没有应用到实际配置。Chromium 与 Microsoft Edge 各通过 18 项 Webview 检查。
- 通过 `scripts/run_tests.py` 复查编辑器通道、工作流运行配置、界面与 Agent 对等性、上板验证及 Agent 环境。Windows 运行 `a6fec3b0a22a4802ad66a3c3eb5bce7c` 为 40 通过，1 项 Linux Shell 专用测试跳过。Ubuntu 运行 `98eee1f2f31a453fb8a9f1d2c4f7ddb5` 为 41 通过。两次均已保存证据并正常收尾。测试窗口、管理器、回环设备和临时 SSH 服务均已关闭。

### 适用范围

- 本机日常 Ubuntu 安装仅核对受管安装记录、CLI 能力、管理器状态和目录。初查时已安装与运行版本均为 0.40.0，交付前复查时均为 0.41.2。两次的状态目录都匹配，均缺少编辑器能力。完整连接仍需另行使用配套版本。本次没有升级、迁移、停止该管理器或更改个人 Skill。
- WSL 和 SSH 使用本机 Ubuntu 24.04.3 LTS。WSL 远程扩展使用隔离的测试主目录和 Server 路径。SSH 经本机回环使用临时身份。真实跨网络时延、断线、外部开发机策略、受管网络代理以及其他发行版待验。刷新时间受开发运行时、挂载目录和并发测试影响，不能据此推算终端键入时延。
- 任务、终端、SSH、Telnet、SFTP、板卡和 TI 均使用隔离模拟数据。实际 CTP/openUBMC、真人在控制台配对和接管归还、真实 Agent 交接、升级回退与辅助技术的完整验收仍沿用[验收计划](05-验收与迭代计划.md)。
