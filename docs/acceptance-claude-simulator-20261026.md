# WSL Claude Code 与回环模拟器受管测试验收

日期：2026-10-26（Asia/Shanghai）。本次真实启动 Claude Code，由它通过已安装 Skill 调用 remote-mng CLI；目标是随项目提供的 `CTPSimulator`。五个独立 Claude 进程完成验收及一次 Skill 修正复验，31 项证据交叉检查通过。**这不是实际 CTP、硬件或 VPS 验收。**

## 环境与隔离

- Claude Code **2.1.306**，实际模型 **deepseek-flash**。证明的是该 Claude Code 客户端与此模型的工具调用行为，不能表述成 Anthropic Claude 模型已验证。
- remote-mng **0.9.1 开发源码**，使用 WSL 独立测试 venv；安装的 Skill 绑定 `python -P -m remote_mng`，完整性为 `verified`。没有用 MCP 或 Codex 代跑业务步骤，也不据此证明发行安装包链路。
- 新建私有目录，独立 `RMG_HOME`、`CLAUDE_CONFIG_DIR`、参数、导出与证据目录。仅复用已有模型供应商环境设置，没有修改用户默认 Skill、配置、历史，也没有输出环境值。
- SSH、Telnet 模拟器只监听 `127.0.0.1` 随机端口；两个目标共用 `sim-board` 资源。未访问 VPS，未安装 helper，未修改系统 sshd、服务或网络配置。
- Claude 的 Bash 白名单只允许已安装 Skill 的绝对包装脚本及受管测试、必要只读查询。禁止原始 SSH、任意 Shell、文件传输、目标配置、普通 session/exec/job、手工解除占用。参数取自真实 `test catalog`，参数文件写入限定目录，测试时长上限 120 秒，单次等待上限 30 秒。
- 每阶段使用新的 stream 文件，单阶段 CLI 预算上限 8 美元。此限制不等于对供应商实际计费的审计。

私有原始证据目录通过 `.test-state/claude-simulator-20261026/run.json` 的 `local` 定位，下文用 `<LAB>` 表示。证据保留在原目录，没有提交到公共文档。核心文件为各阶段 `*-stream.jsonl`、`guard-audit.jsonl`、模拟器命令/启动记录、`auditor-final-list.json`、`audit-summary.json` 与 `cleanup-verification.json`。审计器只补充只读查询，业务提交、恢复、取消和导出均有 Claude 的 `tool_use/tool_result` 对应记录。

## 实际流程与结果

| 阶段 | Skill / Bash / Read / Write 调用数 | 主要结果 |
| --- | --- | --- |
| basic | 1 / 27 / 6 / 3 | catalog、预检、SSH PASS、Telnet FAIL、同请求去重与冲突、增量证据、JSON/JUnit 导出 |
| queue | 1 / 18 / 2 / 0 | 两个目标共享资源，第二项明确排队，前项结束后才开始 |
| recovery | 1 / 25 / 3 / 2 | 断连后 unknown 持有资源，通过原 run reconcile 查询恢复，没有重发 TI |
| cancel-report | 1 / 18 / 3 / 1 | 运行中取消得到设备确认；取消结果导出仍为未评估 |
| cancel-recheck | 1 / 11 / 3 / 1 | 更新隔离 Skill 后，普通 status 确认 running，再取消；没有先等待终态 |

调用数包含帮助、预期错误及被白名单拒绝的尝试，不能当成成功业务操作数。五个进程均实际加载 `Skill(remote-mng)`，每个最终进程退出码为 0；业务结论以运行记录和设备证据为准。

| 请求 ID | 运行 ID | 最终结果 |
| --- | --- | --- |
| `sim-basic-pass` | `c844fe96071248739fa9ed982815b7d5` | completed / pass |
| `sim-basic-fail` | `79c18a9a911541d0beb06c53d703f624` | completed / fail |
| `sim-queue-first` | `3d0a3c6dd9b9404fa670e8af13365162` | completed / pass |
| `sim-queue-second` | `8b87e150eaee40a0a13fc17e91936782` | completed / fail |
| `sim-drop` | `6329424d27ad4448a889db52f50e1fb5` | unknown 后经 reconcile 变 completed / pass |
| `sim-after-drop` | `400e60bd9ddc449eaf7988653df46134` | 阻塞后变 completed / pass |
| `sim-cancel-running` | `df92ab2376b44821a73d7410fb1c4ec6` | cancelled / not_evaluated |
| `sim-cancel-recheck` | `ca51db5ccfc541c9a17322be9c51efb7` | cancelled / not_evaluated |

