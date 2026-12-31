# remote-mng

**在 Claude Code 等开发 Agent 里完成 CTP 上板验证。** remote-mng 负责跨机编译、传包、加载、回读设备版本和 TI 取证。开发者可以随时从控制台观察、独立操作和接管终端。

团队可以把[上板验证方案](docs/board-verification.md)和代码一起管理。每人在本机核对并绑定设备后，直接对 Agent 说「验证刚改的版本」。只有一套方案和一块已绑定的板卡时，Agent 调用一次 `rmg --json verify run --request-id RID` 即可。

**[VS Code 插件](extensions/vscode/README.md)**　可以在 Windows、WSL 和 Remote SSH 工作区按原编号打开 Agent 的上板报告或共享终端。Windows 本地窗口也能[直连 WSL 管理器](docs/vscode/08-Windows本地连接WSL管理器.md)。需要配套的 CLI 和管理器，首次接管由本人在网页核对窗口。

## 下载与安装

**[v0.44.0 是 GitHub 公开预览版](https://github.com/LX-Cel/remote-mng/releases/tag/v0.44.0)**，可直接下载。使用私有仓库时，请先登录有访问权限的 GitHub 账号。下载后核对对应的 SHA-256，再运行或解压。

| 使用环境 | 下载 | 校验文件 | 用法 |
| --- | --- | --- | --- |
| Windows x86_64 | **[离线安装包（EXE）](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-windows-x86_64-setup.exe)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-windows-x86_64-setup.exe.sha256) | 双击安装 |
| Linux / WSL x86_64，glibc ≥ 2.39 | **[离线安装包（RUN）](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-linux-x86_64-setup.run)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-linux-x86_64-setup.run.sha256) | [赋予执行权限后运行](#一次安装之后用自然语言) |
| 团队共用 Claude Code Skill | **[独立 Skill（ZIP）](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-skill.zip)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-skill.zip.sha256) | 解压到项目的 [.claude/skills/](docs/project-skill.md) |
| VS Code 桌面版 ≥ 1.100 | **[插件（VSIX）](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-vscode.vsix)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.44.0/remote-mng-0.44.0-vscode.vsix.sha256) | [从 VSIX 安装并选择 v0.44.0 管理器](extensions/vscode/README.md) |

只用控制台或 CLI，选对应系统的安装包即可。**首次安装默认只装程序**，不再弹出 Agent 选择或写入个人 Skill。升级保留原有受管个人接入。[安装与接入](docs/distribution.md) · [v0.44.0 发布说明](docs/releases/v0.44.0.md)

需要接入自己的验证步骤时，可在单独的仓库[开发扩展](docs/extensions.md)，再用[独立发行](docs/independent-distributions.md)锁定核心、扩展和配套插件的版本。

团队使用**独立 Skill** 时，先检查项目有无同名目录。独立 Skill 自更新和按需准备程序在 Windows 上使用 Git Bash 与系统 Windows PowerShell，在 Linux / WSL 上使用 Bash 与系统 Python 3.8 或更高版本。离线安装程序本身无需预装 Python。

