# U06 测试控制与 U07 配置流转的独立审计（2026-10-26）

本记录只读检查本次控制台 home 中已保存的 JSON、配置备份、测试证据和 SQLite 快照，没有调用远程命令、发起新连接或停止 U04 夹具。实际浏览器点击及表单校验由主流程记录，本审计核对这些操作留下的持久证据。

## U07：原目标没有发生语义改变

初版 `.test-state/console-final-20261026/u07-audit.json` 使用 PowerShell JSON 文本比较，得到 `original_targets_preserved=false`。**该文件及其 false 结果原样保留，审计前后文件摘要未变。**

用 Python 按 JSON 结构逐项比较导出文件与当前配置，忽略对象字段排列，按数值比较整数/浮点数，同时不将布尔值混同数字。原三个目标 `sim-ssh`、`sim-telnet`、`password-lab` 的**语义差异路径为空**。仅有六处数字表示类型不同：

```text
targets.password-lab.connect_timeout
targets.password-lab.transfer_timeout
targets.sim-ssh.connect_timeout
targets.sim-ssh.transfer_timeout
targets.sim-telnet.connect_timeout
targets.sim-telnet.transfer_timeout
```

原配置中的数值在保存时经过模型规范化，整数与同值浮点数生成不同 JSON 文本；这不表示连接设置改变。后续其他授权旅程新增的 `u04-terminal` 和 `hello-demo` 不纳入原三个目标的相等比较，也没有被审计删除或回退。

配置流转证据如下：

- `reviewed-config-export.json` 原本没有显式 `settings` 对象；`reviewed-config-import.json` 的原始结构差异路径因此是 `settings`。
- 分别使用当前 `ConsoleSettings` 声明的默认值展开后，有效差异仅为 `settings.default_timeout`，导入值为 31；没有其他有效设置或原目标变化。
- 指定恢复源 `35e474076be74cec-28ce03ce.json` 的原目标与导出语义一致，缺省超时为 30；持久备份包含导入后的 31 状态，console audit 同时有 import、restore 的应用记录。
- 本次审计时当前超时为 32，与后续合法保存对应。非法 0 的原生表单阻止及页面提示依赖实际浏览器证据，不能仅从最终配置反推全部交互已经发生。

第一版独立语义审计 `u06-u07-semantic-audit.json` 中将原始差异直接与叶子路径比较，`import_only_changes_default_timeout=false`；该文件同样保留。后续报告明确区分“原始新增 settings 对象”和“按产品默认值展开后的有效差异”，没有悄悄覆盖原结果。

## U06：取消已得到设备确认，退出码 1 符合契约

任务 ID 为 `71b33d94fcaf4000b8e56ae62fd20c97`。已保存的 `u06-cancelled-status.json` 与只读 SQLite 中同一 run 均为：

| 字段或证据 | 核对结果 |
| --- | --- |
| state / verdict | `cancelled / not_evaluated`，不能称测试 PASS |
| 资源占用 | `resource_held=false`；`testing_claims` 没有该 run 的占用行 |
| 取消派发 | 恰好 1 个 `cancel_requested` 事件，稳定取消 request ID 保留 |
| 设备取消确认 | 恰好 1 个 `device_cancelled` 事件，在取消请求之后 |
| 终端实际证据 | 恰好 1 条关联本 run ID 的 `CANCELLED` 行，取消证据字节片段 SHA-256 与结果记录一致 |
| 最终状态 | 设备确认之后转为 cancelled，保持原 run ID |

`test status` 的 CLI 退出码 **1** 是既定业务状态约定：`cli.py` 的 `main` 先打印结构化结果，再对 cancelled/rejected 或 fail verdict 返回 1。`test_testing_interfaces.py::test_exit_codes_do_not_confuse_execution_with_verdict` 已有 `cancelled / not_evaluated → 1` 的参数化回归。本轮没有再次执行该测试或重发取消；代码与既有测试用于确认契约，持久数据用于证明本次实际状态。

因此，这次退出码 1 不表示状态查询失败，也不能解释为取消失败。单次派发和单次设备确认有后端证据；用户究竟点击了几次按钮仍需浏览器记录，不能只从去重后的事件数量推断点击次数。

## 证据与边界

最新精确审计为 `.test-state/console-final-20261026/u06-u07-semantic-audit-1792980392.json`，脚本为同目录 `audit_u06_u07.py`。原 PowerShell 结果、第一版语义报告、原始取消状态和归档日志均保留。审计输出只包含布尔结果及差异路径，没有输出配置值中的凭据或密码。

本记录不补造未观察到的 UI 行为，不扩大成全部控制台验收通过，也不影响仍在运行的独立 U04 终端夹具。

## 最终包补验：unknown 后核实原任务与实际下载（2026-10-27 审计）

