# 控制台与 CLI 终端交接验收（2026-10-26）

本报告记录 U04 的一次实际网页与 CLI 交接，以及前置保护和未完成尝试。网页由主任务通过 CUA 操作，CLI 使用 Windows reviewed 制品。没有调用模型、连接 VPS 或执行操作系统命令，不代替真实 CTP、长期网络耐久或全部控制台验收。

## 环境与证据

- 程序：`dist/v091-reviewed-windows-20261026/onedir/rmg/rmg.exe`，版本 0.9.1。
- 显式 home：`.test-state/console-final-20261026/home`；复用端口 7145 的本轮管理器。
- 正式夹具：`u04-terminal`，仅 `127.0.0.1:10236`，假账户、内存临时密码、独立核对并固定的主机公钥；不提供 OS Shell，仅接受 `hello` / `exit`。
- SSH 主机指纹：`SHA256:2H/jmgFhfbB1DL/bxvyshTeNcz0kpkszWiqw3epQnQ8`。
- 正式会话：`348daa3a865145869520fd67c45052a5`。
- 私有原始证据：`.test-state/console-u04-handoff-20261026/round2/`；`03-open-private.json`、`12-claim-private.json` 含控制令牌，不公开。
- 脱敏摘要：同目录 `09-rejections-summary.json`、`18-return-summary.json`、`19-independent-events-summary.json`、`21-terminal-summary.json`。
- 夹具日志：`.test-state/u04-terminal-20261026/run-59cc35d345/events.jsonl`。独立校验只统计 `selftest_end` 之后的正式事件，不把夹具自测计入 UI/CLI 结果。

目标准备使用同一管理器的本地配置 API，经预览和带版本检查的应用保存目标及内存密码；不是网页添加设备的证据。会话建立、读写、控制权领取和释放均通过上述发行版 CLI。未改默认安装、默认配置或产品源码。

## 实际旅程与独立核对

| 阶段 | 实际结果 | 证据 |
| --- | --- | --- |
| CLI 建立普通 SSH 会话 | `open`，控制者 `agent`；尚未发送命令 | `03-open-private.json`、`04-open-state.json` |
| 网页选择会话并确认接管 | 主任务实际观察到 Agent 控制时输入禁用，接管后显示“由此页面控制”且输入启用；CLI 随后读到同 ID 的 `developer:<tab-id>` | 主任务 CUA 记录、`05-developer-before.json` |
| 旧 CLI 令牌尝试写 `hello` | `control_required`，exit 1 | `06-old-token-write.json` |
| CLI 普通 claim，不使用 force | `developer_control`，exit 1，明确要求开发者归还 | `07-ordinary-claim-private.json` |
| 拒绝是否产生远端输入 | 两次尝试前后 fixture events 文件 SHA 完全相同；输出 cursor 均为 49，会话持续 open、开发者控制不变 | `05/08-fixture-events-*.jsonl`、`09-rejections-summary.json` |
| 网页调整尺寸、中断、发送问候 | 主任务实际完成 90×28、确认 Ctrl+C、Control+Enter 发送一次 `hello`；夹具独立记录一次尺寸变化、一次 `break_received`、一次 `hello`，连接保持 | `11-fixture-before-agent.jsonl`、`19-independent-events-summary.json` |
| 网页归还 Agent | 主任务观察“仅观察”、输入禁用；CLI 读到同 ID、open、unclaimed | `11-returned-before.json` |
| CLI 恢复输入 | 09:56:13.412（UTC+8）普通 claim 成功，只发送一次 `hello`；从旧 cursor 127 观察到新增 `HELLO 中文 🧪`，新 cursor 193 | `12`–`15` 原始响应 |
| CLI 释放 | 09:56:14.851 释放成功，同 ID 持续 open、unclaimed；正式 fixture 事件仅新增一次 CLI `hello` | `16`–`19` 原始响应及摘要 |
| 网页关闭连接 | 主任务实际关闭并观察控件禁用；CLI 只读核实 `closed` / `unavailable` / controller null，服务端仅有一次正式连接和一次正常断开 | `20-after-ui-close.json`、`20-fixture-after-ui-close.jsonl`、`21-terminal-summary.json` |

`19-independent-events-summary.json` 的 10 项交接检查均通过，关闭后的终态和正常断开另有直接证据。CLI 没有强行抢回网页控制权，也没有为恢复输入新建第二个 SSH 会话。

中断的准确传输观察是 SSH 服务端 `break_received`，不是 `signal_received(INT)`；本报告只证明该夹具收到中断事件并继续接受输入，不推断任意远端程序都已被终止。CLI 原始输出保留 ANSI 颜色和 OSC 标题序列；主任务在实际网页确认 `HELLO 中文 🧪` 正常显示且没有可见控制序列乱码，不能用 CLI 文本替代这个视觉观察。

## 保留的保护结果与失败尝试

1. 首次对受管测试目标 `sim-telnet` 请求普通 session open，产品返回 `test_managed_target`。没有建会话、增加同端点别名或解除绑定绕过保护。记录在上一层 `01-open-private.json`，这是保护生效，不是普通 Telnet 会话成功。
2. 旧 `password-lab` 会话 `b4b19ed097b74985949a686906f3719c` 在网页调整尺寸后断开。旧夹具日志明确记录 `TerminalSizeChanged`；旧处理循环没有捕获 PTY 尺寸事件。09:46:36.616–09:46:37.820 的旧令牌 write 和普通 claim 均返回 `session_disconnected`，不能计为控制权拒绝成功。上一层 `05`–`10` 原始证据及 `09-rejections-summary.json` 保留。
3. 上述旧阶段最初尝试读取错误的 fixture 日志路径，缺日志不能证明“零输入”。摘要中的相等断言已纠正为 null；之后取得实际日志副本用于断开原因核对，没有重写旧阶段为通过。
4. 正式轮次的 harness 初始只读前置条件把控制者误期待为字面 `developer`，实际为 `developer:<tab-id>`。在任何 write/claim 之前停止，按接口定义修正这个本地检查后，两个拒绝操作各执行一次。产品、护栏、夹具均未因该检查调整。

修正 PTY 事件处理的新夹具由独立验收任务准备，原夹具失败记录保留。正式结果不掩盖这两次前置尝试，也不扩展为所有 SSH/Telnet 设备的兼容结论。

## 收尾与范围

正式会话已经网页关闭，CLI 已在关闭前释放令牌，未遗留本次交互连接。夹具暂按主任务授权保持运行，供随后 T03 的网页/CLI 常用操作复用验收；其最终停止由主任务与夹具负责人统一执行。配置和私有证据保留在本轮 owned 目录，不删除原始失败证据。

本轮还观察到待批量处理的 UI 文案问题：会话列表显示原始 `unclassified` / `unknown`，而详情已有中文环境描述。此问题与上述实际控制权及终态证据分开记录，当前报告没有修改源码或重打包。
