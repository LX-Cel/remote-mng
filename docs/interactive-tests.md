# 受管交互测试

remote-mng 的交互测试模块负责进入已有应用前台、排队发送经过配置的测试、持续采集日志，并依据确定性规则生成结果。CTP/TI 是适用场景之一；核心不硬编码 CTP 地址、端口、busybox 路径或 TI 名称。

Agent 默认通过 CLI 和随包提供的 Skill 使用这套能力。MCP 工具和开发者控制台调用同一个 daemon，看到同一份设备、资源占用和测试记录。目标侧不安装 helper；非交互式 helper 作业仍保留原有用途。

## 一次测试的流程

1. 开发者配置目标连接、交互 profile、测试设备和测试定义。
2. Agent 读取测试目录和参数规则，执行本地预检。只有一个可用组合时，网页、VS Code 和 Agent 都可直接预览。
3. 提交后立即保存并返回运行 ID，由 daemon 负责连接、排队、发送、采集和判定。
4. Agent 或开发者根据运行 ID 查询状态、增量日志和结果证据。
5. 设备结果明确时释放冲突资源；结果未知时阻塞后续冲突测试并等待核实。

CLI 调用结束不会停止测试。设备连接或 daemon 结束则无法保证继续采集，详见后面的恢复范围。

设备的 `has_runnable_tests` 表示有适用的交互测试。目录中 `allowed_targets` 是配置允许的范围，`runnable_targets` 进一步排除了停用设备、无终端权限、缺少就绪提示、未核验或高风险的定义，以及仅适用于本机回环的规则与外部连接的组合。两者都不代表实时在线状态。

`test preflight` 可以省略唯一可推断的设备或测试。需要指定时会返回 `test_selection_required` 和可用选项。运行时仍须按预检回执提交明确的设备标识、测试名称、配置修订和稳定请求编号。

## 配置与验证状态

测试配置由 `devices`、`definitions`、`settings` 三部分组成。连接凭据仍使用原有目标配置；测试配置不存储密码。

| 配置 | 含义 |
| --- | --- |
| `devices.<target>.profile` | 已存在的交互 profile，定义进入前台、就绪及退出判据 |
| `devices.<target>.resources` | 共享板卡、端口等资源标识，冲突测试串行执行 |
| `devices.<target>.enabled` | 是否启用该目标的受管测试 |
| `definitions.<name>.allowed_targets` | 明确允许执行该测试的目标列表 |
| `parameters` | integer/number/string/boolean 类型、范围、枚举、默认值或完整匹配模式 |
| `command` | 经审核的单行应用命令模板，参数按应用语法生成 |
| `mode` | `sync` 或 `async`，分别描述同步测试和设备后台测试 |
| `start_pattern` | 本次测试开始的明确证据 |
| `success_pattern` / `failure_pattern` | 本次最终结果证据，不应只是宽泛的 PASS/FAIL 子串 |
| `timeout_seconds` | 超时后进入未知并保留资源占用，不自动取消或重发 |
| `query_command` | 可选的受控状态查询，用于核实已有测试 |
| `poll_interval_seconds` | 异步测试收到开始证据后，按此间隔发送已配置的状态查询；默认 5 秒 |
| `cancel_command` / `cancel_pattern` | 可选取消协议；必须有设备确认才能认定取消 |
| `metrics` | 带命名 `value` 捕获的指标规则和数据类型 |
| `parser_version` | 解析规则版本，关联证据和可比较的历史口径 |
| `validation` | `unverified`、`simulator` 或 `device` |
| `risk` / `enabled` | 风险等级及是否启用，不能由模型为绕过限制擅自调低 |

字符串参数必须显式配置枚举或完整匹配模式，不允许无限制插入任意字符串。模板支持命名参数及稳定的 `{run_id}`；异步协议也可在开始表达式中捕获 `remote_id`，并在后续结果/查询规则使用 `{remote_id}`。这不改变 CTP：实际设备不支持这些标识时，必须依据其真实协议设计关联规则，不能假设设备会接受新增参数。

`simulator` 定义只用于允许的本机回环目标。真实设备规则在脱敏转录和现场验证后才能标为 `device`；该字段是开发者记录的验证声明，工具不能替开发者证明现场已经验证。

通过 CLI 修改测试配置：