主任务在最终包页面中实际运行一次 `sim-ssh / sim-prbs`，参数为 `duration=1, mode=async, outcome=drop`。运行 ID 为 `1358efffcc3a4af5af637d748701efdf`，请求 ID 为 `ui-test-f42c1444-8c8e-47b4-b900-e9656dd823c6`。页面在断连后显示未知及资源占用，点击“核实结果”后同一运行记录变为 PASS；随后实际下载 JSON、JUnit XML 和证据 ZIP。

独立审计只读当前 home 的 SQLite 一致性事务、运行证据文件、先前快照和实际下载文件，并把相关证据复制到新的 `.test-state/u06-final-audit-20261027/`。没有调用测试、核实、回放、清理、连接或模型接口，也没有改源码或停止夹具。脚本是该目录的 `audit.py`，结果为 `audit-summary.json`。

**25 项恢复/报告/归档检查通过，另有 3 项配置证据检查通过。** 此数字是下述证据的一致性检查数量，不是 28 次独立设备测试或全部 UI 旅程。

| 核对项目 | 实际证据 |
| --- | --- |
| 断连时状态 | 原始 `u06-final-drop-before.json` 为 `needs_attention / unknown`、`resource_held=true`、连接断开，原快照未修改。 |
| 沿用原任务 | before、下载报告和数据库的 run ID、request ID、command、parameters、sent_at、started_at 一致；数据库中原 target/request 只关联这个运行记录。 |
| 派发与恢复次序 | 恰好一次 `send_intent`、一次 `device_started`；unknown 后恰好一次 `read_only_reconcile`，随后 `device_pass`、`completed/pass`。 |
| 资源释放 | 下载报告和数据库均为 `resource_held=false`，该 run 没有残留资源占用行。 |
| 结果证据 | started/pass 两个规范化字节区间的 SHA-256 与报告一致；原始孤立 `PASS` 和 `old-run` 结果没有提前把断连状态判成通过。 |
| JSON 与 JUnit | JSON 与数据库事件完全一致；JUnit 同 ID、同证据，1 个 testcase、0 failures、0 errors。 |
| ZIP | CRC 正常；包含 result、task、events、normalized、manifest 五个成员。ZIP 中 result 与实际 JSON 下载逐字节相同，事件与数据库一致，规范化流与原文件一致。默认导出不含 raw。 |
| 清理预览与保留 | console audit 只有 `test.cleanup dry_run=true`，没有 apply；本 run 的 events 1362 B、raw 238 B、normalized 198 B 共 3 文件、1798 B 均仍存在。主任务实际点“保留”，没有删除验收证据。 |

上述“单次”指持久派发意图及设备启动事件各一次。审计没有访问模拟器进程的内存 `starts` 计数，不把它表述为额外的服务端计数证明。规范化输出有两个同 ID 的 `BEGIN`：后一个来自核实查询返回，不能直接把 `BEGIN` 行数当作启动次数。网页究竟点击几次按钮也不能仅靠去重后的事件数量推断。

实际下载文件位于用户 Downloads，以下为已核对的隔离副本摘要；原下载文件未改动：

| 文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `1358efffcc3a4af5af637d748701efdf.json` | 7289 | `67270ca8c49e4ba2131412e9532b1c3fcea74617b955176b9e901ed7a49c3342` |
| `1358efffcc3a4af5af637d748701efdf.xml` | 604 | `0b72332afbb3e2f7322ec977bd9e827687d013b7cea008a47851c98ac3217d91` |
| `1358efffcc3a4af5af637d748701efdf-evidence.zip` | 3990 | `2c73575e08eb6b4641cabc0efac0652b711f3b9600de9aea869e45b3fdcaf080` |

## 最终页面的设备配置、描述与回放证据

主任务实际在网页停用再启用 `sim-ssh`，并把 `sim-prbs` 的描述保存为“模拟 CTP：验证排队、结果与恢复；仅限本机模拟器。”。独立读取配置备份，确认曾保存 `enabled=false`，其后备份及当前配置恢复为 true；当前描述与上述文本逐字一致。相关 `test.config.put` 的预览和应用记录均保留，审计没有再改这些值。

主任务还在页面进行本机规则回放，输入 `BEGIN replay` 及 `RESULT replay PASS errors=0 macro=2 lane=3`，实际显示通过。这项交互观察来自主任务的浏览器记录；本次只读审计没有重新回放或用当前配置反推当时的页面输出。它只说明模拟器规则样本匹配，不证明真实 CTP 兼容。

先前 U07 文本比较 false、第一次语义审计 false、取消状态和旧记录均继续保留。新增恢复证据没有覆盖历史限制，也不扩大成真实设备或所有 UI 行为已通过。
