# 持久作业、重连查询与取消

使用场景：非交互的远端构建、部署脚本、测试或其他长任务，需要在 CLI、Claude 会话或本地管理进程退出后继续查询。先将 `<SKILL_BASE_DIR>`、`TARGET`、路径及 `JOB_ID` 换成实际值。

已进入 CTP 前台的 TI 使用 [交互测试任务](testing.md)。它由本地管理器持有会话，不安装 helper；其断线恢复范围与这里的远端持久作业不同。不能用 `job start` 包装 TI 前台输入来声称获得相同的持久保证。

接续已有部署时，先按 [续办已有工作](tasks.md#续办已有工作) 核对原 task/step 记录与本次作业所需脚本。安装 helper 只补持久作业能力，不需要重跑已完成的上传、解包或部署；提交的脚本也只包含本轮长任务所需动作。

## 能力和前置条件

受管作业要求目标具有 POSIX shell、Linux `/proc`（含 boot ID 与进程身份信息）、`setsid` 及常见 Shell 工具。辅助程序不依赖远端 Python/Node，不新增监听端口，在用户目录按需执行。Telnet 可使用 `shell: "auto"`，在每次独立命令连接上先观察就绪、完成只读随机标记验证，再在同一连接发送 Helper 操作；只有已经确认环境时才明确选择 `posix`。没有登录步骤的新 Telnet 默认 `auto`；有 `login_steps` / `login_flow` 的配置默认 `unknown`，必须明确选择所需模式。

openUBMC 等精简系统需按实际能力判断，不能仅凭 SSH/Telnet 已连接或产品名称宣布支持。`helper_shell_required` 只表示配置尚未允许 Shell，不能判定设备是受限 CLP；原设备可以在卡片点击“自动识别并检查”保留凭据并显式开启检测。`login_required` 先补正确登录步骤；`shell_not_confirmed` 先核对当前连接已到 Shell，不能以另一 SSH 连接的成功作为证据。明确的 `unknown` 禁止 Shell 探测；专用前台不改成 `posix` 绕过检查。Telnet root 和 SSH Administrator 各用本连接已有权限，工具不提权、不要求改用 SSH。

工具可复用已有 BusyBox 的 applet，但不会安装或替换系统 BusyBox。`helper_home_unavailable` 或 `helper_directory_unwritable` 应先运行 `helper storage TARGET` 检查实际账号与目录，不能盲目改到 `/tmp`：更换目录不会迁移已有作业，临时目录也可能丢失记录。缺少命令功能时按错误说明处理，不重放业务命令。模拟器验证不等于真实 openUBMC 固件已验收。

目录检查通过主 SSH/Telnet 连接执行，小量临时写入后清理；不会使用独立的 SSH 传包账号。可追加 `--path /专用目录`。核对 `execution` 的实际 UID、`candidates` 的 `writable`/`persistence` 和 `relocation`，仅在本次任务授权涵盖所选目录及临时性取舍时应用：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper storage TARGET
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper install-at TARGET PATH --plan-id PLAN_ID --revision REVISION --generation GENERATION --confirm
```

PATH、PLAN_ID、REVISION、GENERATION 必须来自刚才检查，不猜值。旧目录已有 Helper/任务数据或本地作业历史时不换目录，继续原位置检查/更新。检查计划仅可提交一次；结果丢失先查 `helper health` 和配置，不能重放安装。`config_saved=true` 但安装报错表示新目录已保存，保留它并核实状态。禁止 chmod 777、自动提权、删除冲突路径或移动旧作业来绕过失败。SSH Administrator 文件上传和 Telnet root Helper 各用自身权限，不能把前者失败误判为后者的安装权限。

**首次向一个目标提交作业前，先检查辅助程序；不要通过 `job start` 探测是否已安装。**

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json target inspect TARGET
```

检查 `checks` 中 `helper` 和 `job_dependencies` 的 `state` 是否为 `pass`。`warning`、`not_checked` 或连接未确认都不是通过。若缺少辅助程序、本次工作确实需要持久作业，且安装已在当前任务授权范围内，完成安装后再次检查；已安装且检查通过的目标直接复用：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper install TARGET
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json target inspect TARGET
```

安装位置由目标 `helper_dir` 决定，默认 `~/.local/share/remote-mng`，选择私有、可写的持久存储目录。安装会检查目标能力并原子替换辅助脚本，再验证正式路径可读取且协议正确，保留现有作业记录。安装后仍应复查存储与依赖，不能仅凭安装回包认定长任务已经可用。不要为错误结果自动安装系统包或更改服务器服务策略。

## 提交前确定稳定 ID

先为**一个逻辑任务**确定唯一 `JOB_ID` 并保存。ID 为 1–64 个 ASCII 字母、数字、`.`、`_` 或 `-`，首字符必须是字母或数字。可以使用用户已有发布/测试标识，或生成新的唯一标识；不要把文档中的 `JOB_ID` 字面量用于不同任务。

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job start TARGET --script ./remote-task.sh --cwd /REMOTE/DIRECTORY --job-id JOB_ID
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job status TARGET JOB_ID
```

`--script` 是本地 UTF-8 脚本，内容通过远端 Shell 执行；可用 `--script -` 提供完整脚本并关闭 stdin，也可把短命令作为一个引用好的位置参数。`--cwd` 与重复的 `--env NAME=VALUE` 显式设置本次环境，不继承交互会话。

保存 `target`、`job_id` 与返回的 `operation_id`。同一 ID 和同一命令/目录/环境只对应已有作业；内容不同会报冲突，已完成 ID 也不会重跑。新逻辑任务用新 ID；未知提交继续用原 ID 查询，不能换 ID 重试。

## 读取状态与日志

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job status TARGET JOB_ID
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job logs TARGET JOB_ID --stream stdout --offset 0 --limit 65536
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job logs TARGET JOB_ID --stream stderr --offset 0 --limit 65536
```

首次读取使用 0，后续对每个流分别保存并使用 `next_offset`。偏移单位为字节，`eof` 只说明当前快照读尽，不能视为作业结束。需要精确字节时使用 `data_base64`；用户入口可能遮罩已知凭据，不能把它宣称为未经修改的原始证据。文本按目标 `encoding` 解码，任意字节分页可能切开多字节字符。

状态语义：

- `running`：监督进程的身份仍得到核实；不代表业务正常或应用健康。
- `succeeded` / `failed`：已取得持久退出记录；结合 `exit_code`、日志与业务判据判断。
- `unknown`：缺少足够证据，例如远端重启、进程身份变化或退出记录丢失；不能推断“未执行”。

提交响应丢失时检查错误详情中的 `job_id`、`operation_id`，继续 `job status`。忘记标识时，可查询：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job list TARGET
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json operation list
```

只有核对正确目标与记录后才能继续跟踪。若出现 `job_not_found`，先检查目标、运行环境、状态目录与远端记录是否仍在；响应丢失或记录不见不能证明原命令从未执行。查询不会自动恢复或重放未知任务。

按 `error.code`（或任务步骤的 `error.code`）区分恢复路径：

- `helper_not_installed`：工具确认辅助程序缺失、此次作业命令未执行。按上面的授权范围安装并复查后，可以用**相同** task ID、step ID、job ID 和参数继续；这是工具允许的确定拒绝恢复分支。
- `helper_upgrade_required`：旧 helper 缺少日志配额协议，此次提交在业务执行前被拒绝。按已授权范围重新 `helper install` 后，可保持相同 task/step/job ID 与参数继续。旧作业仍可查询、读取和取消。
- **提交时**遇到 `helper_home_unavailable` 或 `helper_shell_required` 且 `business_input=not_sent`，先按授权选定已通过检查的绝对目录或修复 Shell 入口，再显式使用原 task/step/job ID 和相同参数继续。状态查询出现这两个错误时，请保留原作业状态并在连接恢复后继续观察。
- `helper_path_conflict`：正式脚本路径被目录或特殊文件占用。先核对返回的路径及内容归属，不自动删除冲突数据；按用户确认的目录调整配置后再安装。
- `helper_install_unverified`：安装后的正式路径未通过验证。先检查路径、登录账号与权限，再执行 `helper health` / `target inspect`；这不证明此前业务任务未执行，不因此重放已有任务。
- `job_id_conflict`：该 ID 已对应不同请求。不能把旧作业的结果当成本次成功，也不能接管或取消旧作业。先核对记录；确属新的工作时使用新的步骤与作业 ID，保留冲突记录。
- `unknown`、超时、断线或响应丢失：只能用原 ID 查询状态和日志，不能反复执行原 `job start` 或 `task invoke`。同一 step 的重复返回可能只是原来的未知记录，并不是新尝试。
- `job_not_found`：仅表示查询不到记录，不等于未执行；按上文检查目标与存储，不能套用 `helper_not_installed` 的重试规则。

查询后仍无法取得执行或未执行的证据时，报告任务暂时阻塞、已知 ID、最后确认状态及缺少的证据，停止重复提交。不要通过换 ID、改 step ID 或循环原命令来“恢复”结果未知的作业。

`job start --wait --wait-timeout SECONDS` 可有限等待，但 CLI 等待超时或 Ctrl-C 只停止本地等待。需要继续时查询已有作业，不重复提交。

## 取消与验收

取消本身属于远端操作，按用户当前任务意图执行：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job cancel TARGET JOB_ID
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job status TARGET JOB_ID
```

工具核对 boot ID、PID 启动时间、进程组与会话身份后发送 TERM；身份不明会拒绝。`cancel_requested` 不代表已终止，忽略或处理 TERM 的任务可能仍在运行；最终结果以之后的状态和退出记录为准。不要为取得“已取消”状态而对猜测的 PID 追加 kill 命令。

退出码 0 只表示受管 Shell 的结果，部署后还需核对实际程序版本、服务状态或测试输出。报告保留可查询的作业 ID，并说明未确认的步骤。

## 恢复范围

- 支持在远端主机与存储仍正常、服务器允许脱离登录会话的进程继续运行时，跨连接和本地管理进程重启查询。
- 不提供交互式 stdin 或 PTY；需要持续前台输入的程序使用 `session`。不把既有任意进程变成受管作业。
- 不管理脚本自行脱离进程组的后台程序，不自动重启远端重启后中断的任务，不承诺断电或存储故障时记录完整保留。
- 原始请求脚本、环境和日志保存在远端用户目录。新 helper 每作业 stdout/stderr 分别默认保留最近 16 MiB，目标 `helper_max_log_bytes` 可调整；启动前默认要求 8 MiB 可用空间，由 `helper_min_free_bytes` 配置。限额针对输出保留，不能保证业务数据或所有作业总量不填满磁盘。避免在请求中写入凭据。

## 存储与清理

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper health TARGET
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper cleanup TARGET JOB_ID
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper cleanup TARGET JOB_ID --apply --plan-id PLAN_ID
```

先读取 preview 中的 `jobs/eligible/plan_id`。只有用户授权清理这些日志时，才按同一范围与计划 apply；活动或未知作业不可清理，预览变化则重新核对。清理保留作业 ID、请求摘要、状态与退出证据，不能用同一 ID 重跑。删除不可恢复，但旧游标返回 `logs_deleted/gap`，不会把缺失日志伪装成完整输出。

## 直接脚本已退出，但输出仍被后台程序持有

`script_exit_code`、`script_finished_at` 是直接脚本已退出的独立证据。若同时返回 `state=running`、`logs_draining=true`、`phase=waiting_for_output_close`，表示后台子进程仍持有输出或采集尚未结束，不能推断直接脚本仍在执行。不要重新提交部署、不要换新 job ID 重跑、不要为了完成状态强杀后台程序或关闭管道；继续查询原 job ID，结合已有业务状态判断下一步。

未来明确要独立启动后台服务的脚本，应使用项目确认的服务管理器或显式重定向 stdin/stdout/stderr 到预定位置。只修改后续启动流程，不对已经执行的启动动作补发一次。整体退出记录仍需等输出采集完成；此期间日志清理必须拒绝。脚本退出码和最终作业退出码都不替代业务验收。