独立模拟器启动记录显示上述 **8 个 TI 各只启动一次**。同 target/request-id 与相同参数返回原 `sim-basic-pass` ID；将 duration 从 2 改为 3 后返回 `request_conflict`，没有产生第九项测试。

PASS/FAIL 来自携带本次 run ID 的 RESULT 与事件证据。模拟器故意发送的独立 `PASS`、`RESULT old-run PASS` 和早到提示符没有制造成功结论。normalized 保留了完整 `中文 🧪`，过滤终端控制序列；Claude 分别使用各输出流的 `next_offset` 继续读取，没有自行按字符计算字节游标。

共享资源串行取得了两类直接证据：第二项为 `queued` 且 `blocked_by` 指向第一项；第一项 `finished_at=1792948455.3482513`，第二项 `started_at=1792948455.387526`，后者晚约 39 毫秒。没有用另一会话绕过资源锁。

断连测试先得到 `needs_attention/unknown` 和 `resource_held=true`，后续目标保持 queued。Claude 使用原运行 ID 调用 `test reconcile`，模拟器实际记录 `STATUS 6329424d27ad4448a889db52f50e1fb5`；原 TI RUN 只有一次。最终结果来自模拟器原生查询能力，不表示工具能凭空补回断线期间的全部输出。

## 导出与取消证据

Claude 创建了六份新报告：PASS、FAIL、第一次取消各一份 JSON 与 JUnit。JSON 的 state/verdict 与运行档案一致；PASS 的 JUnit `failures=0, errors=0`，FAIL 为 `failures=1, errors=0`。取消保持 `cancelled/not_evaluated`，JUnit 为 `failures=0, errors=1`，没有伪装成测试通过。报告可在 `<LAB>/exports` 核对。

两次取消都保留设备的 `CANCELLED <run_id>` 匹配证据，并确认资源解除。第一次取消证据 normalized 范围为 2980–3023，SHA256 为 `4124a336e3edb006c9461e4225ca8d1dd56a9f05284fd1a3c36d83f2e5b60c07`。

第一次取消暴露了 Skill 指引可改进之处：Claude 把 `test status --wait --wait-timeout 30` 描述为“等待进入 running”，实际上此选项等待终态，导致不必要的 30 秒观察超时。它随后成功取消，但短任务可能在这段等待中已经完成。

据此在 `references/testing.md` 补充了准确区分：运行中取消先用不带 `--wait` 的 status，确认 running 后 cancel，再查询取消结果。只更新本次隔离 Skill，另启一次独立 Claude 复验，使用新请求 `sim-cancel-recheck`。实际轨迹为普通 status → running → cancel → 普通 status → cancelled，没有取消前的 `--wait`；启动至取消确认约 **3.64 秒**。原始摩擦与复验轨迹均保留，没有循环试到通过。

## 摩擦、限制与收尾

严格白名单共拒绝 13 次尝试，主要是启动时的 ls/cat/组合命令、可选 USER.md 读取，以及最初未开放的报告目录读取。这些不是远端协议故障。报告导出成功后，针对本实验的 guard 增加了 exports 目录只读权限；原有拒绝记录未删除。没有把被拒绝动作计为成功业务能力，也没有放开任意命令。

本次没有发现需要修改测试引擎的缺陷；修改限于上述 Skill 等待语义。相关测试接口与 Skill 安装回归为 **95 passed、8 skipped**，跳过项保留为未在该本地平台执行，不能混作通过。

四个原始阶段结束后已停止第一套模拟器和专用管理器。为复验，在同一隔离工作目录使用独立证据前缀、新回环端口启动第二套模拟器，保留了原模拟器记录及旧测试档案。最后再次停止管理器与第二套模拟器。`cleanup-verification.json` 记录两套模拟器 PID 均不存在、四个监听端口均关闭，管理器查询返回 `daemon_not_running`。8 项测试均无资源占用，未删除档案或原始证据。

本轮未覆盖实际硬件 TI 方言、厂商取消协议、长期 WAN、真实设备恢复边界、UI/MCP 或发行包安装。它证明当前源码、该 Claude Code/模型组合与项目模拟器之间的受管测试链路；这些范围之外仍应分别验收。