```text
rmg --json test config get
rmg --json test config put --file ./testing-config.json --revision REVISION
rmg --json test config put --file ./testing-config.json --revision REVISION --apply
```

`REVISION` 是读取时的真实配置版本。默认只预览，应用前核对差异；配置发生变化要重新读取。已有运行保存其定义快照，不能通过修改规则悄悄更改历史结论。

## Agent CLI

以下 `TARGET`、`TEST`、`REQUEST_ID` 和 `RUN_ID` 均为占位符，应替换成配置或实际返回值。普通开发者可以直接让 Claude Code 操作，无需记住这些命令。

```text
rmg --json test catalog --target TARGET
rmg --json test preflight TEST --target TARGET --params-file ./parameters.json
rmg --json test run TEST --target TARGET --params-file ./parameters.json --request-id REQUEST_ID --expected-revision PREFLIGHT_REVISION
rmg --json test status RUN_ID
rmg --json test logs RUN_ID --offset 0 --limit 65536
rmg --json test report RUN_ID
```

`--params` 可直接传 JSON 对象，与 `--params-file` 二选一。参数是业务输入，不是原始终端命令。`--expected-revision` 使用预检返回的 `revision`，新提交遇到配置变化即拒绝，避免执行未预览的规则。提交前固定逻辑请求 ID；同一设备重复提交同 ID、同执行意图只返回已有运行，不产生第二次 TI。相同 ID 改参数会冲突。响应丢失后通过原 ID 找回记录，不为“重试”创建新 ID。

测试有独立运行档案，不套用通用 `--task/--step-id/--label`。普通部署任务的步骤完成与 TI 的测试结论分别判断。如果提交后没有收到运行 ID，可以用 `rmg --json test request-get --target TARGET --request-id REQUEST_ID` 查询原目标的本地回执。MCP 提供只读工具 `test_request_get`，网页提供“查询本次提交”。查不到回执时保留结果未知，等待后再查询。

状态等待只读同一运行：

```text
rmg --json test status RUN_ID --wait --wait-timeout 30
```

| CLI 退出码 | 含义 |
| --- | --- |
| 0 | 调用成功；若仍 queued/running，不能当作测试通过 |
| 1 | 测试 fail、取消、拒绝，或者调用错误；用 JSON 区分 |
| 2 | 结果 unknown、needs_attention，或参数错误 |
| 124 | 本地等待期限到达，测试没有因此取消 |
| 130 | 本地观察被中断，远端结束状态没有因此确定 |

`test list --target TARGET` 支持全历史筛选。加 `--query` 按编号、请求编号、设备、测试名或本地日期搜索，加 `--state attention` 筛出待处理记录。返回 `next_cursor` 时，用相同筛选和 `--cursor N` 继续；`test get` 是 `test status` 的同义入口。`test logs --stream events` 查询事件流。每条日志流独立保存 `next_offset`，不要用字符数计算字节游标。

## 结果、控制权和故障恢复

执行阶段 `state` 与业务结论 `verdict` 分开：`not_evaluated` 表示未形成结论，`pass/fail` 需要本次完成证据，`unknown` 表示尝试执行后无法核实。提示符、静默、断线或输入已发送均不证明 TI 通过或失败。

资源占用覆盖同一管理器中的冲突测试。独立 Windows/WSL 管理器及外部 SSH 客户端不会自动共享锁；一台受管设备应由一个明确管理器调度。

开发者接管会暂停自动派发，页面关闭不会自动归还。归还后核实上下文再恢复队列。队列状态未知时不能通过另开会话、普通 exec/job 或设备别名绕过保护。

```text
rmg --json test reconcile RUN_ID
rmg --json test cancel RUN_ID --request-id CANCEL_REQUEST_ID
rmg --json test resolve RUN_ID --note "实际核实与处置说明" --confirm
rmg --json test pause TARGET
rmg --json test resume TARGET
```

这些命令含义不同：

- `reconcile` 使用配置中的状态查询核实，可能建立连接并发送查询，绝不重发原 TI。
- `cancel` 对未发送的队列项取消；运行中的测试只执行已有取消协议。取消请求与设备确认分别记录，不自动发任意 Ctrl+C。
- `resolve` 是明确的人工处置与资源释放，不制造 PASS；仅在确有处置授权和核实说明时使用。
- `pause` 暂停新派发，正在运行的 TI、采集和已授权的只读状态轮询继续。人工接管会停止该任务的自动查询并转为待核实。
- `resume` 恢复暂停队列，不能绕过尚未解决的资源占用。

