# 同一 POSIX Shell 内执行命令

仅在已确认到达 POSIX Shell、需要保留目录和环境时使用；CTP/TI 等应用前台继续用 session step，不发送 Shell 包装器。

下面命令中的入口、ID 和 TOKEN 均替换为真实值，每次通过完整 Skill 包装路径调用。

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session open TARGET
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session read SESSION_ID --offset 0
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session shell-enable SESSION_ID --confirm-posix --token TOKEN
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session exec SESSION_ID "cd /tmp && export TEST_MODE=trial" --request-id set-env --token TOKEN
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session exec SESSION_ID 'printf "%s\n" "$TEST_MODE"; pwd' --request-id read-env --token TOKEN
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session exec-get SESSION_ID read-env
```

`session read` 与 `session exec-get` 是只读查询，不加 `--token`、`--task` 或 `--step-id`；控制令牌用于实际写入、启用、中断和关闭操作。读取返回的 `next_offset` 用于下次增量读取。需要任务记录的执行动作才使用任务和步骤参数，不能把动作参数套在所有子命令上。

每个逻辑命令使用独立 request-id。相同 ID 与相同命令不会重发；不同命令报 request_conflict。观察超时可用同一 `session exec`、同一命令与 request-id 增加 timeout 继续等，也可用 exec-get 只读查询。返回 exit_code、state、output_range 和 next_offset；输出区间可能混有后台程序内容，退出码不能代替业务判据。

每条命令最多 1024 UTF-8 字节。大型脚本上传后调用，长任务使用 job。`exit/exec/set -e`、终端设置变化、信号或断线可能导致完成标记无法取得，结果保持 unknown，Shell 需要重新确认；不能凭提示符猜退出码。

普通 session write/step 会撤销 Shell 确认，进入应用后不能直接 session exec。配置了前台 profile 的会话，要先有外层退出提示符证据再确认。已有命令未结束时普通输入被拒绝；明确需要中断时使用 `session interrupt SESSION_ID --token TOKEN`，再观察，Ctrl-C 不证明进程已停止。

同一 Shell 和去重记录依赖本地 daemon 与原连接。断线后要查询的非交互工作必须用 helper job。

普通 Shell 收尾直接调用 `session close SESSION_ID --token TOKEN`，不要先发送 `exit` 再等待额外提示符。若已经收到 EOF，close 返回 `already_disconnected` 仅确认连接已关闭，不代表远端程序已停止；无需重开会话做收尾。应用前台才根据实际 profile 使用 leave，然后 close。

## Hi1712/openUBMC 的 mdbctl 与 ipmitool

先用上方包装脚本执行 `--json target environment TARGET` 读取本地的身份、入口、规则及来源。需要更新证据时执行 `target inspect TARGET`。已由用户明确指定为 Hi1712/openUBMC 的目标可用 `target environment-set TARGET --profile hi1712-openubmc --expected-generation GENERATION --expected-fingerprint FINGERPRINT`，两个绑定值来自同一目标的最新本地报告。设备名、提示符或单个工具名不足以指定产品。

打开并观察实际会话，确认当前处于 POSIX Shell 后启用 `session shell-enable`。仅准备任务需要的工具。以下示例沿用当前控制令牌，准备与业务操作分别使用稳定 ID。

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session prepare SID --tools mdbctl,ipmitool --request-id prep-1 --token TOKEN
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session prepare-get SID prep-1
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session exec SID "mdbctl help" --prepared-request-id prep-1 --prepared-tool mdbctl --request-id check-1 --token TOKEN
```

读取 `current`、每个请求工具的 `startup` 和 `next_action`，只在同一 SID 继续已验证的工具。两个工具结果可以不同。Hi1712 规则会按需在原 Shell 加载 `/etc/profile`。普通 `exec`、新会话或 job 各有独立环境。帮助和版本只证明客户端可以启动。依赖 `mdbctl attach` 的工作需保持同一个 mdbctl 进程，并使用已验证的交互配置和 `session step`。

准备或业务输入结果未知时先查询原回执。准备回执为 `reason=observation_timeout` 且仍持有原会话控制权时，用相同 SID、原工具列表和原请求 ID 再次调用 `session prepare`，继续观察原步骤并完成余下检查。控制权、Shell 或绑定改变后重新核对上下文。准备请求使用自身的请求 ID，不加 `--task` 或 `--step-id`。
