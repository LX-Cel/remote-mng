# remote-mng 使用 Wiki

**适用版本 · v0.29.0 私有预览版**

remote-mng 让 Claude Code、Codex 等 Agent 在已配置的设备上运行命令、传文件、执行部署和查看结果。CLI、Agent Skill 和浏览器控制台通过**本地管理器**读取同一份设备、任务和工作流。第一次使用，可以先跑随包模拟器。已经有 SSH 设备的读者，可以直接配置设备，然后完成一次部署。

## 1. 下载并安装

先登录有仓库访问权限的 GitHub 账号，到 v0.29.0 发布页下载安装包和对应的 SHA-256 文件。安装包已包含运行依赖，可以下载后带到离线机器上执行。安装位置取决于 **Agent 实际运行的系统**。Claude Code 在 WSL 中运行时，在 WSL 内安装 Linux 包。[v0.29.0 发布页](https://github.com/LX-Cel/remote-mng/releases/tag/v0.29.0)

| 使用环境 | 安装包 | 安装前检查 |
| --- | --- | --- |
| Windows x86_64 | [Windows 离线安装包](https://github.com/LX-Cel/remote-mng/releases/download/v0.29.0/remote-mng-0.29.0-windows-x86_64-setup.exe) · [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.29.0/remote-mng-0.29.0-windows-x86_64-setup.exe.sha256) | Windows 原生 Claude Code 还需要它自己的 Git Bash 环境。 |
| Linux / WSL x86_64 | [Linux 离线安装包](https://github.com/LX-Cel/remote-mng/releases/download/v0.29.0/remote-mng-0.29.0-linux-x86_64-setup.run) · [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.29.0/remote-mng-0.29.0-linux-x86_64-setup.run.sha256) | v0.29.0 的 glibc 基线是 **2.39**，Ubuntu 24.04 符合这个基线。 |

### Windows

1. 在下载目录打开 PowerShell。下面的命令核对 EXE 与 `.sha256` 文件，两者一致时才启动安装。

   ```powershell
   $installer = '.\remote-mng-0.29.0-windows-x86_64-setup.exe'
   $expected = ((Get-Content ($installer + '.sha256') -TotalCount 1).Trim() -split '\s+')[0]
   $actual = (Get-FileHash $installer -Algorithm SHA256).Hash
   if ($actual -ne $expected) { throw '安装包 SHA-256 校验失败' }
   & $installer
   ```

2. 安装器列出可接入的 Agent 和 Skill 写入目录时，按本机实际使用的客户端选择。也可以先跳过，在第 2 步从网页补装。
3. 安装完成后重开终端应用，运行 `rmg --version`，应显示 `remote-mng 0.29.0`。

![Windows 原生安装器中的 Agent 选择提示](screenshots/01b-windows-installer-agent-selection.png)

### Linux / WSL

1. 在准备运行 Agent 的 Linux / WSL 终端中，切换到下载文件所在目录。先检查架构、glibc 和安装包摘要。

   ```sh
   uname -m
   getconf GNU_LIBC_VERSION
   sha256sum -c remote-mng-0.29.0-linux-x86_64-setup.run.sha256
   ```

2. 确认架构为 `x86_64`、glibc 为 2.39 或更高，并且摘要校验显示 `OK`，再运行安装器。

   ```sh
   chmod +x ./remote-mng-0.29.0-linux-x86_64-setup.run
   ./remote-mng-0.29.0-linux-x86_64-setup.run
   ```

3. 按提示选择 Agent。安装完成后重开终端，运行 `rmg --version`。

![WSL 离线安装实测终端输出和版本核对](screenshots/01-wsl-offline-installer.png)

*图中的 WSL 实测先安装工具，再在控制台接入 Agent。*

## 2. 打开控制台并接入 Agent

1. 运行 `rmg ui`。工具启动本地管理器，并尝试用浏览器打开控制台。浏览器未启动时，可以运行 `rmg ui --no-open`，把返回的完整地址粘贴到本机浏览器。该地址带有本次访问凭证，请保存在本机。
2. 进入左栏「设置」，找到「接入 Agent」。也可以直接运行 `rmg ui --agents` 打开。核对页面显示的**管理器环境和状态目录**，在实际使用的客户端那一行点「接入」并确认。出现「Skill 已安装 · 待客户端验证」后，继续第 4 步。
3. 自定义 Agent 时，点「自定义 Skill 安装目录」，填写该 Agent 会扫描的 **Skills 父目录**。例如填 `/home/me/my-agent/skills`，点「预览安装」核对路径，确认「安装 Skill」。安装器会在下一级建立 `remote-mng/SKILL.md`，并放入其脚本和参考资料。只支持 MCP 的客户端可以按自身要求导入「复制本机 MCP 配置」提供的配置。
4. 在项目目录启动 Claude Code 或已接入的 Agent，**开一个新对话**。发下面这句话，确认它能访问当前管理器。

   > 用 remote-mng 看看有哪些设备，告诉我使用的是哪套管理器。

   屏幕显示“没有设备”也可以是正常结果。只要 CLI 能访问当前管理器，就能继续下面的配置。

![设置中的接入 Agent，显示客户端和 Skill 目录](screenshots/02-agent-setup.png)

## 3. 添加并测试第一台 SSH 设备

1. 点「设备」→「添加设备」。填写设备名、地址、SSH 端口和用户名。设备名是以后告诉 Agent 的别名，例如构建机叫 `lab-build`，验收机叫 `lab-qa`。
2. 选择登录方式。密码填在控制台表单里。用私钥时选择管理器所在系统能读取的密钥文件，或按实际情况选系统 SSH 密钥。在 WSL 中用 Linux 路径，在 Windows 中用 Windows 路径。
3. 点「检查配置并测试」，看一遍变更摘要，再点「保存并测试连接」。只想先登记时，可以用「检查配置」→「保存设备」。
4. 首次连接或密钥变化时，点「核对 SSH 指纹」。从服务器控制台或管理员提供的可信记录取到指纹，与界面中的值比对。按提示填入已核对的值，点「预览保存主机身份」，确认后「保存并重新测试」。

   例如在已确认属于该服务器的管理控制台上，可读取其 Ed25519 主机公钥的 SHA-256 指纹。

   ```sh
   ssh-keygen -E sha256 -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

5. 设备行显示可连接后，继续添加目标机。常用操作可以直接从设备详情进入，例如「打开终端」「传文件」和「测试连接」。

![添加设备表单与连接配置](screenshots/04-device-add.png)

![SSH 主机身份核对界面](screenshots/05-ssh-fingerprint.png)

![设备列表和当前选中设备的使用入口](screenshots/03-device-list.png)

使用 Telnet 时，按设备实际登录方式选「无需登录（直接进入终端）」或相应认证方式。需要传包时，在「独立传包通道」配置 SSH/SFTP 地址和认证。终端账户和传包账户可以分别配置。[设备连接与传输指南](https://github.com/LX-Cel/remote-mng/blob/v0.29.0/docs/console.md)

## 4. 手动打开终端或传一个文件

**打开终端。** 在设备详情点「打开终端」。可以先运行 `hostname` 核对当前设备，再运行 `pwd` 看工作目录。以后也可以直接进左栏「共享终端」，按设备名找当前会话或历史会话。

**上传文件。** 在设备详情点「传文件」，选本地文件，填写远端目录，核对完整目标路径，再点上传。同名冲突出现时，可改名或明确确认覆盖。取日志时切换到「从设备下载」，完成后点「保存到电脑」。传输关闭后，可以从设备的「操作记录」找回传输结果。

网页上传适合单个普通文件，当前上限 512 MiB。SFTP 传输可查看 SHA-256 校验结果。较大文件、目录传输和遗留 SCP 可使用相应的 CLI 或传输选项。[文件传输及校验](https://github.com/LX-Cel/remote-mng/blob/v0.29.0/docs/console.md#手动上传下载与传输记录)

![共享终端中的真实命令和回显](screenshots/06-shared-terminal.png)

*图示为独立的 CLI 编译演示。Agent 命令通过共享会话运行时，也可在这里查看。*

## 5. 让 Agent 完成一次跨设备部署

这一例把构建和运行分到两台机。用已有的 `lab-build` 和 `lab-qa` 实验环境时，先确认设备能连接，项目说明能找到构建、打包、解包、启动和健康检查入口。换自己的项目时，沿用下表的顺序，使用项目原有脚本和路径。

| 步骤 | 执行位置 | 要核对的结果 |
| --- | --- | --- |
| 编译、出包 | `lab-build` | 本次生成的产物路径、构建编号和包摘要。 |
| 传包 | `lab-build` → `lab-qa` | 使用本次产物，确认目标路径及传输后的校验结果。 |
| 解包、启动 | `lab-qa` | 确认可执行文件来自本次包，并取得实际运行状态。 |
| 独立验收 | `lab-qa` | 健康检查通过，且服务报告的构建编号与本次编译一致。 |

在项目目录的 Claude Code 对话中输入这句简短提示词。

> 用 remote-mng 把这个 C 项目在 lab-build 编译出包，部署到 lab-qa，并验证运行的是本次构建。

执行时在「共享终端」选 `lab-build` 或 `lab-qa`，看 Agent 的命令及对应回显。传包走单独通道，在设备操作记录或「任务」里看。完成后，先核对 **包摘要、健康检查、运行中的构建编号**，再接受部署结果。

## 6. 把成功的流程保存下来

已完成一次部署后，可以请 Agent 保存已核验的步骤。

> 用 remote-mng 把刚才跑通的步骤保存为「C 项目部署」工作流，保留构建、传包、启动和独立验收。

也可以在控制台手动配置。

1. 在「工作流」点「新建工作流」，选择手动创建，填写名称。
2. 添加构建或出包步骤，选执行位置。在产物字段填写本步会生成的文件路径，尽量用具体文件名。
3. 添加传文件步骤，选择前一步的产物作为来源，指定目标设备和接收目录。接下来的解包步骤引用该步收到的包。
4. 添加启动和独立验收步骤。每一步都核对所在设备、工作目录和实际命令。首次运行保持同名文件按次确认，需要覆盖时再核对。
5. 保存后点「核对并运行」。确认设备、项目目录和步骤，点「确认并运行」。下次可以按名称让 Agent 运行同一份工作流。

![工作流定义、设备绑定和执行步骤](screenshots/07-workflow.png)

## 7. 查看每一步结果，处理重名和失败

1. 在「工作流」打开本次运行。点某一步查看状态和输出，点「查看原日志」打开该步的日志。需要回看时从「运行记录」选原运行编号，再点「查看」。
2. 传输出现同名且摘要不同时，查看两份文件，确定后选择「仅覆盖这一次并继续」或「保留现有文件并停止」。选择继续时会沿用当前运行，已完成的构建结果可供后续步骤使用。
3. 失败发生在编译、解包或验收时，先打开该步原日志。能重试的失败会提供重试入口。若状态是「结果未知」，先按原操作、会话或作业编号核实，再决定是否重试。
4. 在「任务」打开本次任务，点「查看日志」核对「任务输出」。也可以用设备「操作记录」找命令、传输和后台作业。Agent 也能按原编号查询。例如查看一份工作流运行可调用 `rmg --json workflow status RUN_ID`，其中 `RUN_ID` 替换为真实运行编号。

![工作流运行结果及步骤原日志](screenshots/08-workflow-run.png)

![任务或设备操作记录中的执行证据](screenshots/09-task-evidence.png)

## 8. 迁移设备和共享工作流

- **设备**。在「设备」点「导出设备」，选单台、多台、分组或全部，确认后下载 JSON。接收方进入「导入设备」预览。同配置设备会跳过，同名冲突可改名。导入后按设备详情补齐凭据和主机信任，再手动测试连接。
- **工作流**。选中流程后点「导出分享」。可只分享定义，也可打包选定脚本。接收方预览导入，再绑定自己的设备和项目目录，核对后运行。

## 9. 手边没有设备时，用内置模拟器练习

这个练习使用随安装包提供的回环模拟器。它在独立状态目录里提供 `sim-ssh`、`sim-telnet` 和预先配置的 `sim-prbs` 测试。

1. 在终端运行下列命令。选一个**还不存在的目录**，保留此终端运行。

   ```sh
   rmg test simulator --directory ./remote-mng-simulator
   ```

2. 第一行就绪信息里有 `home`。在第二个终端，将下方示例中的 `SIMULATOR_HOME` 替换为该行的实际路径。

   ```sh
   rmg --home "SIMULATOR_HOME" ui
   ```

3. 在左栏「测试」打开「运行与结果」，点「新建测试」，选 `sim-ssh` 和 `sim-prbs`。选成功样例，保持其余参数使用默认值。点「检查并预览」，再点「确认提交一次」。
4. 点「查看本次测试」，核对本次运行编号、结果、日志和证据。需要保留测试结果时，可以导出 JSON 或 JUnit。结束练习后，到第一个终端按 `Ctrl+C` 停止模拟器。

![随包模拟器中 sim-prbs 的实际通过结果](screenshots/10-simulator-result.png)

交互测试适合有明确提示符、开始证据和结果规则的设备。真实设备需要配置和验证自己的规则。[交互测试指南与 CLI 示例](https://github.com/LX-Cel/remote-mng/blob/v0.29.0/docs/interactive-tests.md)

## 10. 提交可在断线后查询的后台作业

遇到长时间执行的构建、巡检或批处理，可在设备详情的「后台任务」检查 Helper 状态。确认环境支持且获得设备操作授权后，使用该处的安装或更新入口。再让 Agent 提交后台作业，并记下设备名和实际返回的作业 ID。

> 用 remote-mng 在 lab-build 提交一个后台作业，执行项目的夜间构建脚本。告诉我作业 ID，并保留 stdout、stderr 和退出码。

重新连接后，用原 ID 查看执行结果。将以下 `JOB_ID` 替换为提交时的值。

```sh
rmg --json job status lab-build JOB_ID
rmg --json job logs lab-build JOB_ID --stream stdout --offset 0
```

有新日志时，从返回的 `next_offset` 接着读。完成时核对远端退出码，并按项目规则另行验收产物。[后台作业和结果查询](https://github.com/LX-Cel/remote-mng/blob/v0.29.0/docs/agent-guide.md#3-按证据推进按资源查询)

## 常见问题

| 现象 | 可以怎么核对 |
| --- | --- |
| `rmg` 找不到 | 关闭并重开整个终端应用。Windows 用 `Get-Command rmg`，WSL 用 `command -v rmg` 核对入口。 |
| CLI 和管理器版本不同 | 用 `rmg --version` 查 CLI，用 `rmg --json server status` 查看管理器版本和状态目录。核对活动会话，再按原安装方式运行已校验的新版安装器。 |
| 浏览器有设备，Agent 里看不到 | 核对两边是在 Windows 还是 WSL、是否指定了同一个 `--home`。用独立实验目录启动控制台时，告诉 Agent 使用同一个状态目录。安装 Skill 后需开新对话。 |
| SSH 改了指纹 | 用可信来源核对后，进入「核对 SSH 指纹」更新相应端点。 |
| 传包后还想知道服务是否就绪 | 查本次传输的校验，再看独立验收的健康状态和构建编号。 |

网页截图来自 v0.29.0 的隔离环境。Windows 安装图是原生终端截图，WSL 安装图展示实际终端记录。图中的别名、路径及运行编号用于演示，实际使用时以自己的设备配置和项目说明为准。
