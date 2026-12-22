# 安装工具和 Claude Code Skill

只使用本地控制台或 CLI 时无需安装 Skill。要让 Claude Code 调用工具，在项目共用的 Skill 和本机绑定的个人 Skill 中选一种即可。网页可查看设备、任务、日志和更新状态，MCP 可选。

## 安装与更新

**团队共用时先检查项目。** 如果已有 `.claude/skills/remote-mng/`，核对 Claude Code 实际加载的目录，避免再装同名个人副本。独立 Skill 的获取、核验、更新与回退见[项目级 Skill 与团队使用](project-skill.md)。当前源码提供独立 Skill ZIP 的构建工具和 `rmg skill install --project .`，已发布的 v0.33.0 尚未提供这份 ZIP 或 `--project` 参数。

从 [README](../README.md#一次安装之后用自然语言)下载离线安装器。Windows 双击 EXE，Linux/WSL 运行 RUN。使用 v0.33.0 时，若出现 Agent 选择提示，按回车或输入 `0` 即可跳过。当前源码已取消默认选择提示，首次安装程序不会自动新增个人 Skill。

完整离线安装器不依赖联网下载，也不要求预装 Python、uv 或 GitHub CLI。可选在线脚本与旧版维护见 [高级安装指南](distribution.md)。

Windows 原生、WSL 和 Linux 各自安装，工具路径、认证环境和状态目录不混用。Windows 原生 Claude Code 需要 Git Bash。部分 Windows 宿主限制独立后台进程，安装和更新会据实际结果给出阻碍；不能通过已预启动管理器推断后续更新也一定成功，不能借计划任务或其他宿主绕过限制。

## 开始个人试用

需要跨项目使用个人 Skill 时，运行 `rmg ui --agents` 打开「设置 → 接入 Agent」，选择 Claude Code，核对目标目录后接入。默认写入 `~/.claude/skills/remote-mng/`。若设置了 `CLAUDE_CONFIG_DIR`，请核对所选目录下的 `skills/remote-mng/`。接入不会添加 MCP、修改业务项目的 CLAUDE.md、认证配置或宿主权限规则。个人 Skill 的加载机制见 [Claude Code 官方文档](https://code.claude.com/docs/en/skills)。

接入后在业务仓库开启**新的 Claude Code 会话**，可以这样描述任务。

> 使用 remote-mng，检查 lab 设备并打开本地状态控制台。把本次构建产物上传，按照我的脚本部署和验证。建立任务档案，保存步骤和作业 ID；结果不明时先查原任务，不要重复部署。

或明确使用 Skill：

```text
/remote-mng 先检查本地工具和测试设备，再打开控制台
```

Claude 用 Skill 的入口调用 `rmg schema`、`doctor`、任务、会话和作业命令；用户从网页看设备状态、步骤证据及日志。`/remote-mng` 是可选显式入口。宿主的 Skill 启用条件与权限设置仍然生效，安装文件不会绕过这些条件。

首次连接需提供目标别名、SSH/Telnet 地址与端口、认证引用、传包入口和业务验证条件。用户可在本机用 `rmg target password set` 隐藏输入并保存设备密码。私钥只提供本地路径，私钥口令可由本机环境变量引用。密码和私钥内容应留在本机。[CLI 密码与凭据库](agent-guide.md#在本机终端保存设备密码)

构建命令、部署脚本和业务成功标准由业务项目提供。Skill 是通用远程操作说明，不内置某个测试产品的命令。完整试用顺序及个人配方见 [个人试用指南](personal-trial.md)。

## 为什么能跨项目工作

绑定本机安装的个人 Skill 包含以下文件。

- `SKILL.md`：触发条件、入口、任务和结果判断约定。
- `references/`：连接配置、传包、可靠交互、长作业和个人任务等按需说明。
- `scripts/rmg.sh`：进入工具安装环境，调用同一个 CLI。

Claude 从个人 Skill 的实际目录调用入口，不需要切回 remote-mng 源码仓库，也不依赖宿主启动时的 PATH 包含 `rmg`。入口保持业务当前目录、标准输入输出和退出码，文本使用 UTF-8，并隔离当前目录和 `PYTHONPATH` 对工具模块的遮蔽。

Windows Git Bash 调用原生程序时，包装入口会禁止 MSYS 参数自动转换，防止远端 `/tmp/...` 被改为 Windows 路径。本地文件使用 `C:/...` 或相对路径，不依赖 `/c/...` 自动转换。这个处理不需要修改业务仓库的 `.claude/settings.json`。

Skill 入口只封装本地启动，不另建一套远程连接。CLI、本地管理进程和网页应使用相同的 `RMG_HOME` 或绝对 `--home`，才能看到同一组任务。

## 升级旧版本

只想更新或回退独立 Skill 时，指定实际目录，例如「先检查这个项目的 remote-mng Skill 版本和可用更新，保留本机程序和会话」。带有 `scripts/skill-update.sh` 的独立副本即使放在个人目录，也按[独立 Skill 维护流程](project-skill.md#直接让-agent-更新或回退)处理。

要升级程序时，可以告诉 Claude「更新 remote-mng 程序」。离线安装需要带入并运行新版完整安装包，在线安装使用已有更新入口。发起程序更新会结束当前管理器的活动会话。安装器先校验程序，再按旧管理器支持的退出能力收尾，保留任务和原 job ID。旧 uv/Python 环境暂不支持离线迁移。[程序更新与恢复](updates.md)

原安装中归属和完整性可核验的受管个人 Skill 会按原路径刷新。已取消的接入不会自动补装。若遇到个人修改、文件缺失或绑定冲突，先在「设置 → 接入 Agent」核对原因，保留自定义内容后再处理。

## 源码手工维护

<details>
<summary>展开：只适合明确选择源码或 Python 环境维护的开发者</summary>

准备 Python 3.11+、Git 和 uv。以下以 v0.33.0 为例，若只要工具，使用 `--core-only` 避免该版本因设置了 `CLAUDE_CONFIG_DIR` 而写入个人 Skill。

```sh
git clone --branch v0.33.0 https://github.com/LX-Cel/remote-mng.git
cd remote-mng
uv tool install .
rmg setup --core-only --start-daemon
```

当前源码的 `rmg setup` 已默认跳过个人接入，即使设置了 `CLAUDE_CONFIG_DIR` 也不会写入该目录。显式指定 `rmg setup --claude-dir /path/to/claude-config` 才会安装或刷新个人 Skill。普通 uv 环境会绑定持久工具路径，一次性临时环境不适合作为安装位置。若工具目录不在 PATH，按 uv 提示运行 `uv tool update-shell` 并重开终端。

手工升级源码安装时，先让 Agent 核对活动前台、操作和原 job ID；在源码仓库中选择已核验的 tag 或提交，处理本地修改，不能用 reset 覆盖。确认普通前台可以断开后，在实际安装环境中停止管理器，再重装：

```sh
rmg server stop
uv tool install --reinstall .
rmg setup --core-only --start-daemon
rmg doctor --json
```

上述手工维护流程只更新程序，缺少统一更新器的完整事务保护。`git pull` 只更新源码。需要同步个人 Skill 时，核对所选目录和原有接入后，通过接入页处理。日常优先使用安装脚本或 Agent 统一更新。

重启后按原 ID 查询持久 job。普通终端不会自动接回，不能因为旧前台消失就重发测试。个人 Skill 如有更新，新开 Claude 会话加载新说明。凭据环境变量也必须在新管理进程启动时存在。

</details>

## 完整性保护与卸载

在「设置 → 接入 Agent」核对受管个人 Skill 的路径和状态，再按需修复或取消接入。独立副本另按[项目级 Skill 指南](project-skill.md)管理。

使用旧版 Claude 个人接入命令时，先运行 `rmg skill status --json` 核对目录。明确需要安装或刷新时使用 `rmg skill install`，确认要移除该个人副本时使用 `rmg skill uninstall`。相同内容重复安装不会创建副本。已有同名非受管目录、被用户修改的文件或额外文件会阻止覆盖和卸载。

需要保留自定义内容时，先备份并把整个同名 Skill 目录移到别处，再安装新版本；也可以恢复原文件、移走额外文件后重试。仅删掉一个已修改的必需文件会变成“文件缺失”，仍不能通过完整性检查。不要用强制覆盖跳过保护。

后续个人约定放到 `~/.claude/remote-mng/USER.md`；自定义 Claude 配置目录时跟随该目录，实际路径由 `skill status --json` 的 `user_extension.path` 返回。安装后的 Skill 会指导 Agent 在文件存在时读取。安装、更新和卸载都不会创建或修改该文件，其变化也不会导致托管 Skill 完整性冲突。原来直接修改托管目录的内容仍受保护，不自动搬移。具体示例和更新状态见 [更新指南](updates.md#保留个人-skill-约定)。

卸载只处理安装清单验证通过的 Skill，不删除设备配置、本地任务、远端 helper 或作业。工具环境移动或删除后，用可用的持久工具环境重新安装；完整性正常时可更新绑定。

自定义或隔离测试目录可显式指定：

```sh
rmg skill install --claude-dir /path/to/claude-config
rmg skill status --claude-dir /path/to/claude-config --json
```

参数是 Claude 配置目录，安装器在其中创建 `skills/remote-mng`。后续 Claude 会话也必须使用该配置目录。

## 源 Skill 与安装后的 Skill

原始资源位于 `src/remote_mng/assets/claude_skill/remote-mng/`。团队分发请按[项目级 Skill 指南](project-skill.md)从源码生成完整副本并核验。个人接入生成的启动脚本绑定本机 Python 路径或独立包稳定入口，请勿把这份个人副本复制到其他机器或提交到业务仓库。

各版本的适用平台和安装包见[安装指南](distribution.md)。[0.6 历史记录](v06-validation.md)、[0.5 历史记录](v05-validation.md)、[0.4 历史记录](v04-validation.md)、[0.3 历史记录](v03-validation.md) 分别记录当时范围，不能替代本版验收。