Agent 退出且 daemon 与设备连接存活时继续采集；daemon 重启、电脑关机、WSL 停止或网络中断后，只保证已经保存的记录可查。若 CTP 没有自身任务 ID、状态接口或持久日志，就不能保证补回缺失结果。服务恢复不会自动重发结果不明的 TI。

## 日志、回放和报告

任务证据独立于终端滚动显示，按流分段归档。normalized 日志去掉终端控制序列并作已知秘密脱敏；结果事件关联证据范围。原始归档保留级别与完整性在任务中明确显示，不能因有 `raw` 文件就宣称网络字节无损或不存在敏感数据。

用 `rmg --json test export RUN_ID --output ./evidence.zip` 导出任务记录、报告、事件、normalized 日志和清单。只写入新文件，返回路径、字节数、SHA-256 和完整性标志。导出成功时，退出码仍反映测试结论。运行中的快照按当次报告的字节边界截取，仍可能有后续输出。

Agent 只能读取 normalized/events。开发者需要敏感原始归档时，可在控制台确认，或在本机交互终端执行 `rmg test export RUN_ID --output ./restricted.zip --include-raw`。确认目录权限后键入完整运行 ID。此选项拒绝 Agent 身份、管道和 JSON 调用，按本机原始分段校验报告里的 SHA-256，原始字节不返回模型。即使已作已知秘密脱敏，分享归档前也要检查设备私有信息。

取消、核查、人工处置和清理支持 `--expected-state`。完整 MCP 参数为 `expected_state`。使用刚确认的运行状态，收到 `test_state_changed` 后先核实新的状态再决定。

解析规则可以离线回放：

```text
rmg --json test replay TEST --file ./sanitized-transcript.txt --run-id RECORDED_RUN_ID
rmg --json test replay proposed --file ./sanitized-transcript.txt --definition-file ./proposed-definition.json --run-id RECORDED_RUN_ID
```

回放保留文件中的 CR、退格及 ANSI 字符，不连接设备、不保存配置，也不能替代真实现场验证。`--run-id` 填转录中的实际关联 ID，未提供时默认 `replay`。转录内容请先脱敏；CLI 回放保留输入字节的 UTF-8 文本解释，不自动尝试未知编码。

```text
rmg --json test report RUN_ID --format json --output ./new-report.json
rmg --json test report RUN_ID --format junit --output ./new-report.xml
```

导出只创建新文件，不覆盖已有报告。CI 应使用明确的等待窗口与最终 verdict；不能只检查提交命令的退出码。未知测试在 JUnit 中与测试断言失败区分，JSON 保留原状态、证据与日志完整性。历史比较只在兼容的测试定义和解析版本之间进行。

测试归档不会自动轮转丢弃旧证据。需要释放磁盘时，选择已经结束且不再占用资源的运行，先导出需要保留的内容，再预览和清理：

```text
rmg --json test cleanup RUN_ID
rmg --json test cleanup RUN_ID --apply --expected-plan PLAN
```

`PLAN` 是预览返回的真实计划值，不能自行编造。清理只删除选中运行的日志归档，保留历史结论、证据哈希与请求去重；之后读取日志会明确说明已清理，不会重新执行旧请求。活动或仍持有资源的未知任务不能清理。

## MCP 和离线交付

可选完整 MCP 工具包括 `test_catalog`、`test_preflight`、`test_run`、`test_request_get`、`test_get`、`test_list`、`test_logs`、`test_cancel`、`test_reconcile`、`test_resolve`、`test_pause/resume`、`test_replay`、`test_report`、`test_export`、`test_cleanup`、`test_config_get/put`。它们共用本机管理器。CLI 优先，不要求先安装或配置 MCP。

测试模块、Skill、控制台和本地模拟器随同一发行包交付，不额外下载执行组件。可运行 `rmg test simulator --directory NEW_DIRECTORY` 启动隔离的本机 SSH/Telnet 模拟环境；进程会输出专用 home 和端点，持续运行到 Ctrl+C。另一个终端使用输出的 home 调用 CLI，不改真实设备或默认状态目录。

模拟器用于验证功能与故障语义。真实 BMC/CTP 的进入命令、提示符、同步/异步行为、成功/失败样本及只读状态查询仍需后续补齐。
