# 安装与手动更新

**[v0.42.0 为 GitHub 公开预览版](https://github.com/LX-Cel/remote-mng/releases/tag/v0.42.0)**，可直接下载。使用私有仓库时，需登录有访问权限的 GitHub 账号。下载后核对相应的 SHA-256，再运行或解压。

## 推荐：下载一个离线安装包

安装包内含程序及运行依赖、Agent 接入资源、远端 Linux helper 和安装逻辑。将对应本机系统的一个文件带入内网即可，安装过程不访问 GitHub、Python 软件源或其他外网下载地址，也不需要外部 ZIP、wheel 或下载器。

| 使用环境 | 下载 | 校验文件 | 用法 |
| --- | --- | --- | --- |
| Windows x86_64 | **[离线安装包（EXE）](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-windows-x86_64-setup.exe)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-windows-x86_64-setup.exe.sha256) | 双击安装 |
| Linux / WSL x86_64，glibc ≥ 2.39 | **[离线安装包（RUN）](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-linux-x86_64-setup.run)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-linux-x86_64-setup.run.sha256) | 在 Linux 或 WSL 中赋予执行权限后运行 |
| 团队共用 Claude Code Skill | **[独立 Skill（ZIP）](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-skill.zip)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-skill.zip.sha256) | 解压到项目的 [.claude/skills/](project-skill.md) |
| VS Code 桌面版 ≥ 1.100 | **[插件（VSIX）](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-vscode.vsix)** | [SHA-256](https://github.com/LX-Cel/remote-mng/releases/download/v0.42.0/remote-mng-0.42.0-vscode.vsix.sha256) | [从 VSIX 安装并选择管理器](../extensions/vscode/README.md) |

Windows 可用 `Get-FileHash -Algorithm SHA256 文件路径` 查看摘要，与对应校验文件中的首个字段比较。Linux / WSL 可将安装包和同名 `.sha256` 文件放在同一目录，校验通过后再运行安装包。

```sh
sha256sum --check remote-mng-0.42.0-linux-x86_64-setup.run.sha256 && \
  chmod +x ./remote-mng-0.42.0-linux-x86_64-setup.run && \
  ./remote-mng-0.42.0-linux-x86_64-setup.run
```

`.run` 是包含运行时的原生可执行文件，安装时无需另行下载依赖。安装器会检查内含文件，安装到个人目录，配置当前用户的命令入口并启动管理器。默认无需管理员权限，只有最终验证通过才报告成功。

v0.34.0 起，在线和离线安装器默认只安装程序，取消首次安装的 Agent 选择提示。升级会按原路径核对已有的受管个人 Skill。需要新增个人接入时，在[接入 Agent](#接入-agent)中选择客户端，或使用下方显式参数。团队共用项目 Skill 时，先核对项目目录，避免重复安装同名个人副本。

本次 Linux 制品来自 glibc 2.39 的 Ubuntu 24.04 发行构建，不能用于 glibc 更低的系统；不承诺 Ubuntu 22.04 兼容。Windows 原生 Claude Code 仍需自身的 Git Bash。

**离线更新时带入并运行新版安装包。** 它核验已有安装和候选程序，自动收尾当前管理器的活动会话，再切换版本并验证。任务、远端 job ID 及个人 `USER.md` 可继续查询和使用。同版本完整性校验通过后直接完成，修复运行文件时执行同一退出流程。独立 Skill 另按[项目维护指南](project-skill.md#直接让-agent-更新或回退)更新或回退。

成功后重新打开终端，执行 `rmg ui` 或 `remote-mng ui` 即可打开控制台。无需先启动 Agent；旧终端不会自动获得新的 PATH。接入 Agent 并开启新对话后，可以对它说：

> 使用 remote-mng，检查本地安装并打开状态控制台，引导我配置第一台远程设备。

离线方式会保存在本地。后续 Agent 查询更新或打开控制台时，显示“通过新版离线安装包更新”，不会联网检查 GitHub。程序仍按任务需要连接你授权的远程设备；离线安装不等于远程 SSH/Telnet 工作不需要网络。

当前离线安装器支持新装及受管独立包的更新，**不支持旧 uv/Python 环境的离线迁移**。检测到这类绑定时会在联网和替换环境之前停止并说明原因；不要先卸载旧环境来绕过保护。确需维护旧环境时，使用已验证的在线更新路径，或另行规划环境迁移。

安装包应从可信的项目发布或公司内部制品源取得。带入内网及执行权限遵循公司的现有要求。Windows 宿主禁止独立进程创建时仍可能阻止管理器启动，安装包不会绕过这些限制；按实际结果处理，不能把文件已释放解释为已安装就绪。

## 可选：在线安装

<details>
<summary>展开：网络可用时，使用 install.ps1 / install.sh</summary>

在普通系统终端下载对应脚本，查看内容后运行。两个入口都自动完成选版、下载、摘要与文件检查、安装程序和启动本地管理器。若发行源为私有仓库，需使用有下载权限的账号取得脚本与资产。离线包还适用于未配置 GitHub 身份的目标电脑。

Windows PowerShell：

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/LX-Cel/remote-mng/v0.42.0/install.ps1 -OutFile install.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Linux / WSL：

```sh
curl -fL https://raw.githubusercontent.com/LX-Cel/remote-mng/v0.42.0/install.sh -o install.sh
sh ./install.sh
```

默认优先选择支持新入口的正式发布；当前预览期若尚无兼容正式版，会明确提示并选择兼容预览。`-Preview` / `--preview` 可主动包含预览，指定精确版本属于高级用法。新入口不会把 GitHub 上的新提交直接作为可安装版本。

上方脚本固定来自 v0.42.0，默认不新增个人 Skill。继续使用 v0.33.0 的在线脚本时，若出现 Agent 选择提示，按回车跳过，或在 PowerShell 加 `-Agents none`，在 Linux / WSL 加 `--agents none`。

**手动更新时，重新运行已下载的同一脚本。** 发起程序更新会收尾当前管理器的活动会话。脚本识别现有安装并处理切换，保留已有任务。Agent 的通道选择随安装记录保存，见[更新指南](updates.md)。

如果显示阻碍，按提示处理后再试。安装器会保留被修改的 Skill。正在运行的 0.3 管理器缺少新版安全更新协议，需要你确认普通前台可以断开后再由 Agent 处理。Windows 宿主若不允许独立进程创建，安装脚本也会明确报告。

在线脚本的 Linux/WSL 入口需要 `curl`、`awk`、Info-ZIP `unzip` 和 `sha256sum`；缺失时给出安装建议，不自动 sudo。这些是可选在线脚本的依赖，离线安装包不需要它们。

</details>

## 平台、目录和个人配置

| 环境 | 说明 |
| --- | --- |
| Windows x86_64 | 离线包双击运行；原生 Claude Code 还需已有的 Git Bash |
| WSL / Linux x86_64 | 离线包自带运行时；仍需兼容的 Linux / glibc，WSL 在自身环境中运行 Linux 包 |
| macOS / ARM | 当前未承诺独立发行包支持 |

默认程序目录为 Windows `%LOCALAPPDATA%/remote-mng` 或 Linux `~/.local/share/remote-mng`，状态默认在 `~/.remote-mng`。Windows 和 WSL 分别安装，不共用管理器、认证环境和路径。

安装器为当前用户配置命令入口，保留系统级 PATH。具体结果及修复提示以安装报告为准。已接入独立版程序的个人 Skill 继续使用本机稳定入口。原有独立包仍提供 Windows `bin/Open remote-mng.cmd`、Linux/WSL `bin/open-console.sh`。

### 自己打开控制台

安装或更新后关闭并重新打开终端应用，再运行：

```sh
rmg ui
```

`remote-mng ui` 是同一个入口。它会启动需要的本地管理器并尝试打开浏览器；只获取地址可用 `rmg ui --no-open`。无需先启动 Claude Code。IDE 内的终端、Windows Terminal 的新标签页可能继续继承旧环境，此时需要重启整个 IDE 或终端应用。

Windows 只添加当前用户的 PATH；Linux / WSL 使用 Bash、Zsh、Fish 的用户配置入口。重复安装不重复添加同一个配置区块，不覆盖自定义过的命令或受管区块。安装报告若显示命令配置需要处理，程序本身仍可通过上述固定脚本启动；按报告处理配置冲突后，重新运行同版安装包即可重试。

两个命令默认使用这份安装原有的状态目录。指定其他独立工作区时可使用 `rmg --home /path/to/state ui`；Windows 和 WSL 的命令、路径、管理器与状态分别管理。

### 接入 Agent

项目已有 `.claude/skills/remote-mng/` 时，先核对 Claude Code 加载的实际目录。v0.34.0 首次提供独立 Skill ZIP 和 `rmg skill install --project .`。独立副本的安装、升级和回退见[项目级 Skill](project-skill.md)。

需要跨项目使用个人 Skill 时，运行 `rmg ui --agents` 打开「设置 → Skill 与 MCP」。选择 Claude Code、Codex、OpenCode 或 Hermes，核对将要写入的目录后接入。多个客户端共用目录时，取消接入会同时影响这些客户端。仅使用 MCP 的客户端可以导入「复制本机 MCP 配置」提供的本地 stdio 服务。

**自定义路径填写 Agent 实际扫描的 Skills 父目录。** 例如填写 `/home/me/my-agent/skills`，控制台将预览 `/home/me/my-agent/skills/remote-mng/SKILL.md`。勿把项目的 `.claude/skills/` 作为个人接入目录。接入后新开 Agent 对话，试着说「用 remote-mng 看看有哪些设备」。Windows 和 WSL 分别使用各自环境的 Skill 和管理器。

升级会在原位置刷新仍归本机安装管理且文件完整的个人 Skill。已经移除的副本不会自动补装。遇到个人修改、同名文件或其他管理器的绑定时，先在接入页核对原因，再按需修复。Claude Code 的个人约定保存在 `~/.claude/remote-mng/USER.md`，自定义 Claude 配置目录时跟随该目录。接入、更新和取消接入均保留这个文件。

<details>
<summary>高级：自定义离线安装目录或只安装</summary>

Windows `.exe` 和 Linux `.run` 使用相同参数；通常无需填写。更新时默认沿用能验证归属的原安装目录和状态。

| 参数 | 用途 |
| --- | --- |
| `--install-dir PATH` | 程序目录 |
| `--home PATH` | 状态目录 |
| `--claude-dir PATH` | 旧接口，首次安装时明确要求将个人 Skill 写入指定的 Claude 配置目录 |
| `--agent NAME` | 安装指定客户端的 Skill，可重复指定，例如 `--agent codex --agent opencode` |
| `--skill-dir PATH` | 安装到指定的个人 Skills 父目录，可重复指定 |
| `--agents none` | 跳过新增接入，不能与以上三种 Skill 参数同时使用 |
| `--no-start` | 仅安装，不主动启动管理器 |
| `--json` | 为 Agent 返回结构化结果 |

安装版本由包本身固定，无需 `--version` 或手填程序摘要。自定义临时目录需可写且允许执行，并有足够空间容纳解包内容；公司将临时目录挂载为 `noexec` 时，应使用获准的目录，不能绕过执行策略。

</details>

## 在线脚本的高级目录与版本选择

通常不用填写这些参数。隔离安装、固定版本或自定义 Claude 配置时才需要：

| 目的 | Windows | Linux / WSL |
| --- | --- | --- |
| 精确发布版本 | `-Version vX.Y.Z` | `--version vX.Y.Z` |
| 程序目录 | `-InstallDir PATH` | `--install-dir PATH` |
| 状态目录 | `-StateDir PATH` | `--home PATH` |
| 同时安装指定的个人 Skill | `-Agent codex` | `--agent codex` |
| 自定义个人 Skills 父目录 | `-SkillDir PATH` | `--skill-dir PATH` |
| Claude 配置目录（旧接口） | `-ClaudeDir PATH` | `--claude-dir PATH` |
| 跳过新增接入 | `-Agents none` | `--agents none` |
| 仅安装，不启动 | `-NoStart` | `--no-start` |
| 其他仓库 | `-Repository OWNER/REPO` | `--repository OWNER/REPO` |

精确版本必须实际存在且提供兼容制品。入口校验 GitHub 元数据及精确 SHA256，再检查 ZIP 路径和链接，校验通过后才执行候选安装程序；候选还会核对逐文件清单和运行条件。摘要从选中 release 获取，无需人工复制。

Linux 包依赖 glibc，清单记录构建基线；当前发行 CI 使用 Ubuntu 24.04 / glibc 2.39。0.6 安装器采用 PyInstaller 单文件封装，内含完整独立包，运行时需有可写并允许执行的临时目录。安装后的版本目录仍需完整保留，包括 `_internal`，不能只替换 `rmg.exe`。

## 已发布的 0.4.0 和离线安装

<details>
<summary>展开：已有发布资产的校验与安装，适合 0.4.0、离线或显式维护</summary>

从公开 [GitHub Releases](https://github.com/LX-Cel/remote-mng/releases/tag/v0.4.0) 下载对应 ZIP、`.sha256` 和 `install-release.ps1` / `install-release.sh` 及其摘要。无需登录；阅读脚本并核对脚本摘要后运行。0.4.0 仍使用下列旧入口，不能使用根目录的新入口安装。

Windows PowerShell，在下载目录执行：

```powershell
$scriptHash = ((Get-Content -Raw ./install-release.ps1.sha256).Trim() -split '\s+')[0]
if ((Get-FileHash ./install-release.ps1 -Algorithm SHA256).Hash -ne $scriptHash) { throw 'Installer checksum mismatch' }
$archiveHash = ((Get-Content -Raw ./remote-mng-0.4.0-windows-x86_64.zip.sha256).Trim() -split '\s+')[0]
./install-release.ps1 -Archive ./remote-mng-0.4.0-windows-x86_64.zip -Sha256 $archiveHash
```

Linux / WSL，在下载目录执行：

```sh
sha256sum --check install-release.sh.sha256 && \
  sh ./install-release.sh ./remote-mng-0.4.0-linux-x86_64.zip \
  "$(cut -d ' ' -f 1 ./remote-mng-0.4.0-linux-x86_64.zip.sha256)"
```

v0.4.0 旧安装器会写入个人 Skill，且要求管理器已经显式停止。先核对普通前台、操作及作业 ID，在适合断开时再处理。它不会安全自动停止运行中的旧管理器。安装成功后默认尝试启动，完成后新开 Claude Code 会话。

离线安装也可以使用已有 `rmg` 的底层入口：

```sh
rmg distribution install ./ARTIFACT.zip --sha256 SHA256 --json
```

底层 `distribution` 不替代日常统一更新，仍有严格的停止管理器前置条件。检查受管安装用 `distribution status`，检查 uv 等实际安装方式用 `update status`；不能把没有独立目录解释成没有安装。

公开发布通过 HTTPS 下载；已认证 GitHub CLI 是私有仓库或明确选择私有发行源时的高级后备。不要把 token 写进 URL、脚本或对话。

</details>

## 源码与 uv 维护

<details>
<summary>展开：只供需要源码或维护 Python 环境的开发者</summary>

以下为历史 v0.4.0 的手工安装示例，当时的 `setup` 会写入个人 Skill。从 v0.34.0 起，`rmg setup` 默认只核验程序，即使已设置 `CLAUDE_CONFIG_DIR` 也不会写入该目录。显式传入 `--claude-dir` 才会安装或刷新个人 Skill。准备 Python 3.11+、Git 和 uv 后再执行旧版示例。

```sh
git clone --branch v0.4.0 https://github.com/LX-Cel/remote-mng.git
cd remote-mng
uv tool install .
rmg setup --start-daemon
```

普通 uv tool 安装可使用统一更新，开发环境与日常工具环境分别维护。0.5 的 bootstrap 会先为受支持的 uv 安装保存原环境快照，再进行更新；Windows、WSL 的官方 0.4 wheel 到 0.5 已通过真实验证并保留原 uv 目录。可编辑源码、未知 pip、自定义环境或无法核验的文件会明确阻碍，不自动覆盖；范围见 [0.5 验收记录](v05-validation.md)。

上述 uv 更新路径需要在线发行资源。0.6 离线安装器不会尝试联网补齐 uv 依赖或接管这类环境，不能将“本地有安装包”视为支持离线迁移。

从源码分支手工维护时，Git 更新源码不等于已更新工具环境或 Skill。多命令维护流程仅适合明确选择源码的开发者，见 [Skill 与旧版维护](claude-skill.md#源码手工维护)。

</details>

## 构建和验证

在各目标平台分别执行：

```sh
uv sync --frozen --group bundle
uv run --frozen --group bundle python scripts/build_release.py
uv run --frozen python scripts/smoke_release.py --build-result dist/release/build-result.json
```

构建生成 ZIP、通用 wheel、SHA256、逐文件清单、发布元数据和 `build-result.json`。上方不带前驱参数的 smoke 验证当前包的兼容重装；正式跨版本验收需为 `smoke_release.py` 添加 `--previous-artifact` 和 `--previous-sha256`，并运行 `smoke_update.py --build-result ... --previous-build-result ...` 及 `smoke_source_update.py --build-result ...`。前驱必须来自真实保留的版本，uv 特定测试夹具另按验收记录标识。

smoke 的 Python 充当测试服务器与断言工具；被测 CLI、后台 daemon、Skill 绑定来自独立包，使用隔离安装和状态目录。分发层覆盖含中文、空格与单引号的路径、SSH 返回码、SFTP、Telnet 去重和兼容回退；Linux 还运行真实 detached helper 作业并核对副作用恰好一次。worker 层另验证真实更新进程、管理器停启、进度页和离线回退，GitHub 传输使用固定本地资产夹具，不替换安装器或管理器。边界与实际结果见 [0.4 验收记录](v04-validation.md)。

双平台验收发布包、前驱升级和回退后，发布任务逐项核对资产并发布草稿。托管 Windows 如遇进程限制，会验证安装和管理器均已保留。普通 Windows 的周期任务要求完成独立更新和回退。[发布流水线](../.github/workflows/release.yml) · [依赖与验收环境](dependencies.md)

## 历史发行验收

0.6 的 Ubuntu 22.04 发行验收全部通过，Windows 仍受宿主进程创建等条件限制，正式自动发布未执行。当时的 [v0.6.0 预发布](https://github.com/LX-Cel/remote-mng/releases/tag/v0.6.0) 使用通过验收的 Linux CI 制品和经过完整本地离线安装、官方 0.5 升级及分发回退的 Windows 制品，未使用失败的 Windows CI 包。完整来源与摘要见 [0.6 验收记录](v06-validation.md)。

0.4.0 本地 Windows 分发层验收通过；当时 Codex 宿主中的 worker 自动更新受到嵌套 Job Object 限制，已验证会提前报告阻碍并保留原状态，结果标记为 `passed_blocked_safely`，不能称为自动更新成功。该版本的完整自动更新成功记录需在允许独立进程的环境取得。普通终端也须经过实际检查，预启动不能保证后续更新进程具有相同权限。

历史 0.3.0 验收中，GitHub 托管 Windows runner 的独立 daemon 启动被拒绝；该版 Windows 资产在普通本机环境从固定提交构建并通过当时的完整分发 smoke，Linux 资产来自通过 smoke 的 Ubuntu 22.04 CI。具体来源、摘要与历史检查见 [0.3 交付总表](v03-validation.md)，不据此推断 0.4 发布流水线已经通过。
