# 网页保存常用操作与 CLI 复用验收（2026-10-26）

本次 T03 直接验证：主任务通过实际网页保存并执行一次常用操作，随后 CLI 读取同一配置并在新任务中执行一次。使用本机受限 SSH 夹具，没有调用模型、访问 VPS 或运行 OS Shell，也没有重复网页任务。

## 环境与原始证据

- Windows 程序：`dist/v091-reviewed-windows-20261026/onedir/rmg/rmg.exe`（0.9.1）。
- 显式 home：`.test-state/console-final-20261026/home`；端口 7145 的本轮管理器。
- 普通设备 `u04-terminal`：`127.0.0.1:10236`，独立固定主机身份、内存假密码；夹具仅接受 `hello` / `exit`，不提供 OS Shell。
- 网页保存的模板 `hello-demo`：`kind=exec`、`command=hello`，说明“读取本机验收服务的固定问候，不修改设备”。
- 模板版本：`ac923b2a546078ca79c65d9855cae175d8f7143015ba6643ae5dad8afcbe4cde`。
- 原始结果与脱敏审计：`.test-state/console-t03-template-20261026/`；摘要为 `10-execution-summary.json`、`13-audit-summary.json`。

网页保存、预览、执行和结果展示由主任务 CUA 实际操作。此报告以 CLI 只读查询及服务端事件独立核对执行结果；API/CLI 查询不冒充网页操作证据。

## 实际结果

| 项目 | 网页执行 | CLI 复用 |
| --- | --- | --- |
| task ID | `console-fd18360d4a7fc844ef68b4821d8031994c58bed4` | `console-af77a3c308850e0b7e1daa97e019f5f19f92234f` |
| operation ID | `b369c497a2fa4caf851a660c23640ee3` | `8d1af34711d94856b67feb57bd4d488b` |
| 实际方法与参数 | `exec.start`，同目标、`hello`、timeout 32 | 相同 |
| 操作终态 | `succeeded`，exit 0 | `succeeded`，exit 0 |
| 任务步骤 | `execute`，attempt 1 | `execute`，attempt 1 |
| 服务端独立次数 | CLI 开始前已有一次 `command=hello` | 本次恰新增一次 `command=hello` |

CLI 先 `template get hello-demo`，再使用读到的版本和稳定请求 ID `t03-cli-hello-20261026-001` 执行 `template run` 预览；确认预览仍为授权的 loopback `hello` 后，只调用一次 `--apply`。模板接口自行生成新任务和稳定步骤 `execute`，没有另加不受支持的 `--task/--step-id` 参数。

提交后只查询返回的原 task/operation，并读取 stdout；CLI 任务最终 sealed、succeeded，operation exit 0，输出包含固定问候。没有把“提交成功”当作执行结束，也没有因等待结果再发命令。

`13-audit-summary.json` 的 11 项独立检查通过，包括：网页事先恰执行一次、CLI 新增恰执行一次、没有新增交互输入、CLI SSH 连接正常关闭、旧日志前缀不变、两个任务不同、步骤仅一次、实际 exit 0、任务终态，以及模板版本和整个配置文件 SHA 前后不变。夹具自测事件全部排除。

## 范围与收尾

两次固定命令都已结束，CLI 没有遗留交互会话；U04 会话已在此前由网页关闭，详见 [控制权交接验收](acceptance-console-handoff-20261026.md)。夹具保持运行等待主任务统一收尾，不由本次 CLI 自动停止共享验收夹具。

本次证明的是“网页保存的命名操作可由发行版 CLI 读取并执行”的单样本完整路径。它没有覆盖任意脚本、真实设备、跨网络异常或真实 Claude 选择模板的行为。没有修改模板、产品源码或默认安装。
