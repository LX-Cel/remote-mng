# 持续交互、输出观察与控制权

普通远程 Shell 命令使用 [共享 Shell](shell.md) 的 `run`。下面的流程用于应用前台、按提示输入和明确授权的人工接管。设备已配置受管 CTP/TI 测试时，先读 [交互测试任务](testing.md)，使用 `test` 目录与任务接口。不要用本页的原始输入绕过测试参数规则、资源占用或未知任务。

以下 `rmg` 表示 SKILL.md 指定的 CLI 入口。`TARGET`、路径和返回值占位符替换成实际值。有明确输出判据的操作优先使用 `session step`，把稳定请求 ID、输入和等待交给工具记录；示例见 [个人任务](tasks.md)。Agent 使用非交互命令 `observe/step/write/wait`，开发者可在真实终端用 `session attach`。

## 打开会话与交互配置

打开前通过 `target environment TARGET --json` 核对设备，保存返回的 `target_generation` 和 `target_config_fingerprint`。下面命令中的 GENERATION、FINGERPRINT 使用这次核对的原值。为每次新连接单独生成 OPEN_REQUEST_ID 并在发送前记下；首个响应丢失时用 `operation request-get OPEN_REQUEST_ID --json` 查询。设备已更换时请重新核对地址。

工具可使用宿主提供的对话编号。自选来源时，为当前对话生成一个唯一的 `CLIENT_ID`，通过 `RMG_CLIENT_ID` 或每次调用的 `--client-id` 沿用到打开、输入、接管和查询。可用 `--client-name` 说明当前工作，控制台会显示创建者和当前控制者。多个 Agent 使用各自的 ID。打开回执丢失且请求编号未记下时，先用 `operation requests --client-id CLIENT_ID --target TARGET --kind session` 查询，再用原请求编号读取回执。

```sh
rmg --json session open TARGET --client-id CLIENT_ID --client-name "编译验证" --expected-generation GENERATION --expected-fingerprint FINGERPRINT --request-id OPEN_REQUEST_ID
```

这会建立持续的 SSH/Telnet 终端。保存返回的 `id`、`control_token`、输出游标。每次 CLI 退出不关闭该终端，只要本地管理进程和远端连接仍存活即可继续操作。

已有程序入口可使用 `--command "REMOTE_PROGRAM"`；需要自动进入、等待提示符与退出时，准备本地 `interactive-profile.json`，把以下值改成实际应用约定：

```json
{
  "name": "interactive-console",
  "enter": "REMOTE_APPLICATION_COMMAND",
  "prompt": "ACTUAL_APPLICATION_PROMPT_REGEX",
  "exit": "ACTUAL_EXIT_COMMAND",
  "exit_prompt": "ACTUAL_OUTER_PROMPT_REGEX",
  "timeout": 15
}
```

```sh
rmg --json session open TARGET --profile-file ./interactive-profile.json --client-id CLIENT_ID --client-name "编译验证" --expected-generation GENERATION --expected-fingerprint FINGERPRINT --request-id OPEN_REQUEST_ID
```

这些模式是正则表达式，只说明观察到对应文本；工具不理解应用自己的业务成功条件。配置必须来自实际程序，不假定所有会话都是 Shell，也不内置特定测试命令或端口。没有配置退出命令时，不使用 `session leave`；按应用约定通过 `write` 发送明确的退出输入。

开发者也可在本地控制台的“终端 → 专用前台模板”保存配置。先用 `profile list --json` 或 `profile get PROFILE --json` 读取，再使用 `session open TARGET --profile PROFILE --json`。命名模板和网页使用同一份配置，不重新猜测进入、退出命令。

## 跟踪网页或 Agent 已开的终端

使用与网页相同的管理器和状态目录。没有会话 ID 时用 `session page --query TARGET`，在 `active` 中按设备、创建者和会话编号选定已有终端。发现多个可能匹配的会话时先核对，不为观察而新建连接。

