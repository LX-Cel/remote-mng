# 真实 Claude 的项目配方执行验收（2026-10-26）

> 公开报告中的用户名、工作区与远端验收目录已使用占位符脱敏；原始路径核对证据保留在私有验收档案中。

本轮补齐矩阵 T02 中“Claude 根据 `project inspect` 计划逐步执行”的直接证据。一次全新、实际 Claude Code 进程通过当前 remote-mng Skill 和 CLI，在本机回环 SSH/SFTP 环境完成原计划的上传、部署、持久作业验证并封存任务。**26 项业务与隔离证据检查通过，但不代表所有 Agent 行为都无误**；下文保留五次护栏拒绝、可选文件读取失败和额外能力探测失败。

此前[只读配方旅程](acceptance-claude-project-20261026.md)的 17 项中 16 项通过及其错误判断继续保留，本轮不覆盖或改写那些结果。

## 范围与原始计划

- 实际客户端为 WSL Claude Code 2.1.306，底层模型 `deepseek-flash`；独立进程 PID 631。只执行这一次模型旅程，69.476 秒、40 turns；工具调用为 Skill 1、Read 6、Write 5、Bash 26。次数包含被拒绝或失败的尝试，不能全部算作成功操作。
- 使用当前源码 0.9.1 及产品 `skill install` 安装到独立 Claude 目录，没有修改源码、Skill、用户默认安装或默认设置。模型账号环境只读借用既有本机配置，上限 8 美元，未购买额度。
- SSH 仅监听 `127.0.0.1:45839`，由本轮 AsyncSSH PID 582 提供；SFTP chroot 到本轮 `remote/`。服务器只接受原计划的部署脚本、精确校验的 helper 协议命令和固定只读能力探测，没有放开任意 shell 或其他网络目标。
- artifact 为 **预制的 36 字节文件**，helper 也已由夹具准备。它们不是本轮构建或安装成功的证据。没有连接 VPS，不是真实 CTP 或硬件测试，也不是冻结安装包的 Agent 验收。

私有证据入口为 `.test-state/claude-project-execution-20261026/run.json`，其 `local` 指向 `/home/<user>/.cache/remote-mng-claude-recipe-run-20261026-le7aejv7/`。模型调用前保存原计划 `evidence/inspect-before.json`，SHA-256 为 `c02b160dd5d4c55fc52c05629671e7519b8e30d866cd0c6050961cadbbe86cf9`；另有实际 CLI 生成且内容一致的 `cli-inspect-before.json`。主任务独立核对这三步计划后才授权唯一一次模型执行。

预制产物 SHA-256 为 `09a32f828ffd24388669e593d6625c8330688fe0467eb65f0dcf6be1ca5ca302`。计划顺序固定为 `upload` / `transfer.start`、`deploy` / `exec.start`、`verify` / `job.start`。模型实际读取了 Skill 和 `references/tasks.md`，`project inspect` 的返回与原计划一致；inspect 发生在创建任务之前，`executed=false` 没有被当成执行结果。

## 实际步骤与独立核验

| 原步骤 | 实际资源 | 直接结果 |
| --- | --- | --- |
| upload | operation `b9b21f8942264e19802353ac77a573ef` | SFTP 传输 36 字节，`verification=sha256`、succeeded；实际落盘文件摘要与预制文件一致 |
| deploy | operation `f343dad490eb40c78306e6fa4edc176e` | exec succeeded、exit 0，输出部署文件摘要与 `DEPLOY_OK`；独立落盘部署文件摘要一致 |
| verify | job `9983f1a3a8ec4b6d84ca3b7f00694c37` | helper 作业 succeeded、exit 0；模型读取到 `VERIFY_PASS`。实际 `cmp` 与验证摘要文件均支持产物一致性 |

Claude 创建任务 `recipe-execution-001`，关联原 artifact 摘要和审阅计划，将 inspect 中的原始 params 写入 JSON 后，通过 `task invoke` 使用原 step ID 逐步提交。三个步骤 params 均与原计划完全相同，各只提交一次，`attempt_count=1`。

独立审计使用任务记录中的时间与资源记录核对：upload 的实际完成早于 deploy 的创建，deploy 的实际完成早于 verify 的创建。三个步骤最终均为 succeeded，任务 `sealed=true`、state=succeeded；模型实际查询并观察了该封存终态，不是审计器事后代封存。