对 Claude Code 说「帮我看看当前终端，解释报错并打开它」。确认空闲后，点进原终端直接输入即可接管。归还时如有未提交内容或前台状态不明，控制台会提醒你先核对。[共享终端操作](docs/console.md#观察接管与归还)

要找人或 Agent 刚做过的事，打开「执行记录 → 操作记录」，按设备、来源或时间查找。设备页也可查看该设备的操作。Agent 使用 `rmg --json activity list` 查询同一份记录。

「常用任务」首页按组展示任务，支持从共享终端选中一行点「保存命令」，或从传包回执、近期操作建议、六个模板开始。可在任务卡直接切换样机，点「换设备或目录」核对关联路径，再点「核对运行」。[常用任务入门](docs/workflows.md)

在本机控制台的「设置 → 本机 Agent」选择 Claude Code、Codex、DeepSeek Harness，或添加其他本机 CLI。只填日常启动命令（如 `codeagent`），信任并保存后，点「测试启动」就能检查终端。需要自动取回结果时，再点「验证回传」。点「让 Agent 创建」写下目标，核对发送范围后可直接取回草稿。也能让 Agent 修改步骤、整理成功记录或分析选中的终端输出。模型服务可能计费，保存任务和运行都需另行确认。[配置与使用本机 Agent](docs/agent-cli.md)

Windows 与 Linux 安装包通过安装、升级和回退验收后发布。保留 v0.10.4 初版基线。openUBMC 的平台和执行边界见[嵌入式 Helper 指南](docs/helper-embedded.md)。

本次 Linux 安装包面向 glibc 2.39 的 Linux/WSL 环境构建，发行元数据标记的 glibc 要求为 2.39；**不承诺 Ubuntu 22.04 兼容**。请先核对本机运行环境，不要仅凭“Linux x86_64”判断兼容。

## 项目介绍

### 先试一次装错版本的情况

安装后运行 `rmg demo`，可用本机模拟设备查看一次成功的构建与测试，以及一次被拦截的旧版本加载。

1. 选择「查看验证与差异」。第二次文件校验成功，加载命令也返回 0。设备回读值是 `demo-v1`，和构建出的 `demo-v2` 不一致，测试未运行。
2. 点「核对当前版本并重新运行」，查看修正后的加载命令，确认并运行。点最后一步查看原测试报告。
3. 按 Ctrl+C 停止演示。演示使用独立状态目录。日常设备、安装和对话不会参与。

已有设备时，Agent 可直接 `rmg --json run DEVICE 'pwd'`。使用常驻工具时可在「设置 → Skill 与 MCP」复制日常 MCP 配置。首次接入可粘贴 SSH 命令并核对端点。[上手与验证](docs/agent-workbench.md) · [工作流](docs/workflows.md)

Hi1712/openUBMC 设备可在当前终端检查和准备 mdbctl、ipmitool，随后在同一会话继续操作。Ubuntu、openEuler 和 BMC 管理入口的环境证据也可从设备卡或 `rmg target environment TARGET --json` 获取。[目标环境与工具准备](docs/target-environment.md)

在本地向 **Claude Code、Codex 或其他已接入的 Agent** 描述需求，由它调用 remote-mng 完成远程连接、传包、部署、交互调试和长任务查询。开发者也可以在本地网页直接配置设备、上传安装包、下载日志、管理交互模板、运行工作流、查看任务和接管会话；网页与 Agent 使用同一份配置和执行记录，日常 CLI 参数仍可交给 Agent。

主入口是 `rmg` CLI。运行 `rmg ui` 就能在共享终端看命令和输出。人工接管后可把控制权归还给原 Agent，正在等待的任务会在原终端继续。需要个人接入时，打开「设置 → Skill 与 MCP」安装或修复 Skill，也可复制本机 MCP 配置。remote-mng 本身不内置模型，也不替代项目的构建脚本和业务验证规则。

**v0.10.4 基线已适配精简设备的 Helper 环境**：区分受限 CLP 与 Linux Shell，复用已有 BusyBox，兼容精简存储命令，并明确说明无主目录、目录不可写和命令功能缺失。不会自动提权或把已有任务迁移到临时目录。见 [0.10.4 发布说明](docs/releases/v0.10.4.md)。

后续每个功能使用独立的 `codex/<功能名>` 分支和 worktree，从最新已验证的 `main` 开始，验证合并后发布；`v0.10.4` 标签及发行资产固定保留。完整规则见 [AGENTS.md](AGENTS.md)。

已有设备可以在控制台或用 `rmg target password set DEVICE` 更新密码。CLI 隐藏输入并沿用本机加密保存。系统保护可用时，管理器重启后会自动读取；使用凭据库密码时，运行 `rmg vault unlock` 一次即可解锁此管理器的设备凭据。[CLI 密码与凭据库](docs/agent-guide.md#在本机终端保存设备密码)

“文件”页面让开发者自己传包，无需记住命令，也无需先与 Agent 对话。设备卡片上的“传文件”可直接进入对应设备；网页与 Agent 共用传输记录。功能及验证边界见 [0.9.2 发布说明](docs/releases/v0.9.2.md)。

上传只需 **选设备 → 选择或拖入文件 → 确认远端路径 → 上传**；下载可浏览目录或填写文件路径，完成后点击“保存到电脑”。默认不覆盖同名文件，上传完成不会自动部署。网页支持单个普通文件，最大 **512 MiB**；本机暂存总配额 **2 GiB**，目录最多显示 **500 项**。SFTP 自动核对 SHA-256，遗留 SCP 明确显示未校验；Telnet 设备需独立 SSH 传包通道。见 [手动传包说明](docs/console.md#手动上传下载与设备互传)。

受管交互测试、串行队列、结果证据与 helper 持久作业继续提供。Agent 优先使用 CLI + Skill，可选 MCP 共用接口；交互测试的断线恢复取决于设备已有的状态和日志能力。使用及模拟验证见 [交互测试指南](docs/interactive-tests.md)。

### 无设备也能体验交互测试

当前界面见[控制台指南](docs/console.md)。想试一次完整的交互测试，可以用下面的本机模拟器。只想离线了解执行过程，可以打开 [0.9.0 历史演示](docs/remote-mng-guide.html)，演示不会连接设备。

让 Agent 启动随包模拟器，或在本机终端运行以下命令。

```sh
rmg test simulator --directory ./ctp-simulator-lab
```

目录必须是新目录。模拟器只监听本机回环地址，提供 SSH 与 Telnet 两条进入模拟 CTP 的路径；第一行输出包含专用 `home`。保留模拟器运行，在另一个终端使用 `rmg --home <home> ui`，进入「执行记录 → 交互测试」。也可从模拟设备打开测试。这些命令可交给 Agent 完成。

测试 `sim-prbs` 可选择成功、失败、无完成输出或断线，观察任务排队、结果证据和待核实状态。两个模拟连接共享一个资源，用于验证互斥；不会安装远端 helper，也不会修改默认设备配置。**模拟器命令和 PRBS 输出均为虚构测试协议，不是实际 CTP 兼容声明。** 真实设备需补充并验证其交互模板与 TI 规则。

## 设备状态、登录来源和变化时间线

同一台样机有多个 IP 时，可以在「设备」点「分组与导入导出 → 管理分组」，把主控、BMC 或业务节点归到同一组。列表直接显示各组的设备及连接状态，选中设备可直接打开终端或传文件，连接测试收在「更多操作」。[设备分组](docs/console.md#设备分组)

用「导出设备」分享选定设备和分组。另一台机器可用「导入设备」预览新增和冲突，再确认保存。密码、密钥和主机信任由接收方配置。[设备导入与导出](docs/console.md#导入与导出设备)

打开 **设备** 查看各台设备能否连接、最近何时确认，以及本工具终端数和系统登录记录数。列表只提示异常的 CPU 或内存使用率。选择设备查看详细读数、登录来源、变化时间线、诊断和 Helper。文件及日志按所选路径跟踪。

采集使用独立只读 SSH/Telnet 连接，不依赖 Helper、不干扰已有业务终端。兼容精简 BusyBox；缺少数据或连接失效时明确标注。系统登录记录可能不完整，不能作为准确人数，也不会据此自动认定故障责任。

可用 `rmg monitor simulator --directory ./monitor-lab` 启动随包回环演示，使用返回的独立 `--home` 打开控制台。完整 CLI、MCP、保留规则及真实固件适配边界见[设备状态指南](docs/device-monitoring.md)。

## 它解决什么问题

| 场景 | 工具提供的支持 |
| --- | --- |
| Agent 每次都要重新摸索连接方式 | 保存 SSH/Telnet 目标、认证引用、提示符和传包入口；执行前诊断并报告失败阶段 |
| 上传、部署、验证混在长对话里 | 持久任务档案记录产物摘要、稳定步骤 ID、操作与作业 ID、时间线和结果证据 |
| 网络断开后不知道长任务是否完成 | Linux helper 在远端保存受管作业状态、退出码和日志，重连后查询原 job ID |
| 交互命令超时，Agent 容易重复发送 | 将一次输入与请求 ID 关联，超时后继续观察原请求；不因未等到提示符自动重发 |
| 批量传文件失败后需要恢复 | SFTP 目录清单、SHA-256 验证、冲突策略和文件级恢复；提供遗留 SCP 兼容路径 |
| 开发者配置和排障都依赖 Agent | 网页直接填写设备登录信息、手动传包、测试连接和打开终端，显示执行证据，并提供明确的会话接管与归还 |
| 经常迭代，程序和 Skill 容易不同步 | 程序更新时核对已有的受管个人 Skill。项目中的独立 Skill 可单独检查版本和回退，见[项目维护指南](docs/project-skill.md#直接让-agent-更新或回退) |

例如，“文件已上传”“Shell 退出码为 0”“测试输出符合成功规则”是三种不同证据。remote-mng 保留这些证据，不把提示符出现或连接断开自动判定成业务成功。重复提交保护只覆盖对应的受管步骤和请求，不能保证任意业务命令天然幂等。

## 一次安装，之后用自然语言

**下载一个适合本机系统的离线安装包，运行即可。** 程序、依赖、Agent 接入资源和远端 helper 均包含在安装包中，安装时不访问 GitHub 或软件源，也不要求预装 Python、uv、GitHub CLI、curl 或 unzip。可在能联网的电脑下载，再按文件传输要求带入离线环境。

从[页面开头的下载入口](#下载与安装)选择安装包，带入需要安装的电脑。Windows 双击 EXE；Linux / WSL 执行：

```sh
chmod +x ./remote-mng-0.44.0-linux-x86_64-setup.run
./remote-mng-0.44.0-linux-x86_64-setup.run
```

安装器默认安装程序到个人目录并启动本地管理器，不需要管理员权限，并配置当前用户的命令入口。安装包通过校验后，更新会自动结束当前管理器的活动会话与前台执行，再安装并验证新版。配置归属、文件完整性或平台校验失败时显示具体错误。**离线更新同样只需带入并运行新版安装包**，已有任务和个人配置会保留。重新运行旧安装包不会获取新版。

离线安装会记住离线更新方式，Agent 和控制台会提示“通过新版离线安装包更新”，不会为了查新访问 GitHub。安装包仍需来自可信来源；安装器遵守本机程序和进程策略。Windows 原生 Claude Code 需要已有的 Git Bash；本次 Linux 包的 glibc 要求为 2.39，WSL 在自身环境中安装。旧 uv/Python 环境的离线迁移暂不支持，详见 [安装指南](docs/distribution.md)。

<details>
<summary>可选：网络可用时，用在线脚本安装和更新</summary>

网络可用时也可以使用在线脚本。先将脚本下载到本地，查看内容后在普通系统终端运行。Windows 使用 [install.ps1](install.ps1)，Linux/WSL 使用 [install.sh](install.sh)。它们会联网选择并下载版本；手动更新可重新运行同一脚本。完整命令和适用条件见 [在线安装说明](docs/distribution.md#可选在线安装)。

</details>

### 配置设备并开始第一次任务

打开「设备 → 添加设备」，粘贴地址、SSH 别名或连接命令，按回车。保存后留在设备页，相同连接会定位到原设备。要指定密钥、跳板或独立文件账号，可展开「设置登录和端口」。选中设备后点「打开终端」或「传文件」，需要时再核对主机身份、填写密码。排障时从「快速访问」搜索「测试连接」。默认勾选“在本机记住密码”，由系统密钥保护加密保存。选择仅本次使用时，密码在管理器重启后失效。Windows 双击安装目录的 `bin/Open remote-mng.cmd`，Linux / WSL 运行 `bin/open-console.sh`。详细流程见 [开发者控制台指南](docs/console.md)。

需要**个人接入**时，运行 `rmg ui --agents`，在「设置 → Skill 与 MCP」选择 Claude Code、Codex、OpenCode、Hermes 或自定义 Skill 目录。多个 Agent 可以接入同一管理器。接入后在业务项目目录开启新对话。[安装和接入指南](docs/distribution.md#接入-agent)

**团队共用 Skill** 时，如果项目已有 `.claude/skills/remote-mng/`，请先核对 Claude Code 加载的目录，避免再装同名个人副本。维护者可解压独立 ZIP，或用 v0.34.0 及以上的 `rmg` 在项目根目录运行 `rmg skill install --project .`，审阅后将该目录纳入 Git。成员拉取项目后，Agent 可经授权按需准备指定版本的程序。个人配置、凭据和任务记录留在本机。[独立 Skill 的安装、核验、更新与回退](docs/project-skill.md)

先从本地检查开始：

> 使用 remote-mng，检查本地安装和已经配置的设备，打开状态控制台，告诉我有哪些条件尚未满足。

也可以让 Agent 添加设备，提供目标别名、地址和端口、用户名、密钥文件路径或口令环境变量名，并按 [连接指南](docs/transports.md) 核验 SSH 主机密钥。临时密码在控制台输入，不要在对话中粘贴密码或私钥内容。传包路径、部署脚本和成功规则由你的项目提供。

配置完成后，可以这样安排任务：

> 使用 remote-mng 管理这次部署。先运行项目中的构建脚本，把 build/package.tar.gz 上传到 lab 的 /tmp/package.tar.gz，按 scripts/deploy-and-check.sh 部署和验证。建立任务记录，保存产物摘要和作业 ID；如果断线或结果不明，先查询原任务。打开网页让我查看进度。

或者检查已有长任务：

> 查询上次部署任务的原 job ID，读取新增日志，告诉我已确认的结果和还不确定的部分，不重新提交部署。

也可以用 `/remote-mng` 显式调用 Skill。交互前台需要提供真实的进入命令、提示符、退出方式及成功判据；工具不内置 CTP 或某个厂商的专用命令。可复制 [项目配方模板](examples/rmg-project.json) 保存本项目流程，再按 [个人试用指南](docs/personal-trial.md) 逐步验证。

## 开发者怎样配置、查看和接管

在[共享终端](docs/terminal-workspace.md)里可以放大字号、并排观察两台设备，或直接点命令行右侧的退出状态。想知道“这次回读和上次有什么变化”，可以点“对比上次成功输出”，也可以让 Agent 用 `terminal compare` 读取同两份回执。只读操作不需要接管设备。

安装完成后重新打开终端，执行 `rmg ui` 即可启动管理器并打开控制台，也可以使用 `remote-mng ui`。控制台默认打开**共享终端**。桌面侧栏和手机底栏都能进入**设备**、**常用任务**、**执行记录**和**设置**。首次使用可粘贴 SSH 命令或别名，按回车添加设备。传文件与适用的交互测试从设备详情开始。执行记录提供操作历史、任务归档、测试判定和待处理事项。Agent 继续使用同一份配置与记录。已保存的检查附有时间，用户可以主动刷新远端状态。

独立包还提供固定入口：Windows 双击安装目录的 `bin/Open remote-mng.cmd`；Linux / WSL 使用 `bin/open-console.sh`。电脑重启后也可从这里启动管理器并打开页面。网页与本地 RPC 只监听 loopback，访问链接包含本机访问凭证，不应分享到公共文档。

- **概览**：查看近期任务、连接数量和待处理事项，进入对应记录。
- **设备**支持 SSH、Telnet、密码和密钥登录。点名称旁的铅笔可改名，点组名可移动设备，两者都能撤销。原脚本和既有任务继续使用稳定的设备标识。
- **文件**记住当前设备上次打开的目录。拖入目录即可上传，拖入上传表单只选中文件。覆盖前核对目标，结果未知时先查原记录。
- **任务**：查看设备、状态、实际命令、产物、步骤证据和输出，查询原作业、取消受管任务；执行成功与业务验证分别展示。切换任务会清除旧日志，输出标明所属任务与操作。
- **测试**自动选中唯一可用的项目并检查参数。可查看队列、结果证据和日志，取消或核实原测试，下载 JSON/JUnit 报告。
- **共享终端**显示当前操作方、命令和实际回显。空闲时点进终端就能打字接管。命令执行中可以预约接管，也可以确认打断。归还时，未提交的输入或仍在运行的前台程序会触发提醒。
- **常用任务**可以直接保存一条命令，也能复用记录和模板。保存后自动显示目标与实际步骤。已核对且成功的固定只读命令可再次运行，变更目标或步骤会重新核对。
- 在**设置**中查看程序与受管个人 Skill 的状态，管理加密凭据库、临时凭据、本地日志配额、配置导入导出与备份恢复。配置变更先核对摘要，可展开原始差异，并检查版本冲突。

删除设备会保留本地历史，完成的任务和已断开的会话不再阻挡删除。删除弹窗列出实际活动与清理范围：普通终端可一次确认关闭，工具等待连接和本地读取任务结束，清理该设备独占的网页上传/下载暂存文件。正在检查连接、读取目录或操作 helper 时需等待结束再删除，防止配置已移除而连接仍在执行。清理失败会保留设备入口供重试。

必要的历史、请求编号和原设备身份记录保留；配置备份及其引用的加密密码、主机指纹用于恢复，其他设备共享的缓存不删除。未提交到设备的暂存文件仍按现有保留规则处理。删除不会清理远端业务文件、停止 CTP 等业务后台或卸载共享 helper。普通未知操作若明确确认只移除配置，会保留未知证据并说明远端状态未核实；运行任务、待核实的 helper 作业和持有资源的测试仍需先处理。同名新建设备不会接收旧任务的远端请求。

密码可以在本机加密记住，也可以选择仅本次使用。设备配置、导出和审计只包含引用；已保存的密码可从设备卡片直接更新。工作流运行前展示实际目标和命令，重复查询同一请求不会重新提交。

详细流程与边界见 [开发者控制台指南](docs/console.md)。当前不提供团队账号、多人协作调度或远程开放的管理后台。

## 工作原理与实现框架

remote-mng 由**本地客户端、本地后台管理器和按需安装的远端 helper**组成。Agent 负责理解你的目标并选择操作；Skill 提供使用约定；真正的连接、任务调度和结果记录由工具执行。开发者通过网页管理同一份状态。

### 整体架构

```mermaid
flowchart TB
    User["开发者"] -->|自然语言| Agent["Claude Code + remote-mng Skill"]
    Agent -->|主要入口| CLI["rmg CLI / JSON 结果"]
    Agent -. 可选入口 .-> MCP["MCP stdio 适配器"]
    User -->|配置、查看、传包与接管| Web["本地网页控制台"]
    subgraph Local["本机：Windows 或 Linux / WSL"]
        CLI -->|认证 HTTP RPC| Manager["后台管理器 daemon / Manager"]
        MCP -->|同一 RPC| Manager
        Web -->|本地 HTTP API| Manager
        Manager --> State["JSON 配置 / SQLite 记录 / 有界日志"]
        Manager --> Terminal["SSH / Telnet 终端通道"]
        Manager --> Command["独立 SSH 命令 / Telnet POSIX Shell"]
        Manager --> Transfer["独立 SSH 文件通道：SFTP / SCP"]
    end
    subgraph Remote["远端设备"]
        Terminal --> Frontend["Shell 或应用交互前台"]
        Command -->|按需安装与调用| Helper["Linux Shell helper"]
        Transfer --> Files["安装包、日志和其他业务文件"]
        Helper --> Job["脱离登录连接的作业监督进程"]
        Job --> Evidence["远端作业目录：请求、状态、退出记录、日志"]
    end
```

CLI 和 MCP 是调用入口；网页通过同一管理器提供的 HTTP API 操作，无需在浏览器里再调用 CLI。管理器按状态目录保持单实例，只监听本机 `127.0.0.1` 随机端口。CLI/MCP 请求使用认证令牌，网页使用独立访问令牌及来源检查；这是个人本地工具服务，账户权限仍由操作系统和目标设备决定。

### 为什么 Agent 可以连续操作同一个终端

一次 `rmg` 命令只是一次客户端请求。**SSH/Telnet 连接由独立运行的管理器持有**，因此这次 CLI 调用结束后，下次调用仍可以用原 `session_id` 读取输出、输入命令或等待结果。例如，进入某个应用前台后，后续输入会继续发送到该前台。

典型过程是：

1. Agent 根据 Skill 检查目标和能力，CLI 找到或按需启动本地管理器。
2. 管理器打开终端，返回会话 ID 和输入控制令牌；后续请求明确引用这些标识。
3. 管理器持续收集输出，Agent 按日志游标增量读取。需要可追踪步骤时固定请求 ID，超时后先查询原请求。
4. 开发者可以在控制台观察同一会话；明确接管后旧输入令牌失效，避免人与 Agent 同时输入。归还后再核实上下文并继续。

在 Claude Code 里说「帮我看看当前终端，解释最后一个报错」，Agent 会只读查看最近的输出。再说「打开刚才的终端」，就能在浏览器里接着处理。存在多个终端且无法确定当前页面时，Agent 会先让你选择。

也可以自己运行 `rmg --json look` 查看、`rmg ui --session SESSION_ID` 打开指定终端，或用 `rmg ui --device TARGET` 定位到设备。查看和定位都不会向设备发送命令。[观察、接管与归还](docs/console.md#观察接管与归还)

这份持续性依赖**管理器和设备连接仍然存活**。管理器重启或网络连接丢失后，普通终端不能恢复成原来的 Shell；保存历史日志也不代表恢复了进程。需要断线后继续查询的独立长任务，应使用下面的 `job`。

### 四种执行方式怎样选择

| 方式 | 适合什么 | 谁执行和判断完成 | 断线或管理器重启后的边界 |
| --- | --- | --- | --- |
| `exec`：独立命令 | 明确需要非交互执行的任务、已有工作流的独立命令步骤 | 独立命令连接；依据退出码记录结果，不继承交互会话的目录与环境 | 已保存记录保留；结果无法核实时为未知，不提供持久作业保证 |
| `session`：持续终端 | 已接入 Agent 默认远程 Shell、应用前台、人工接管 | 管理器持有终端；已明确确认的 POSIX Shell 可用 `session exec` 保留 `cd` / `export` 并读取退出码；应用前台按其输出规则观察 | CLI 结束不关闭会话；原连接丢失后需新建连接，不能自动找回原终端 |
| `job`：helper 受管作业 | 非交互式编译、部署脚本、长时间系统任务 | 远端监督进程保存状态、退出码与日志；无 PTY，标准输入接 `/dev/null` | 可用新连接按原 `job_id` 查询；设备重启不自动续跑，业务主动脱离进程组不保证完整跟踪 |
| `test`：受管交互测试 | 在 CTP/TI 等应用前台提交测试并取回结果 | 本地管理器负责测试会话、排队、资源互斥、发送、采集和确定性结果解析，无需 helper | Agent 结束后仍可继续观察；设备连接或管理器中断后可能丢失输出，恢复依赖设备自己的可查询状态和日志 |

`session exec` 需要先确认处于 POSIX Shell，不能直接在 TI 等应用前台套用 Shell 完成标记。交互测试依据预先配置的进入方式、参数、成功/失败证据和查询规则工作，核心不硬编码 CTP 命令。结果未知时保留冲突资源，先核实原测试，避免再次发送产生重复执行。真实设备规则仍需现场验证，见 [交互测试指南](docs/interactive-tests.md)。

### helper 是什么，怎样实现长任务持久化

helper 是随安装包分发的 **POSIX Shell 脚本**。客户端把作业和日志存储脚本合并后，通过已配置的 SSH，或具有 POSIX Shell 的 Telnet 通道安装到目标用户的私有可写目录，默认 `~/.local/share/remote-mng`。安装与后续调用使用独立命令连接，与持续终端会话分别建立。安装过程先探测基础命令能力，检查安装路径后替换脚本，再读取正式路径确认可用，保留已有作业记录。若同名位置被目录或其他特殊文件占用，会拒绝安装并提示检查路径，不会删除该位置的数据。

开发者可以从控制台的设备详情查看 Helper 状态、安装或更新 Helper、检查存储。最近一次检查的目录、可用空间和占用情况保存在本机。

默认目录不可写时，点击 **检查可用目录**，按实际写入结果选定专用目录后安装。检查只产生会清理的微小探测文件；不会自动改配置、提权或更改系统目录权限。选择临时目录须确认重启可能丢失 Helper 和记录；原目录已有 Helper/任务数据时保留原入口，不直接迁移。CLI、Skill 和 MCP 同步支持，见 [目录检查与恢复](docs/helper-embedded.md)。

**Telnet 也可以安装 Helper，不需要改用 SSH。** 新增未配置登录步骤的 Telnet 设备默认“自动识别 Linux Shell”：每次独立命令连接先观察登录就绪，再发送短小的只读随机标记验证；收到实际执行结果后，才在同一连接执行安装、存储检查或后台作业。不会把命令回显、其他连接的 SSH 检查结果当作通过，也不会向已有业务终端发送探测。设备若仍等待用户名或密码，应配置正确的登录步骤；专用前台明确选择“不执行 Shell”。有自定义 `login_steps` / `login_flow` 的配置默认保持 `unknown`，进入 Shell 时需明确选择 `auto` 或 `posix`。

旧设备已保存的 `unknown` 不会被静默修改。设备卡片的 **“自动识别并检查”** 可一键保存自动识别设置并检查，保留原密码、登录步骤和传包配置；需要安装时再点“安装 / 更新”。“尚未确认”不表示设备一定是受限命令行。设备编辑页也直接提供“登录后的命令环境”。安静无提示或特殊提示符的设备可配置最后一步只观察实际就绪输出；已经确认是 Linux Shell 时可选择“已确认 Linux Shell”。每条连接使用自己的账号权限：同一设备的 Telnet 若登录为 root，就以 root 执行；SSH 若登录为 Administrator，就以 Administrator 执行，工具不切换账号、不提权。具体 openUBMC 固件仍需实机验收。

helper 不需要远端 Python/Node，也不新开网络监听端口。普通终端和文件传输不要求安装它；需要受管长任务时，Agent 或开发者才明确发起安装。它要求 Linux `/proc`、`setsid` 和探测通过的基础命令，并非任意 BusyBox 固件都天然兼容。

提交一个作业后：

1. 本地先记录目标与 `job_id`，远端保存请求摘要；同一 ID、相同请求返回已有作业，参数不同则报告冲突。
2. helper 使用 `setsid`、忽略 HUP 和输入输出重定向，启动独立于登录连接的作业监督进程。
3. 监督进程记录进程身份，采集并轮转标准输出和错误日志，保存退出证据；helper 本身不作为另一个常驻网络服务运行。
4. 即使 CLI、管理器或网络连接关闭，后续也可以重新连接，按原 ID 读取远端状态和日志。没有可靠结束证据时返回未知，不因进程消失就认定成功。

例如，部署脚本已提交但 SSH 回包丢失，应查询原 `job_id`，而不是重新执行部署。设备重启、断电、磁盘故障或宿主强制回收会话进程仍可能中断任务；日志轮转后也不能补回已淘汰的输出。安装、空间配额和清理方法见 [helper 存储与维护](docs/helper-storage-v03.md)。

### 实现用到哪些技术，代码在哪里

下表描述仓库当前实现。Python 源码要求 **3.11+**，确切依赖约束和锁定版本见 [pyproject.toml](pyproject.toml) 与 [uv.lock](uv.lock)；独立安装包已经包含运行时。

| 层次 | 技术与职责 | 主要源码入口 |
| --- | --- | --- |
| Agent 接入 | Python CLI、JSON 结果；Claude Code Skill 描述调用顺序和恢复约定；MCP SDK 提供可选 stdio 工具 | [cli.py](src/remote_mng/cli.py)、[Skill](src/remote_mng/assets/claude_skill/remote-mng/SKILL.md)、[mcp_server.py](src/remote_mng/mcp_server.py) |
| 本地服务 | Python `asyncio` + `aiohttp`；服务发现、启动锁、认证 HTTP RPC 与异步操作 | [client.py](src/remote_mng/client.py)、[daemon.py](src/remote_mng/daemon.py) |
| 应用调度 | 连接生命周期、操作记录、会话控制权、任务步骤和 Shell 完成协议 | [core.py](src/remote_mng/core.py)、[taskbook.py](src/remote_mng/taskbook.py)、[session_shell.py](src/remote_mng/session_shell.py) |
| 连接与传输 | AsyncSSH、telnetlib3；SSH/Telnet 终端、跳板/代理、SFTP/SCP 和文件级恢复 | [transports.py](src/remote_mng/transports.py)、[connection_routes.py](src/remote_mng/connection_routes.py)、[file_transfer.py](src/remote_mng/file_transfer.py) |
| 配置与记录 | Pydantic 配置校验、JSON 配置文件、SQLite 状态和按字节游标读取的有界日志 | [config.py](src/remote_mng/config.py)、[store.py](src/remote_mng/store.py) |
| 设备与凭据 | 设备身份隔离历史记录；删除前检查实际活动；AES-GCM 加密密码，系统密钥保护或一次主密码解锁 | [target_lifecycle.py](src/remote_mng/target_lifecycle.py)、[administration.py](src/remote_mng/administration.py)、[credentials.py](src/remote_mng/credentials.py)、[credential_storage.py](src/remote_mng/credential_storage.py) |
| 开发者控制台 | HTML / CSS / JavaScript，由 `aiohttp` 提供页面与接口；直接管理设备、文件、任务和终端 | [dashboard.py](src/remote_mng/dashboard.py)、[console_management.py](src/remote_mng/console_management.py)、[console_files.py](src/remote_mng/console_files.py)、[页面资源](src/remote_mng/assets/dashboard) |
| 交互测试 | 本地队列、资源占用、版本化测试定义、确定性解析和证据报告；回环模拟器用于验收 | [testing.py](src/remote_mng/testing.py)、[testing_evidence.py](src/remote_mng/testing_evidence.py)、[testing_simulator.py](src/remote_mng/testing_simulator.py) |
| 远端作业 | Python 客户端调用 POSIX Shell helper；进程身份校验、持久记录和日志轮转 | [jobs.py](src/remote_mng/jobs.py)、[作业脚本](src/remote_mng/assets/job-helper-v1.sh)、[存储脚本](src/remote_mng/assets/job-storage-v1.sh) |
| 分发与更新 | PyInstaller 打包解释器与依赖，生成独立发行包和离线安装器，校验制品、切换程序版本并维护已有的受管个人 Skill | [构建脚本](scripts/build_release.py)、[离线安装器](packaging/offline_setup.py)、[distribution.py](src/remote_mng/distribution.py)、[updates.py](src/remote_mng/updates.py) |

### 状态保存在哪里

**本地状态目录**保存设备和交互配置、SQLite 操作/任务/测试记录、日志及运行信息；**远端 helper 目录**保存受管作业的请求、进程身份、状态和输出。设备上的业务包和业务文件则由上传路径及部署脚本决定。

同一个状态目录的 CLI、MCP 和网页共用记录；更换 `--home` 会进入另一套工作区。Windows 与 WSL 分别运行自己的管理器，不应共同写同一个数据库，也不会自动共享设备资源锁。选择记住的密码存放在状态目录中的加密凭据库；Windows 使用当前用户 DPAPI，WSL 可通过 Windows 互操作调用 DPAPI，Linux 可用已解锁的 Secret Service 密钥库。缺少可用系统保护时，首次设置一个凭据库密码，以后每次管理器启动只解锁一次。解密密钥不会明文放在密文旁边；配置导出不包含密码。仅本次使用的临时密码仍随管理器退出失效。

稳定 ID、日志游标和明确状态让 Agent 可以接着查询已有工作，减少丢失上下文后盲目重试；控制台让开发者看到同一执行过程。任务记录保留、连接在线、程序退出和业务成功分别判断，上传成功也不会自动触发部署。本地构建与业务健康检查仍由项目脚本和 Agent 负责安排。

## 更新、回退与个人约定

更新本机程序时，可以请 Agent 先核对当前安装和活动会话。

> 检查 remote-mng 程序是否有新版，说明更新会影响哪些会话。等我确认后再更新，保留任务，完成后核对程序、管理器和已接入的个人 Skill。

程序升级会维护归属和文件完整性可核验的个人 Skill，保留本地修改。**只更新或回退独立 Skill** 时，请指定要维护的目录，例如「检查这个项目的 remote-mng Skill，先给我看版本和改动，保留本机程序与会话」。

v0.34.0 是首个支持自更新的独立 Skill 版本。v0.33.0 及以前没有独立 ZIP，不能通过此入口将 Skill 回退到这些版本。旧副本缺少更新脚本时，先保留本地改动，再按[独立 Skill 迁移、更新与回退指南](docs/project-skill.md#直接让-agent-更新或回退)引入完整副本。

离线安装时，Claude 会读取本地状态并提示需要新版离线安装包，不会联网查新。将新版安装包带入环境并运行即可更新。也可以让 Claude 核对包的路径和当前活动，在安装后确认组件版本。

在线安装按保存的正式或预览通道查询 GitHub，支持让 Agent 更新或重跑在线脚本。发起程序更新即授权结束当前管理器的全部活动会话。安装器先准备并校验程序，再停止调度、有界退出前台、关闭连接并切换版本。每条会话记录更新编号与关闭结果，远端结束未确认的执行保留待核实状态。旧管理器通过兼容退出流程收尾。详情见[更新与恢复](docs/updates.md)。

独立安装保留兼容版本供回退；受支持的 uv 在线更新在替换前缓存原程序和依赖，供恢复。更新不重新提交远端作业，也不批量更新设备 helper。失败后恢复旧版不等于升级成功；更新后新开 Agent 对话加载新版 Skill。**0.10.0 的设备身份记录和加密凭据库需要兼容程序；存在这些记录时会阻止回退到 0.10.0 之前，防止旧版本误用历史设备身份或丢失凭据能力。** 先审查并恢复兼容配置，不会为回退自动删除你的设置。各版本实际验证范围见对应发布说明；本轮见 [0.44.0 发布说明](docs/releases/v0.44.0.md)。

个人部署规范可以保存在 `~/.claude/remote-mng/USER.md`，自定义 Claude 配置目录时跟随该目录。安装、升级和卸载都不修改这个文件；不要直接修改托管的 `skills/remote-mng` 目录。已存在的用户修改会被保护并报告冲突，不能靠强制覆盖跳过。

## 平台和执行边界

- **Windows 宿主可能限制独立进程创建。** 首次安装应在允许的普通系统终端完成。更新会在最终执行进程中、停止原管理器和切换版本之前检查独立进程创建能力；受限时报告阻碍并保留原版本和运行中的管理器。预先启动过管理器不能证明更新进程也有相同权限。当前受限 Windows 宿主的验收确认了这一保护行为，不能据此宣称全自动升级和回退成功；也不会通过计划任务、其他宿主或弱化进程独立性绕过限制。
- **普通终端与持久 job 不同。** 普通 SSH/Telnet 前台在网络断开或管理器重启后不能自动重接；历史输出可以保留。需要断线后查询的部署和测试应使用受管 job。远端重启不会自动续跑作业，自行脱离受管进程组的业务进程不能完整跟踪。
- **Telnet 是明文协议，也没有天然文件通道。** 需要已有的网络隔离或加密通道；传包另配 SSH 入口。SSH 支持单层 jump、HTTP CONNECT/SOCKS5 代理和有界登录流程，不承诺任意多跳及所有堡垒机菜单。
- **传输恢复有明确范围。** SFTP 支持 SHA-256 读回验证和目录文件级恢复，会增加读回流量；不支持单文件字节级续传。遗留 SCP 仅支持普通文件，缺少端到端摘要验证，不能假定与系统 `scp` 的默认模式完全相同。
- **日志有保留上限。** 本地和 helper 日志会轮转，旧游标落入缺口时明确报告；不能把缺失历史当作没有发生。目标账户决定实际权限，工具不是 Shell 沙箱。
- **设备适配仍需试用。** 回环协议、通用 Linux 和本地更新验收不代表全部 BusyBox 固件、目标设备、专用前台及认证流程均已兼容。Windows 与 WSL 分别使用自己的路径、凭据、管理器和状态目录。
- **真实 CTP 规则尚待现场验证。** 交互测试已通过 SSH/Telnet 模拟器验证，真实入口、提示符、结果、查询和取消规则需按设备资料配置。普通前台的恢复能力不能等同于 helper 作业。
- **预览版还有验收边界。** 桌面、手机和平板布局已有实际检查，真实浏览器 200% 缩放尚未完成验证。此前 v0.9.1 验证中，Agent 使用的是 WSL 中 Claude Code 2.1.306 配合 `deepseek-flash[1m]`，不代表已验证 Anthropic 模型或所有 Agent。具体结果与已知小问题见发布说明。

## 文档入口

| 你想做什么 | 阅读 |
| --- | --- |
| 首次安装、离线更新与目录设置 | [安装指南](docs/distribution.md) · [Claude Skill 接入](docs/claude-skill.md) |
| 跑通第一个业务任务 | [个人试用指南](docs/personal-trial.md) · [项目配方](examples/rmg-project.json) |
| 配置设备、跳板、代理和传包 | [连接基础](docs/transports.md) · [连接与文件恢复](docs/transports-v03.md) |
| 操作交互前台和同一 Shell | [Agent 操作约定](docs/agent-guide.md) · [Shell 命令](docs/shell-v03.md) |
| 管理远端长任务、日志和空间 | [helper 存储与维护](docs/helper-storage-v03.md) |
| 查看更新状态、回退和失败恢复 | [更新指南](docs/updates.md) |
| 独立开发能力、跟随上游版本 | [扩展开发与运行](docs/extensions.md) · [独立发行与同步](docs/independent-distributions.md) |
| 在网页配置、管理和接管 | [开发者控制台指南](docs/console.md) |
| 了解当前版本和验证边界 | [0.44.0 发布说明](docs/releases/v0.44.0.md) · [0.10.0 密码管理](docs/releases/v0.10.0.md) · [0.9.4 标题栏修复](docs/releases/v0.9.4.md) |
| 了解原理和历史演示 | [当前工作原理与实现框架](#工作原理与实现框架) · [交互原理演示](docs/explainer-v02.html) · [0.5 历史记录](docs/v05-validation.md) |

版本命名的历史文档记录当时的范围，不代表新版验证已完成。Agent 的完整参数可从 `rmg schema --json` 和各命令的 `--help` 获取；`python -m remote_mng` 与 `rmg` 使用同一入口。

## 开发与验证

在源码目录使用锁定依赖，开发环境与日常 uv tool 安装分别维护：

```sh
uv sync --locked
uv run rmg --help
uv run --locked python scripts/run_tests.py
uv run ruff check .
```

测试每次使用独立的 `.test-state/managed-runs` 子目录。该次运行的 `evidence` 保存日志、JUnit 和结果。测试进程退出后会自动清理临时夹具。源码升级验收同样保存结果和更新回执，并在确认隔离进程退出后清理。手工保存的截图、录屏和验收文件可放入该次 `evidence`。

```sh
# 预览已核实的待清理文件
uv run --locked python scripts/run_tests.py --recover-only --cleanup-preview
# 跑一轮验收并预览本轮的清理，保留临时文件
uv run --locked python scripts/run_tests.py --cleanup-preview -q
# 补清已完成收尾核对的运行
uv run --locked python scripts/run_tests.py --recover-only
```

下一轮测试会自动补清已核实的记录。提前终止且进程或证据状态仍未知的运行会保留。发布流程在核对正式发行资产后自动清理自己的解包副本。

构建独立包：

```sh
uv sync --frozen --group bundle
uv run --frozen --group bundle python scripts/build_release.py
uv run --frozen python scripts/smoke_release.py --build-result dist/release/build-result.json
```

每个发行标签分别验证 Windows 和 Linux 的离线安装、前一版升级、回退及命令入口。托管 Windows 遇到系统阻止独立进程时会单列结果。具体机型和固件的现场验收单独记录。[本版发布说明](docs/releases/v0.44.0.md) · [发布流水线](.github/workflows/release.yml)

历史验收可按版本查询。[v0.10.4 精简环境](docs/validation-embedded-helper-v0104-20261030.md) · [v0.10.2 Helper 安装](docs/validation-helper-20261030.md) · [v0.10.1 设备移除与 Telnet 直连](docs/validation-device-cleanup-20261028.md)

## 许可证

采用 [MIT License](LICENSE)。第三方依赖保留各自许可证，见 [依赖说明](docs/dependencies.md)。
