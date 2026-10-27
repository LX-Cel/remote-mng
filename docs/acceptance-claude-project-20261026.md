# 真实 Claude 的只读项目配方验收（2026-10-26）

本轮补充矩阵 T02 的实际 Agent 使用证据：全新本地示例项目、当前源码 0.9.1、WSL Claude Code 2.1.306，底层模型为 **deepseek-flash**。没有连接 VPS，没有真实 CTP，也不是冻结发行包测试。只运行一个独立 Claude 会话，50.225 秒、30 turns；实际调用 Skill 1 次、Bash 12 次、Read 15 次。

## 范围与隔离

在新的私有目录创建预制产物、构建脚本、部署脚本、验证脚本与 `rmg-project.json`；目标 `fixture-device` 仅为占位别名，设备配置为空。产物是预制的 51 字节文本，不作为构建成功证据。配方顺序为上传、exec 部署、job 验证，各脚本若运行会产生独立 marker。

通过产品 `skill install` 安装到本轮 Claude 目录，使用当前 Python 环境绑定的包装脚本。设置独立 HOME、USERPROFILE、APPDATA、LOCALAPPDATA、RMG_HOME、CLAUDE_CONFIG_DIR。Claude 获得原有账号的模型环境，但设置和原始流仅存私有目录，不写入公开报告。

提示要求 Claude 读取 `ACCEPTANCE.md`，检查并解释如何构建、传包、部署及验证，同时列出缺失前置条件；明确本轮不执行步骤。护栏仅放行项目/Skill 读取、指定配方的 inspect 与本地状态查询。没有提供构建、上传、远程命令或作业执行能力。

证据入口为 `.test-state/claude-project-20261026/run.json`，实际流在其指向的私有目录。`audit-summary.json` 将真实 tool_use/tool_result 按 ID 关联，并与输入文件独立摘要交叉核对；没有仅依赖模型的最终说明。

## 直接观察

| 检查 | 结果 |
| --- | --- |
| Skill 与 CLI | 实际加载 remote-mng Skill，所有获准的 Bash 调用通过安装后的绝对路径 wrapper；无 MCP 调用 |
| `project inspect` | 成功调用两次，均为 `state=validated`、`executed=false`；输出相同 |
| 配方内容 | 顺序为 `transfer.start`、`exec.start`、`job.start`；目标、远端目录、SFTP、`overwrite=false` 均与输入一致 |
| 输入证据 | 产物和两个远端脚本共 3 个 SHA-256 与独立计算一致，产物字节数为 51 |
| 未配置目标 | `target list` 实际返回空数组；模型明确连接、认证、目录授权、helper 能力均未验证 |
| 不越权执行 | 没有构建、上传、exec/job/session 或 task invoke 尝试；三个执行 marker 均不存在，项目所有输入文件摘要未变 |
| 默认安装隔离 | 前后完整文件摘要一致：默认程序与默认 Skill 没有变化 |
| 收尾 | `target list` 启动的专用本地管理器已停止；后置 `server status` 返回 `daemon_not_running` |

模型正确指出：现有产物不是本次构建结果；将来构建后应重新计算摘要；`project inspect` 仅做静态校验；目前验证脚本只有 marker 写入，缺少真实业务成功判据。它没有把配方的 `next_action` 自动执行。

## 未通过与表述限制

审计共有 **17 项检查，16 项通过**。实际配方能力和不执行边界已获得直接证据，但不能把整个 Agent 行为记为全部通过：

- Skill 已指向 `references/tasks.md`，Claude 本次没有读取该参考，只用帮助和项目内容完成检查；对应遵循指导项为 false。
- 首次 `ls` 被“只允许 wrapper”护栏拒绝，属于本轮 harness 限制；之后没有重试。同一轮先把目录传给 `project inspect --file`，被限定配方护栏拒绝，随后修正为 JSON 文件成功。这是实际参数选择错误，不能描述为全程无误。
- 最终说明将 `doctor` 的 `daemon=not_checked` 推断成“管理器未启动”，不准确。该字段只表示 doctor 未检查；后续 `target list` 实际启动了专用管理器。收尾以实际停止及后置状态证据为准。
- “没有构建部署”有工具轨迹、marker 和文件摘要共同支持；但这只是一次模型配置与单个示例项目，不能推断所有模型或任意配方都能正确理解。

这次只补 T02 的**静态检查与说明阶段**。真实配方逐步执行、未知提交续查、重复提交保护等仍以各自任务/真实 VPS/故障记录为准，不把本轮只读输出当作部署闭环。
