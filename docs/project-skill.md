# 在项目里共享 Claude Code Skill

把 Skill 放进项目一次，成员拉取仓库就能让 Agent 检查并准备工具。仓库保存操作说明、版本要求和启动脚本。程序、设备、凭据和任务记录都留在成员自己的电脑上。

## 从 Skill 开始

1. 下载 [v0.41.1 独立 Skill ZIP](https://github.com/LX-Cel/remote-mng/releases/download/v0.41.1/remote-mng-0.41.1-skill.zip) 和 [SHA-256 校验文件](https://github.com/LX-Cel/remote-mng/releases/download/v0.41.1/remote-mng-0.41.1-skill.zip.sha256)，或从可信来源取得团队指定版本。核对摘要后，解压至业务项目的 `.claude/skills/`，确认得到 `.claude/skills/remote-mng/SKILL.md`。如已存在同名目录，先比较差异，避免覆盖个人改动。
2. 审阅 `scripts/rmg.sh`、`scripts/prepare.sh` 和其余文件，把完整的 `.claude/skills/remote-mng/` 纳入 Git，包括隐藏的清单与换行规则。无需把程序 ZIP 或设备配置放进 Git。
3. 成员在可信项目里打开新的 Claude Code 会话，可以直接说「用项目的 remote-mng Skill 检查本机程序，缺少时允许下载并校验指定版本，先告诉我版本，不连接设备。」

Agent 先运行项目入口的 `--version`。有兼容版本时直接使用。只有收到 `RMG_SKILL_NEEDS_CLI` 时，才经授权单独运行 `--prepare`。脚本按版本和系统选择官方 GitHub Release 的独立程序 ZIP，核对校验文件、包内清单、各文件摘要及实际版本后放入用户目录。它不会写入 PATH、替换个人安装、重启管理器或执行上次的业务命令。

v0.34.0 首次提供独立 Skill ZIP 和 `rmg skill install --project .`。v0.41.1 Skill 调用业务命令需要 v0.41.1 或更高版本的程序。自更新和回退 Skill 本身无需安装程序。维护者也可在本仓库锁定的开发环境中运行 `python scripts/build_project_skill.py --output .test-state/skill` 构建，再追加 `--verify` 核对。在线准备程序只会获取对应标签已发布的 CLI。

## 直接让 Agent 更新或回退

团队通常只需一名维护者升级。其他成员按平常方式拉取经过评审的 Git 变更，重新打开 Agent 会话就能加载新说明。无需给每个人安装个人 Skill，也无需先安装 remote-mng。新装工具默认不再写入个人 Skill。若已有同名个人副本，请说清要操作哪个项目，检查结果会提示两个副本共存。

| 想做的事 | 可以直接对 Agent 说 |
| --- | --- |
| 只检查 | 「检查这个项目的 remote-mng Skill，告诉我版本和文件变化，先不更新。」 |
| 升级 | 「把本项目的 remote-mng Skill 更新到团队指定版本，备份旧版并验证结果，先不提交。」 |
| 回退 | 「把项目的 remote-mng Skill 回退到上一次升级前的版本，验证文件已经恢复。」 |
| 离线升级 | 「用我提供的 Skill ZIP 和 SHA-256 更新本项目的 remote-mng Skill，全程离线。」 |

Agent 会检查本地清单，预览目标版本及变动文件。在获得替换授权后，它会保存并重新验证原版备份，使用已预览的包切换目录，最后复查版本和文件摘要。个人指引、工具安装、设备状态、运行中的任务与会话均保持原样。新版本对程序的要求可能变化，下一次业务操作时再按需准备。**只更新 Skill 无需执行 `rmg update`。**

**v0.34.0 是首个支持自更新的独立 Skill。** 已有 v0.34.0 至 v0.41.0 的独立副本时，可让 Agent 先检查 v0.41.1，核对版本、目录和校验值后再更新。同版本返回 `state=unchanged`。切换前保存的备份可用于回退。v0.33.0 及以前没有独立 ZIP，不能通过此入口回退到那些版本。程序升级与回退另见[更新指南](updates.md)。

旧副本缺少 `scripts/skill-update.sh` 时，需要一次迁移。核对 Git 差异并另存旧目录，再从可信的新版独立 ZIP 引入完整副本，勿在旧目录上混合解压。也可使用 v0.34.0 或更高版本的 CLI 按下一节安装项目副本。个人绑定版仍由个人安装维护。

### 检查来源与恢复

独立 Skill 包含 [Agent 操作步骤](../src/remote_mng/assets/claude_skill/remote-mng/references/skill-updates.md)。Windows 用 Git Bash 和系统 Windows PowerShell，Linux / WSL 使用 Bash 和系统 Python 3.8 以上。需要手工排查时，可在项目根目录运行以下命令。

```sh
updater=.claude/skills/remote-mng/scripts/skill-update.sh
bash "$updater" status
bash "$updater" check
bash "$updater" history
```

- 默认检查 LX-Cel/remote-mng 的 GitHub Releases，在提供独立 Skill ZIP、大小和 SHA-256 的发行版中按版本号选择，包含预览版。私库可用 `RMG_SKILL_DOWNLOAD=gh` 复用本机已登录的 GitHub CLI。指定版本使用 `check --version X.Y.Z`。来源没有可用资产时停止。
- 内网可将 `RMG_SKILL_MIRROR` 指向可信 HTTPS 目录。目录下提供 `latest.json`、`X.Y.Z.json` 与 `remote-mng-X.Y.Z-skill.zip`。每个 JSON 包含字符串 `version`、64 位十六进制字符串 `sha256` 和整数字节数 `size`。镜像使用 curl，禁止跳转或回退到 GitHub，只影响 Skill 更新。在线暂存需要支持硬链接的本地磁盘。
- 离线使用 `check --offline "$SKILL_ZIP" "$SHA256"`，提供本地 Skill ZIP 绝对路径及可信渠道确认的摘要。在线包和摘要来自同一来源，需要独立固定摘要时请用离线方式。
- 本机有备份时，`check --backup "$SHA256"` 可预览和当前版本的差异。回退也会备份新版，可用同样的方式离线恢复。
- 检查只将预览包放在项目外。更新、回退使用当前清单和指定包的 SHA-256，不重新联网。计划与备份位于本机缓存根目录的 `skill-updates/项目路径摘要/`。换电脑或移动项目后本机记录不会跟随，可指定旧版本、使用可信旧 ZIP 或在 Git 中评审并还原对应改动。未授权时 Agent 不会提交或推送。
- 本地修改、陌生文件、校验失败和正在写入的目录会阻止替换。若中断，先检查 `status`、`history` 和同级 `.remote-mng-swap.*`，保留其中的 `previous` 或 `unverified` 供核对，避免重复写入或直接清锁。

## 已有 CLI 的维护者

在可信项目的根目录运行以下命令，也可把 `.` 换成已有项目目录。请传入项目根目录，工具会自动添加 `.claude/skills/remote-mng`。用户主目录、个人 Claude 配置目录和项目内已有的 `.claude` 目录受保护，不能作为项目根目录。

Windows 独立安装的 `rmg` 管理命令在 PowerShell 或命令提示符中运行。仅使用 Git Bash 时，可将下面命令开头的 `rmg` 换成默认安装的 `"$LOCALAPPDATA/remote-mng/commands/rmg.sh"`。Linux 和 WSL 直接在本机终端运行。

```sh
rmg skill install --project .
rmg skill status --project . --json
git status --short --untracked-files=all -- .claude/skills/remote-mng
```

确认 `scope` 为 `project`、`integrity` 为 `verified`、`cli_compatible` 为 `true`。审阅后只将 `.claude/skills/remote-mng/` 纳入版本管理，包括两个隐藏文件。若项目已经忽略 `.claude/`，先检查忽略规则，避免把其他配置一起提交。

| 目录内的文件 | 用途 |
| --- | --- |
| `SKILL.md` 与 `references/` | 随当前版本提供的通用说明 |
| `scripts/rmg.sh`、`scripts/prepare.sh` | 查找成员本机程序，按需准备指定版本，检查版本后再转发命令 |
| `scripts/skill-update.sh`、`scripts/skill-files.sh`、`scripts/skill-release.sh` | 独立检查、验证、备份及切换 Skill |
| `.remote-mng-install.json` | 记录版本、相对文件名和 SHA-256 摘要 |
| `.gitattributes` | 仅在这个目录内固定 LF 换行，避免跨系统检出后脚本失效或摘要变化 |

项目安装不修改项目的 `CLAUDE.md`、Claude 权限、个人 Skill 或 PATH，不启动管理器，不连接设备，也不会自动提交。它不会复制个人解释器路径、管理器地址、设备配置、会话记录或密钥。状态输出含本机目录，留在本机排查即可。团队约定写在项目已有的文档或 `CLAUDE.md`，避免手改以上托管文件。

## 手工检查与离线准备

在项目根目录用 Bash 执行。Windows 原生使用 Git Bash 和系统 Windows PowerShell。Linux / WSL 准备程序时需要系统 Python 3.8 或更高版本。两者均需 x86_64，在线准备默认使用 curl，Linux 还须满足所选发行包的 glibc 要求。

```sh
entry=.claude/skills/remote-mng/scripts/rmg.sh
bash "$entry" --version
```

缺少兼容程序且允许下载时，运行下面的命令。明确执行 `--prepare` 会准备项目要求的精确版本，已准备好时直接复用。普通命令不会自动下载。

```sh
bash "$entry" --prepare
bash "$entry" --version
```

若默认下载受限，已登录并有仓库访问权限的成员可选 `RMG_SKILL_DOWNLOAD=gh bash "$entry" --prepare`。下载源固定为 `github.com/LX-Cel/remote-mng` 的对应版本，绝不把令牌交给 Agent。离线时，先从可信发行记录取得对应系统的 `remote-mng-版本号-平台-x86_64.zip` 和 SHA-256。传入本机 ZIP 的绝对路径与独立核对过的 64 位十六进制摘要。

```sh
bash "$entry" --prepare --offline "$ZIP" "$SHA256"
bash "$entry" --version
```

收到校验错误时停止，核对项目来源、版本与下载文件。校验文件与程序来自同一个发行渠道。若团队要求独立固定摘要，使用离线方式配合团队审核的 SHA-256。

## 版本与状态放在哪里

程序选择顺序为显式指定的 `RMG_CLI`、已准备的精确版本、本机 PATH 上唯一的兼容 `rmg`。配置了 `RMG_CLI` 时，`--prepare` 会停止并提示核对指定入口。个人也装有同名 Skill 时，先核对 Agent 使用的是项目下的脚本。宿主的技能加载和权限设置仍然生效。

Windows 缓存根目录为 `%LOCALAPPDATA%\remote-mng-skill`，Linux / WSL 为 `~/.local/share/remote-mng-skill`。可在成员本机用 `RMG_SKILL_HOME` 指定项目之外的绝对目录。程序位于 `runtimes/平台/版本`，默认状态位于 `state/平台/版本`。同一用户的多个项目使用同一平台、同一缓存版本时共用这份状态。切换版本后，旧状态保留，新版本需要重新配置设备。已设置 `RMG_HOME` 时沿用显式设置，切换前先核对是否有正在使用该目录的管理器。

需要打开同一份控制台时运行 `bash "$entry" ui`。希望沿用日常安装与设备配置时选择对应的 `RMG_CLI`。

自动查找 PATH 时会拒绝来自当前项目或相对路径的候选项。Windows 独立安装由 `commands/rmg.cmd` 定位同目录的 `rmg.sh`，保留该安装绑定的管理器目录，远程参数避免经过批处理二次解析。本地 Windows 文件用 `C:/...` 或相对路径，远端路径用 `/...`。

找不到程序、存在多个入口或版本不符时，脚本会停止并写入标准错误。可先升级对应系统的本机工具、重新打开终端，或在**启动 Claude Code 的本机环境**中设置 `RMG_CLI`。它只接受一个可信可执行文件的绝对路径，不接受带参数的命令行，也不会在指定路径失效后自动换用另一个程序。

Linux / WSL 默认独立安装

```sh
export RMG_CLI="$HOME/.local/share/remote-mng/commands/rmg"
```

Windows Git Bash 默认独立安装

```sh
export RMG_CLI="$LOCALAPPDATA/remote-mng/commands/rmg.sh"
```

若 Windows 旧安装缺少 `commands/rmg.sh`，可更新本机安装，或将 `RMG_CLI` 指向其他已核实的新版 `rmg.exe`。直接指定独立可执行文件时，若管理器使用非默认目录，请同时核对本机 `RMG_HOME`。不要把个人环境变量写进仓库。安装方式见 [安装与分发](distribution.md)。

## 用已有 CLI 检查、升级和移除

`rmg skill status --project .` 只读检查目录和当前调用它的 CLI。它不会执行项目脚本，也不会探测 PATH 上的其他程序。脚本在实际调用时先用 `--version` 检查候选程序，再转发原参数、标准输入和退出码。

- `integrity=absent` 表示项目中尚无 Skill。`modified`、`unknown` 或 `unsafe` 时核对 `issues`、文件差异及目录链接。安装和卸载都会保留无法验证的文件。先备份手工改动，再由维护者决定如何合并。清单可用于发现改动，仓库来源及脚本仍需单独审核。
- `cli_compatible=false` 表示本机版本不符合项目要求。按 [更新指南](updates.md) 更新本机程序，不要用旧版本降低团队的 Skill 版本。
- `update_available=true` 表示本机带有更新的 Skill。维护者确认团队可使用相应版本后，再次运行 `rmg skill install --project .`，检查状态并审阅 Git 差异。同一版本内容没有变化时返回 `unchanged`。个人安装升级不会自动重写项目目录。
- 团队确定移除时，运行 `rmg skill uninstall --project .`，只移除该项目内通过校验的托管 Skill。提交并同步这次变更后，其他成员的项目副本也会移除。个人安装、配置及运行历史保留。

`--project` 与 `--claude-dir` 互斥。省略 `--project` 时仍使用 [个人 Skill](claude-skill.md) 的安装与检查规则。