```sh
rmg --json session page --query TARGET
rmg --json session observe SESSION_ID --offset 0 --after-event 0 --limit 65536
rmg --json session observe SESSION_ID --offset NEXT_OFFSET --after-event NEXT_EVENT --wait 15
```

观察返回 `session`、`output` 和 `events`，可以在他人输入时继续使用。用 `output.next_offset` 和 `next_event` 分别推进字节与事件位置。断线或回执丢失时从最后已读位置继续。输入和控制权事件可帮助核对操作者和交接动作。直接键入的原始键序列不进入事件正文，设备回显从终端输出读取。已发送输入、匹配提示符和业务结果各自需要证据。

网页逐键输入的送达回执用 `session input-get SESSION_ID REQUEST_ID` 核对。该回执不含原始按键。完整命令和带请求编号的 Agent 输入用 `session step-get` 核对。

## 写入后只观察本次的新输出

有明确条件时优先一次提交，工具在写入前保存请求和输出起点。

```sh
rmg --json session step SESSION_ID "INPUT_TEXT" --expect "EXPECTED_TEXT" --request-id REQUEST_ID --token CONTROL_TOKEN
```

完整 MCP 用 `session_step`，丢失回执后用 `session_step_get` 和 `session_step_observe`。按原请求找回，不换 ID 重发。匹配结果需结合当前任务的完成判据核实。

下面的 `INPUT_TEXT` 和 `EXPECTED_TEXT` 来自当前任务；`SESSION_ID`、`CONTROL_TOKEN`、`WRITE_CURSOR` 都是实际返回值。

```sh
rmg --json session write SESSION_ID "INPUT_TEXT" --newline --request-id REQUEST_ID --token CONTROL_TOKEN
rmg --json session wait SESSION_ID "EXPECTED_TEXT" --offset WRITE_CURSOR --timeout 15
```

只有输入、没有预设等待条件时，带请求编号的 `write` 也能用 `step-get` 找回。`written=true` 表示输入已写入，`state=unknown` 表示后续效果仍待确认。使用**这次回执中的 `cursor`** 作为 `WRITE_CURSOR`，用 `next_offset` 可能漏掉快速输出。结合 `matched` 和返回的 `data` 判断实际效果。

`wait` 默认按文本匹配；需要正则时加 `--regex`。如输出含颜色、回车覆盖等控制字符，可给 `wait` 或 `step` 加 `--normalize`，按可见终端文本匹配。原始输出与字节游标仍可读取。单次 `wait` 范围为 0–60 秒，更长观察分次进行。若模式可能跨分片，下一次观察保留必要的重叠上下文，最早边界是本次 write 的游标。

文本匹配区分大小写，不能直接套用 profile 中的正则转义。例如观察字面 shell 提示符可用 `session wait SESSION_ID 'LAB$ ' --offset WRITE_CURSOR --timeout 10`，不要在默认文本模式中写成 `LAB\$`。未匹配时先读返回的 `data` 或增量输出，再修正观察条件；不要因此重发刚才的输入。

```sh
rmg --json session read SESSION_ID --offset NEXT_OFFSET --limit 65536
rmg --json session get SESSION_ID
```

普通增量读取使用上一页的 `next_offset`。输出按字节寻址，不能用显示字符数自行计算游标。日志截断时，指出证据缺口。`input_sent` 不代表命令完成；命中提示符、静默或 `matched: false` 不等于业务通过或远端失败。

已提交 `step` 后遇到超时、回执丢失或人工接管，先查询原请求。`step-observe` 使用原请求保存的匹配条件，并从原输入的游标观察新增证据，需要的只有原会话 ID 和请求 ID。如果返回 `subsequent_input`，终端已经收到后续输入，不能把匹配归给旧步骤。旧版或敏感回执没有可用匹配条件时，仍可按原游标只读核对输出。

应用前台的完整输入优先用 `session step`。控制台的共享终端会按顺序显示完整命令和真实输出，即使远端不回显也会显示提交的命令。敏感命令应显式使用 `--sensitive`，观察事件只带隐藏标记。网页标记「已发送」后仍需核对远端结果。