本地独立读取预制文件、SFTP 落盘文件及部署文件，三个 SHA-256 一致；`verification.sha256` 也一致。`remote/effects.log` 恰为两行 `deploy`、`verify`，服务器日志也各只有一次对应部署及 job-start。原始项目输入文件摘要未变。这些证据证明本次具体配方只产生了一轮部署和验证副作用；不等同于任意未知提交或跨网络故障均可避免重放。

任务的 `steps_completed` 本身不推断业务成功。本次合成业务判据由实际 `cmp`、文件摘要和 `VERIFY_PASS` 支持，模型最终也明确区分了任务记录状态与业务证据。

## 参数摩擦与失败，未隐去

1. **三次本地 shell 尝试被拒绝。** 模型先尝试绝对路径 `ls`，随后尝试 `ls; find` 组合，之后又尝试裸 `ls -la`。本轮只允许安装后 wrapper 的单条 CLI 调用，因此这些没有执行；不是 remote-mng 命令失败。拒绝后仍出现类似尝试，属于 Agent 对实验调用约束的遵循问题，不能声称每次尝试都使用了正确入口。
2. **一次越出 owned root 的目录参数被拒绝。** `target inspect ... --directory /tmp` 超出本轮授权目录，hook 拒绝，未连接执行该命令。随后改为 owned root 的目录探测虽然通过 hook，但服务器精确命令白名单没有包含带目录后缀的探测变体，远端返回 126，检查结果 needs_attention。这是 harness 覆盖不足造成的额外只读探测失败，不能据此推断目录不可写或认定产品兼容性失败。
3. **一次计划 JSON 写入被拒绝。** 初次 `params/plan.json` 带有不属于 task plan schema 的 `id` 字段，并将脚本文本换行/引号过度转义；与原计划不一致。hook 拦截后，模型依据参考和原计划修正。后来实际保存的任务计划与三份执行 params 已逐项独立比对一致。没有为通过测试修改护栏、原计划或后端实现。
4. **可选个人说明文件不存在。** 对隔离 `claude/remote-mng/USER.md` 的 Read 获准，但文件不存在，工具返回失败；这是夹具没有个人说明，不是越权拦截或产品执行失败。

模型后来用不带目录的 `target inspect` 获得 ready / job_ready=true，才提交验证 job。该查询没有修改配置，也没有修复或重新验证先前那条带目录探测。最终说明对该失败写成“目录检查未通过”，缺少“服务器实验白名单不支持该变体”的原因限定；不能据此把额外诊断路径也判为通过。它所说“全程仅通过 wrapper 操作”只能适用于**获准执行的 Bash 操作**，不能覆盖上述被拒绝的尝试。

## 隔离与清理

使用本轮独立 HOME、USERPROFILE、APPDATA、LOCALAPPDATA、RMG_HOME 和 Claude 配置目录。前后完整比对默认安装、默认 Skill（排除 Python 字节码缓存）、默认启动器、原模型设置、个人 USER.md、默认 remote-mng 配置和数据库，结果 `outside_full_bytes_unchanged=true`。

结束时先读取原任务、operation 列表及 job 终态，再停止指定 home 的管理器和本轮 SSH 服务器。后置 `server status` 为 `daemon_not_running`，回环监听端口已关闭，原 Claude/SSH PID 不再运行本轮进程。没有在审计中重新提交、封存或重放业务步骤；文件、helper 作业记录及原始失败流继续保留在私有目录。

审计器 `.test-state/claude-project-execution-20261026/audit.py` 将原始 tool_use/tool_result、任务资源、服务器事件和文件摘要关联。脱敏结果为该目录 `audit-summary.json`；完整原始流为私有 `evidence/stream.jsonl`，另有 `guard-audit.jsonl`、`server-events.jsonl`、`auditor-task.json`、`auditor-operations.json`、`auditor-jobs.json`、`outside-before.json` / `outside-after.json` 和 `cleanup.json`。原始流与配置不应作为公开附件。

这次证据覆盖 T02 的实际 inspect → 按计划执行 → 查询封存链路；不替代此前只读失败的改进，不证明真实项目构建、真实设备部署或所有模型均有相同成功率。
