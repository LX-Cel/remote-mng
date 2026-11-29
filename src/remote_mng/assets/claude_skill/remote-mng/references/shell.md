# 共享 Shell 与接管

普通远程 Shell 命令用 `session run TARGET`。会话会保留目录和环境，用户可在控制台首页「共享终端」看到命令和回显，随时中断并接管。CTP/TI 等应用前台继续用各自的 `test` 或 `session step`。

## 执行并核对结果

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session run TARGET 'cd /tmp' --request-id set-directory --handoff-wait 60
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session run TARGET 'pwd' --request-id show-directory --handoff-wait 60
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session run-get TARGET show-directory
```

首次使用会打开此设备的普通终端，看到 Shell 提示符后在同一条通道确认 POSIX 能力。以后按设备查找同一个当前连接。收到 `shared_session_ambiguous` 时，用原操作回执或让用户通过控制台选择，然后传 `--session SESSION_ID`。遇到 `shared_session_busy` 时，请用户回到原 Claude 对话继续，或在控制台结束旧连接后让新对话打开终端。命令通过 `run` 执行，无须复制控制令牌。只读查询使用 `run-get`、`session read` 或 `session observe`，无需任务参数和控制令牌。要把 `run` 关联到个人任务，可添加 `--task TASK_ID --step-id STEP_ID`，命令仍保留其自己的 `--request-id`。

每个逻辑命令使用独立请求编号。收到中断、超时或丢失响应时，先用同一对话来源、设备和编号调用 `run-get`。若仍在观察超时状态，用户已归还控制时可以用同一 `run` 命令与原请求编号继续观察。保留回执的 `session_id`、`exit_code`、`state` 及 `output_range` 与 `observation.next_offset`。输出区间可能包含后台程序内容，业务判据由项目规定。

每条命令最多 1024 UTF-8 字节。大型脚本上传后调用，长任务使用 job。`exit/exec/set -e`、终端设置变化、信号或断线可能导致完成标记无法取得，结果保持 unknown，Shell 需要重新确认；不能凭提示符猜退出码。

## 归还后继续

1. 开发者接管时暂停本次任务的下一步。在当前执行中调用 `session wait-return SESSION_ID --wait-timeout 60` 等待原连接，保留同一管理器、对话来源、会话 ID 和观察游标。超时仍返回 `state=waiting`（退出码 124）时继续等，直到工具报告 `ready`、用户取消或连接无法接续。关闭页面或租约到期仍处于人工保留状态。用户只需在网页归还控制权。
2. `session run --handoff-wait 60` 在命令被打断或调用遇到人工控制时，可随原回执返回 `handoff_wait`。命令回执在顶层返回该字段，派发前被拒绝时在 `error.details` 中返回。该等待只读，原命令的退出状态保持原样。若返回 `waiting`，继续调用 `session wait-return`。准备从原终端切换到本次任务的传输、独立命令或另一设备前，先用原会话调用一次 `session wait-return`，处理两个命令之间发生的接管。
3. 收到 `ready` 后先用 `session observe SESSION_ID` 读取归还期间的新增输出，按已保存游标继续。人工输入或前台变化可能使 Shell 失去确认。遇到 `shell_confirmation_required` 时，确认已回到 POSIX Shell，才对未发送的请求加 `--confirm-posix`。从实际记录确认本次任务的下一步，然后使用原会话继续。用 `session run-get` 核实已派发且结果未知的命令，保留原请求编号。中断信号本身不能证明远端进程已停止。

普通共享 Shell 执行结束后保留终端，以便用户查看回显与接管。用户要求关闭时再调用 `session close SESSION_ID --token TOKEN`。`session shared TARGET` 可以查找并领取允许接续的共享终端，供需要控制令牌的底层命令使用。令牌仅留在工具操作上下文。连接断开后，在原记录核实已派发命令，通过 `job` 处理接下来明确需要断线后继续跟踪的工作。

## Hi1712/openUBMC 的 mdbctl 与 ipmitool

先用上方包装脚本执行 `--json target environment TARGET` 读取本地的身份、入口、规则及来源。需要更新证据时执行 `target inspect TARGET`。已由用户明确指定为 Hi1712/openUBMC 的目标可用 `target environment-set TARGET --profile hi1712-openubmc --expected-generation GENERATION --expected-fingerprint FINGERPRINT`，两个绑定值来自同一目标的最新本地报告。设备名、提示符或单个工具名不足以指定产品。

用 `session shared TARGET` 取得当前共享会话 ID 和令牌。观察实际会话，确认当前处于 POSIX Shell 后启用 `session shell-enable SESSION_ID --confirm-posix --token TOKEN`。仅准备任务需要的工具。以下示例沿用当前控制令牌，准备与业务操作分别使用稳定 ID。

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session prepare SID --tools mdbctl,ipmitool --request-id prep-1 --token TOKEN
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session prepare-get SID prep-1
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session exec SID "mdbctl help" --prepared-request-id prep-1 --prepared-tool mdbctl --request-id check-1 --token TOKEN
```

读取 `current`、每个请求工具的 `startup` 和 `next_action`，只在同一 SID 继续已验证的工具。两个工具结果可以不同。Hi1712 规则会按需在原 Shell 加载 `/etc/profile`。普通 `exec`、新会话或 job 各有独立环境。帮助和版本只证明客户端可以启动。依赖 `mdbctl attach` 的工作需保持同一个 mdbctl 进程，并使用已验证的交互配置和 `session step`。

准备或业务输入结果未知时先查询原回执。准备回执为 `reason=observation_timeout` 且仍持有原会话控制权时，用相同 SID、原工具列表和原请求 ID 再次调用 `session prepare`，继续观察原步骤并完成余下检查。控制权、Shell 或绑定改变后重新核对上下文。准备请求使用自身的请求 ID，不加 `--task` 或 `--step-id`。