```sh
rmg --json session step-get SESSION_ID REQUEST_ID
rmg --json session step-observe SESSION_ID REQUEST_ID --timeout 10
```

## 输入文件、秘密与控制键

```sh
rmg --json session write SESSION_ID --data-file ./console-input.txt --newline --request-id REQUEST_ID --token CONTROL_TOKEN
rmg --json session write SESSION_ID --key ctrl-c --request-id KEY_REQUEST_ID --token CONTROL_TOKEN
```

文本、`--data-file`、`--key` 三者选一。支持的键包括 `ctrl-c`、`ctrl-d`、`escape`、`enter`、`tab`。发送 Ctrl-C 只是输入，之后仍须观察程序状态。

明确获准中断挂起的 Shell 命令时用 `session interrupt SESSION_ID --request-id STOP_ID --token CONTROL_TOKEN`。回执不明只查 `session interrupt-get SESSION_ID STOP_ID`。即使显示 `interrupt_sent`，远端进程仍可能存活。

敏感输入可从已授权的受保护来源传到 `--data-file - --sensitive`，必须提供 EOF；不要把秘密值写在命令参数或用户总结里。`--sensitive` 注册已知输入以便输出脱敏，不是任意秘密的自动识别器。控制令牌也可通过 `RMG_CONTROL_TOKEN` 提供；该变量在每次客户端调用中生效，不要把它与管理进程启动时读取的远端密码变量混淆。

## 接管、交还和结束

同一会话只有一个写入者。`open` 直接返回控制令牌；已释放的会话可重新领取：

```sh
rmg --json session claim SESSION_ID --client-id CLIENT_ID --client-name "编译验证"
rmg --json session release SESSION_ID --token CONTROL_TOKEN
```

控制权已被持有时，先检查是否发生人工接管。只有任务已经明确要求接管时才使用 `claim --force` 撤销旧令牌，不自动夺回他人的会话。取得新令牌后先读状态与输出，再决定是否继续先前步骤。

本地网页接管时，`session get` 返回 `controller=developer:...`。遇到 `developer_control`、`control_expired` 或 `control_state=developer_hold`，用 `session observe` 查看该会话的状态、接管期间的输入与输出，等待开发者在页面明确“归还控制权”。`claim --force` 不能绕过人工保留；不能换会话重放刚才的测试命令。页面关闭、锁定或租约过期均不代表用户同意续跑。归还后 claim 同一会话，读取新增证据并核对当前 Shell/应用状态，再决定下一步。

开发者可在 Windows Terminal、PowerShell 控制台或 Linux/WSL 的交互终端运行 `rmg session attach SESSION_ID`。网页仍持有或保留控制时，先在网页明确归还。用户明确要求接管其他 CLI/Agent 的控制权时可用 `--force`。需要先在本机编辑整行再发送时加 `--line-mode`。按 `Ctrl+]` 脱离界面并释放写入权，原会话继续保留。管道与 Agent 使用 `session observe` 查询。

```sh
rmg --json session leave SESSION_ID --token CONTROL_TOKEN
rmg --json session close SESSION_ID --token CONTROL_TOKEN
```

`leave` 按配置退出应用，`release` 仅交还写入权，`close` 关闭终端连接。根据用户任务选择需要的动作，不关闭他人会话；前台退出是否影响后台由实际应用决定，关闭终端不证明后台进程已停止。

有退出 profile 时优先调用一次 `leave`，它会发送配置中的退出命令。若已经通过 `write` 退出且看到外层提示符，直接 `close` 或 `release`，**不要再调用 `leave`**；否则同一退出命令会落到外层 shell。退出输入已发出但观察超时时，先读会话当前输出，不能用再次 `leave` 作为检查状态的方法。

本地管理进程重启或连接断开后，历史日志仍可用于分析，但旧终端不可恢复。不要把重新打开的终端当原会话，也不要重放最后一次结果未知的输入。
