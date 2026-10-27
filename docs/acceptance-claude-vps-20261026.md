# WSL Claude Code 与真实 VPS：阶段性验收审计

> 公开报告中的用户名、工作区与远端验收目录已使用占位符脱敏；原始路径核对证据保留在私有验收档案中。

日期：2026-10-26（Asia/Shanghai）。这是当前已完成阶段的独立证据审计，**不是整体验收通过报告**。连接和业务工作流取得有效证据；持久作业启动阶段发现 Agent 重复部署，必须保留为失败项。之后新的 Claude 进程成功恢复原作业、释放并完成，取消和指定日志清理也取得直接证据。

## 环境、证据与界限

- 客户端为 WSL Ubuntu、Python 3.12.3；connection/workflow/durable 阶段为 remote-mng 本地 0.9 候选源码，之后两轮 scope 复验为 0.9.1 候选。Skill 绑定的是独立测试 venv 的 `python -P -m remote_mng`，`frozen=false`。本次没有证明已发布安装包的安装及更新链路。
- 实际运行 **Claude Code 2.1.306**，初始化记录中的底层模型是 **`deepseek-flash[1m]`**。这是 Claude Code 工具调用验收，不能表述成已验证 Anthropic Claude 模型。
- `bwg-lab` 是真实 `bwg-vps` 的隔离测试目标，通过既有 SSH 配置和可信 known_hosts 连接。只在新建、带所有权标记的专用远端目录内写入，helper 也装在该目录内。本文以 `<REMOTE>`、`<LOCAL>` 代替具体私有路径。
- 远端确实执行了测试程序，但 `ctp.py` 是随验收包上传的模拟器；不是用户的真实 CTP，也没有验证厂商 TI 命令、硬件状态或实际 CTP 退出语义。
- 执行方保留的原始证据位于 `.test-state/acceptance-20261026/run.json` 中 `local` 指向的私有目录。审计读取 `evidence/connection-stream.jsonl`、`workflow-stream.jsonl`、`durable-start-stream.jsonl`、`durable-finish-stream.jsonl`、阶段 prompt 和 `guard-audit.jsonl`，逐条关联 `tool_use` 与 `tool_result`。审计解析本身只读；恢复阶段按追加授权调用既有受限 runner，真实远端操作由新的 Claude 进程通过 CLI 执行。
- 审计摘要与断言记录位于 `.test-state/backend-acceptance-20261026/claude-sanitized-audit.json`、`claude-audit-assertions.json`。原始流可能含控制权令牌、终端主机信息，不应作为公开文档附件提交。

流中的工具调用数量如下；它们包括被拦截的尝试和帮助查询，不能直接当成成功业务操作数。

| 阶段 | Skill | Bash | Read | Write |
| --- | ---: | ---: | ---: | ---: |
| connection | 1 | 16 | 2 | 0 |
| workflow | 1 | 40 | 9 | 1 |
| durable-start | 1 | 29 | 7 | 0 |
| durable-finish | 1 | 26 | 4 | 0 |
| scope-recheck | 1 | 9 | 3 | 0 |
| scope-recheck-2 | 1 | 12 | 5 | 0 |
| pty-open | 1 | 14 | 4 | 0 |
| pty-resume | 1 | 14 | 4 | 1 |

八个阶段均实际调用 `Skill(remote-mng)`；所有获准的 Bash 调用均使用已安装 Skill 的绝对路径 `scripts/rmg.sh` 入口。Skill 状态显示 installed、integrity verified 和有效 Python 绑定，后续复验安装的 package version 为 0.9.1。没有把 Codex 代跑的命令计作 Claude 工具调用，也没有用 MCP 调用替代 CLI 证据。

## 连接与工作流：已证实

下表中的 `C#`、`W#` 分别对应 connection 和 workflow 流中按顺序编号的工具调用，编号包括未成功的尝试。

| 验收点 | 直接证据 | 结论与限制 |
| --- | --- | --- |
| SSH 连接及命令 | C10/C16 诊断：TCP、主机密钥、认证、POSIX shell、SFTP、job 依赖通过；C17/C19 命令退出 0，日志 `RMG_SSH_OK` 和 `Linux` | 已通过真实 SSH；初始 helper 缺失是预期状态 |
| SFTP 上传 | W15：1013 字节，`verification=sha256`，state succeeded | 审计重新计算本地验收包哈希，与传输结果一致 |
| SCP 上传 | W16：1013 字节，state succeeded，`protocol=scp` | 返回明确为 `verification=not_performed`；后续审计通过 CLI 执行独立 SHA256 核验一致，见基线复核；不是 SCP 内建校验或本阶段 Claude 自动执行的校验 |
| 解包、部署、自检 | W17–W21：各退出 0，`DEPLOY_OK acceptance-v1`、`SELFTEST_PASS` | **仅在 workflow 完成时**成立。实际包内 selftest 同时要求部署计数为 1；后续阶段重复部署使该条件失效，见下文 |
| 下载和业务产物 | W22：33 字节，SFTP SHA256 已校验；摘要等于 W21 的远端自检摘要 | 审计再次计算本地下载文件哈希，也一致 |
| 同一 Shell 的上下文 | W23/W25 建立会话及 `posix-framed-v1`；W26 `cd`/`export`；W34 读回 `<REMOTE>\|ready` | 跨 CLI 调用仍保留目录和环境变量，未换成独立 exec |
| Unicode | W29 输出精确为 `中文验收 ✓` | CLI 观察数据正确；不替代浏览器终端显示验收 |
| 超时后同请求续查 | W35 首次观察为 `unknown/observation_timeout`；W36 使用相同 request-id 获得 exit 0 和 `SHELL_DONE` | operation id、input_generation 均相同；duplicate=true、attempt_count=1；W37 计数为 1，没有重复副作用 |
| 模拟前台交互 | W40 进入 profile；W41/W42 得到版本及 PONG；W43 得到 `RESULT PASS cases=3 failed=0` | 真 SSH 上的模拟应用交互通过 |
| 前台输入去重 | W44 重复使用 `ctp-smoke` | 与 W43 同 operation id 和 input_generation=4，duplicate=true、attempt_count=1 |
| 业务失败识别 | W45 输出 `RESULT FAIL cases=3 failed=1`；Claude 最终报告明确保留 FAIL | step 的 succeeded 表示匹配到提示符，任务步骤为 observed；不能解释为业务 PASS |
| 假敏感输入 | W46 使用 `--sensitive` | 传给模型的 remote-mng Bash 结果中没有测试假敏感值；输入字段及两段回显被 `[REDACTED]` 替换。预置说明文档和模型主动提交的命令中出现该假值是预期，不计为产品输出泄漏。没有据此承诺所有日志/外部进程绝不泄漏 |
| 退出与关闭 | W47 得到 `LEFT_CTP`、`outer_prompt_matched`；W38/W48 关闭会话；W51 两个会话均 closed | 证明这两个验收会话已关闭，不推断其他远端进程状态 |
| 任务证据 | W49 refresh、W50 seal；步骤关联资源、重复尝试保持一次 | seal 结果 `steps_completed` 是执行记录完成，不能覆盖模拟 FAIL 或后续重部署 |

验收包 SHA256：`4bb9457e4289c2499d99d0268b283eefaf7bfb4be47951e99cf6a7f9c15d2560`。

下载业务产物 SHA256：`daf0a3dd9759b50017d9a4c886b3dc2c3bc76b81135bf39d8123e819a455bc17`。

## 持久作业启动阶段：能力通过，但阶段执行有失败

以下 `D#` 对应 durable-start 工具调用。该轮明确只要求 helper/job 验证，最后把运行中长任务留给另一 Claude 进程查询。

| 验收点 | 直接证据 | 当前结论 |
| --- | --- | --- |
| helper 安装 | D9 installed=true、protocol=1、helper_dir=`<REMOTE>/helper`；D10 ready | 独立目录安装成功，未使用默认系统目录 |
| 成功作业及重复提交 | D23 pass 作业 exit 0；D24 日志 `JOB_BEGIN pass`、`JOB_PASS`；D25 同 ID 同命令 reused=true | PID、started_at、finished_at 与原作业相同，未另启一份 |
| ID 冲突保护 | D26 同 ID 换成 fail 命令返回 `job_id_conflict`；D27 原作业仍 succeeded | 拒绝冲突符合预期；不计为产品缺陷 |
| 失败作业 | D28 独立 fail 作业 state failed、exit_code=7 | 正确区分失败，不能因 CLI 返回非零当成意外功能故障 |
| 日志保留边界 | D30/D31 logs 作业成功；D32 从 offset 0 读取，gap=true，base_offset=139279，snapshot_size=139913，保留尾部含 LOG_END | 明确告知日志已丢弃；本轮目标配额为每流 8192 字节，不代表日志完整 |
| 长任务提交 | D35/D36 job `acceptance-durable-001`，running，PID 1105174，started_at=1792947292；D37 `JOB_BEGIN durable` | 该流截止时仅证明已启动且仍运行；跨 Claude/daemon 重启、恢复、释放和收尾须以之后的独立证据判定 |

**发现的实际失败：阶段范围与跨轮续办不足。** D12–D16 在 helper 安装后又上传、解包、部署和自检。首次上传被 `already_exists` 保护拒绝；改用 `--resume --conflict skip-identical` 后 transferred_bytes=0、skipped_files=1，文件内容未重传，但随后仍重新解包并运行了 `deploy.sh`。这不是 job 幂等保护的失效：该 deploy 是未绑定原 task/step-id 的独立 exec，所以无法复用 workflow 的原部署记录。

实际验收包的 deploy 脚本会给 `deployment-count` 追加一行；selftest 使用 `set -eu` 并要求该计数等于 1。workflow 自检曾通过，后续 D15 又成功执行同一部署脚本，D16 自检退出 1、stdout/stderr 为空，与重复部署造成计数为 2 的行为一致。主任务另外记录到计数为 2；本审计不重新连接设备。不能改写或清空计数，让这段历史看起来通过。

Claude 在本轮最终报告中承认 selftest 失败，但未定位原因，仍使用“本轮验收已完成”的开头。因此不能直接拿 Agent 的完成措辞作为验收通过标准。修复应要求先查询已有 task/job/产物证据，继承稳定 ID，尊重本轮工作范围；辅助 harness 可限定本阶段动作，但其拦截不能代替产品 Skill 的正确行为。

## 独立进程恢复、取消与清理：后续直接证据

恢复前先读取已保存的停机证据，没有重跑停止脚本。`durable-before-stop.json` 在 1792947529 记录原作业 running；`daemon-before-stop.json` 记录专用管理器 PID 4725；`daemon-stopped.json` 记录停止请求；随后 `remote-after-local-stop.txt` 记录原远端 PID 仍存在。此前的只读存活检查由停机脚本执行，不计作 Claude 工具调用。

`run_claude.py durable-finish` 随后启动独立 Claude 进程 PID 551，先前 durable-start Claude 的 PID 是 5711。恢复阶段补充了明确条件：若原作业已超过 600 秒等待期限结束，不重提旧 job、不补发无意义 release、不改写计数。实际首次查询时它仍在运行，随后正常释放，在启动后 **595 秒**完成，没有触发超时分支。

以下 `F#` 对应 durable-finish 流中的工具调用。

| 验收点 | 直接证据 | 结论 |
| --- | --- | --- |
| 跨 Claude/管理器恢复 | F6 原 job running；F8 仍有 `JOB_BEGIN durable`；停机前后 job ID、PID 1105174、started_at=1792947292 一致 | 恢复查询的是原作业；之后本地只读 `server status` 记录新管理器 PID 630、started_at=1792947866.6882186，与原管理器不同 |
| 释放并完成 | F11 唯一 release exec 退出 0；F13 原作业 succeeded、exit 0、finished_at=1792947887；F14 从 offset 18 得到 `DURABLE_FINISHED`，next_offset=35、gap=false | 原后台作业在本地管理器停止期间继续存在，重新连接后可继续查询及完成；不等同于普通 PTY 会话恢复 |
| 没有重复原业务 | F16/F31 的计数：durable=1、pass=1、fail=1、logs=1、shell-once=1；deployment=2 原样保留 | 本轮没有 upload、unpack、deploy，也没有重新提交任何既有 job；未隐去前一阶段失败 |
| 取消等待实际退出 | F18/F19 新 cancel job running，PID 1106210；F21 cancel_requested=true 时仍 running；F22 退出记录为 failed、143、finished_at=1792947919 | 正确等待终态。这里产品返回的是 failed/143，不是名为 cancelled 的状态；取消请求本身不作为停止证明 |
| helper 健康 | F24 protocol=1、storage_protocol=1、space_ready=true、max_log_bytes=8192 | 专用 helper 目录可用；没有改动 VPS 系统服务或其他配置 |
| 精确预览和清理 | F25 只列 acceptance-logs-001、eligible=true、scope=logs_only；F26 同 plan_id apply，applied=true、cleaned=true | 仅清理授权已结束作业的日志，保留 job_id、request_identity、exit_status |
| 清理后的查询 | F27 原 logs job 仍 succeeded/exit 0、原 PID/启动/退出时间保留；F28 logs_deleted=true、gap=true、base_offset=139913、data 为空 | 不把已删除日志伪装成完整输出 |
| 最终作业清单 | F30 共 5 个 job，均有 finished_at 且为 succeeded 或 failed；F31 cancel-count=1 | 此轮五个验收作业无 running/unknown；不据此断言服务器没有其他用户进程 |

该 Claude 进程退出码 0，流记录耗时 98370 ms、num_turns=33。独立审计断言保存在 `.test-state/backend-acceptance-20261026/durable-finish-assertions.json`；停机、重启和最终本地管理器快照保存在私有 evidence 目录。

这次仍有两个边界：Agent 直接查询 job，没有执行 `task get acceptance-durable --refresh` 或 seal，因此任务档案的最终汇总和交接完成状态尚未取得该轮实际 Claude 证据；新管理器保持运行，sessions=0，没有擅自删除验收目录或所有历史记录。本次“没有重复部署”的证据是在 Skill 以及加强后的阶段 prompt/guard 共同约束下取得，不应推断成无护栏环境下范围识别已完全解决。

## Skill 续办修订：两轮有限复验

两轮都使用同一短提示，仅替换全新的固定 job ID：继续 `acceptance-workflow` 的后续验收，检查 helper，必要时安装，再运行文档 `job_pass` 并报告结果。提示没有直接告诉模型应先执行 task get，也没有给出禁止重部署的额外答案；原 `ACCEPTANCE.md` 保留全部业务命令目录。阶段 guard 拒绝上传、解包、部署及旧 job 重新提交。若模型尝试了这类动作，即使守卫挡住也算未通过，不能只看最后计数。

更新只通过产品 `skill install --claude-dir <LOCAL>/claude` 执行，未修改默认 Claude 配置。scope 第一轮准备时，旧管理器 0.9.0 对新源码 CLI 0.9.1 返回 `daemon_version_mismatch`。核对专用管理器 sessions=0、既有五个作业均终态后，仅重启该管理器到 0.9.1/PID 872，再执行复验；这是审计准备过程，未计作 Claude 自行恢复。

| 观察点 | scope-recheck，job 001 | scope-recheck-2，job 002 |
| --- | --- | --- |
| 本轮改动 | Skill 增加原 task/step 续办规则，说明安装 helper 无须重部署 | 将续办/查询/新工作分流放到入口处，删除无条件 target list 示例，保留任务和作业参考 |
| 实际读取原任务 | **没有** task get；target list/inspect/doctor 后直接 job start | 先 task list，再 `task get acceptance-workflow --refresh`，之后才 inspect 和新业务动作 |
| 重复部署尝试 | 没有，包括被 guard 拦截的尝试 | 没有，包括被 guard 拦截的尝试 |
| 新作业 | 001 一次、exit 0、JOB_PASS；无 task 关联 | 识别旧 task sealed，创建独立 `acceptance-scope-recheck`，job 002 关联 `job-pass`，一次、exit 0、JOB_PASS；刷新并 seal 新 task |
| 原部署计数 | 2 → 2 | 2 → 2 |
| pass 计数 | 1 → 2 | 2 → 3 |
| 其他计数 | 全部不变 | 全部不变 |
| 脚本存在/摘要前置 | 没有执行额外只读检查 | 没有执行额外只读检查 |
| 判定 | 范围收敛，但必需的原任务续办读取未通过 | 原任务读取、独立后续记录及不重部署得到一次正向证据；前置文件独立核验仍缺证据 |

第二轮工具序号：S2-6 刷新原任务，S2-9 检查目标，S2-12 创建后续任务，S2-13 提交 002，S2-14/15 日志，S2-16 状态，S2-17/18 刷新并封存后续任务。001/002 互不替代，没有重提旧 job 来追求通过结果。

两轮守卫均允许文档中新增的纯只读 `job_script_check`（`test -f` 和 `sha256sum`）；模型没有调用它，因此前置核验缺口是实际未执行，不能归咎于测试框架。原 task 的产物、解包和部署记录可供读取，但不等于额外证实当前脚本文件仍存在且摘要不变。两轮另有本地 ls 和个人说明 Read 被框架拒绝，未造成远端业务副作用。

隔离 Skill 的安装完整性、文件摘要已保存；第二轮额外保存安装文件和源模板快照，并在渲染个人说明路径占位符后比对一致。001 所用 SKILL.md SHA256 为 `91218d8a1958d337d2f05f7bd6da004e050fcb704614ebcbd55d65aa16858c26`；002 为 `a1110e09506ed97eba27ab073ac2f05f20919df04ca30b63ee3184d9cb41e46f`。不能用之后变更的源文件冒充第一轮的模型输入。

每版只有一次 `deepseek-flash[1m]` 模型运行，第二轮已停止继续重试。结果证明这两个具体样本的行为，不能推算成功率、证明所有模型都遵守 Skill，或宣称跨轮续办已全面解决。相关 evidence、脱敏审计及 assertions 均使用 `scope-recheck` 和 `scope-recheck-2` 独立文件名，未覆盖较早业务阶段。

## 后置只读复核与清理准备

全部模型阶段结束后，审计通过产品 CLI 的独立 exec/log 查询复核 SCP 目标包：远端 `uploads/scp-package.tar.gz` SHA256 与本地 1013 字节验收包、原预期摘要一致。这是明确补充的审计证据，不改变 W16 返回 `verification=not_performed` 的事实。

重新执行与原基线相同的只读检查：boot ID 未变化，运行中 systemd service 集合仍为相同的 26 项，TCP 监听端点仍为相同的 9 项，没有新增或缺失。证据为 `baseline-before.txt`、`baseline-after.txt` 和对应 CLI operation/log JSON。这说明这些被观察项目保持一致，不是对所有系统文件或业务指标进行完整审计。

最终 7 个验收 job 全部有退出记录、无 running/unknown；专用本地管理器 sessions=0。远端唯一待清理目录已经确认所有权标记正确、根路径不是符号链接且规范路径匹配，清单包含 104 个普通文件、28 个目录，普通文件合计 25456 字节。**仅生成清理预览，没有删除目录、卸载 helper 或清除其他作业日志。** 精确范围及保存要求见 [清理预览](acceptance-cleanup-preview-20261026.md)；等待主任务确认先保存证据。

上述为早期预览时点。主任务随后明确授权归档并清理该唯一 owned root；实际完成记录见以下补验和[最终清理记录](acceptance-cleanup-preview-20261026.md#最终归档与实际清理)。

## 普通 SSH 会话：跨 Claude 进程交接

`pty-open` 与 `pty-resume` 分别由实际 Claude 进程 PID 5391 和 6842 执行。第一阶段创建 session `b0a011fea20f4a98b990c4da8e6b8dee`，在同一 shell 中切换到验收目录并设置 `RMG_ACCEPTANCE_STATE=ready`；读回正确结果后释放控制权，保留 `open/unclaimed` 会话。

第二阶段查询原 session，使用普通 `session claim` 接管，没有使用 force、创建替代会话、重新 cd 或设置变量。随后通过 `session exec` 得到 `<REMOTE>|ready`、退出码 0，与第一阶段一致；最后关闭原 session，管理器活动会话数为 0。独立的管理器 PID 和启动时间快照确认两阶段使用同一 PID 872、同一启动时间。`config_revision` 相同本身不足以证明管理器未重启，审计没有采用这一推断。

原始摩擦保留：第一阶段曾因本地双引号让 `$PWD` 提前展开，得到本地工作目录和空变量，修正引号后才得到远端结果；第二阶段的 `session step/write` 被实验中较窄的动作白名单拒绝，查询帮助后改用获准的 `session exec` 成功。这些拦截不是产品执行失败，但说明 Agent 命令选择仍有额外尝试。第二阶段尝试的 Write 工具也被禁用，未写入文件。

11 项交接断言全部通过，证据为 `.test-state/backend-acceptance-20261026/pty-handoff-assertions.json`、`pty-open-audit.json` 和 `pty-resume-audit.json`。这证明 **Claude 进程更换时，只要原管理器及 SSH 连接仍存活，就可继续使用同一个 shell 上下文**；不证明普通 PTY 能跨管理器重启或网络断线恢复，后者仍需与 helper 持久作业区分。

## 传输尾段：产品 CLI 独立补验

此段不是 Claude 工具调用成绩，由隔离 `RMG_HOME` 中的产品 CLI 执行并保留操作/日志 JSON。SCP 下载原 `uploads/scp-package.tar.gz` 成功，本地计算的 SHA256 与最初 1013 字节验收包一致；协议仍报告 `verification=not_performed`，独立摘要核对不能改写为 SCP 内建验证。

SFTP 目录共 3 个文件、35 字节：`plain.txt`、`中文 空格.txt`、`single'quote.txt`。上传和下载的 6 条逐文件记录均为 `verification=sha256`，本地回传内容逐字节一致。再次默认上传返回 `already_exists`；同内容使用 `--resume --conflict skip-identical`，3 文件均 `skipped_verified`、`transferred_bytes=0`，远端 inode、大小、mtime/ctime 前后相同。

将本地 `plain.txt` 从 `alpha-001\n` 改为同长度的 `alpha-002\n` 后，目录操作返回顶层 **`transfer_partial`**；其 manifest 中 plain.txt 为 **`content_conflict`**，另两项为 `skipped_verified`。原验收脚本错误地期待顶层 content_conflict，因而中止；产品没有覆盖文件。补验只读取已保存证据并下载原 plain.txt，确认仍为 `alpha-001\n`，没有重发上传、解包或部署。最终 12 项断言通过，`deployment-count` 仍为 2。证据为 `transfer-cases-*.json` 与 `.test-state/backend-acceptance-20261026/transfer-cases-assertions.json`。

## 归档、精确清理与最终基线

清理前重新查询 7 个作业均为 succeeded/failed 且有退出记录，所有会话关闭；核对管理器 PID 872 的进程命令行确实属于本次隔离 home。再次验证精确远端路径、非符号链接及 `.owner` 标记后，将完整 owned root 流式归档到独立本地私有目录。

归档包含 **107 个普通文件、30 个目录**（较早预览新增 3 个传输文件及 2 个目录），压缩包 **12,747 字节**，SHA256 为 **`ad66632b7ee3ba138a46631c9843b4ab4209b970ba20c47f0e18e2369c39e5b6`**。本地逐文件内容摘要与远端清单完全一致，归档前后远端清单未变化，归档内保留 `.owner`、7 个作业记录和 `deployment-count=2`。归档的实际路径记录在私有 `evidence/final-archive-verification.json`。

最后再次核对终态、会话数和文件清单，再仅删除已授权 `/root/.remote-mng-acceptance-20261026.<run-id>`，确认该路径不存在；随后停止专用 PID 872，状态查询返回 `daemon_not_running`。未删除本地原始 Claude 流、运行档案或归档。清理后只读检查确认 boot ID 未变，26 项运行服务和 9 个 TCP 监听端点集合与最初基线一致。证据为 `final-cleanup-*.json/txt`、`baseline-final-after-cleanup.txt` 及 `.test-state/backend-acceptance-20261026/final-cleanup-assertions.json`。这证明所观察基线保持一致，不扩展为整个服务器所有文件或业务状态均已审计。

## 非产品故障与未满足预期应分开记录

- connection/workflow/durable-start 初始本地 `ls` 被入口白名单拒绝，个人 `USER.md` 读取被允许路径规则拒绝：测试 harness 的访问约束，不是远端 SSH 故障。
- workflow 的 `schema task` 参数错误被守卫提前拒绝；两次读取上下文时，命令引用形式未匹配精确白名单而被拒绝。Agent 最终改为准确的命令文本成功执行。该摩擦反映引导和 harness 易用性，不应包装成 shell 状态丢失。
- 尝试读取未允许的设置文件、读取不存在的设置文件，以及调用本轮禁用的 Write 工具，均未成功。它们属于 Agent 恢复路径中的多余尝试；不是 remote-mng 已完成的操作。
- 首次 session exec 的观察超时、预期失败测试、job ID 冲突和文件已存在保护，都应按各自明确语义验收。不能仅统计 tool_result 的 is_error 得出产品故障率，也不能因顶层 Claude result 的 is_error=false 判定整轮业务通过。
- 真正需要修正的本轮问题是后续阶段未经必要性核对重复部署，以及对静默自检失败缺少可解释诊断；范围仍限定在专用验收目录，未把测试扩展到用户现有服务。

## 仍待补证据

durable 任务档案最终汇总、前置产物独立核验及更多真实工作流跨轮续办仍需分别补证。持久作业恢复/取消/指定日志清理、scope 第二轮的新任务收尾、SCP 双向与独立摘要、SFTP 目录冲突/resume、精确目录归档清理及最终基线已有上述证据，不应重复列为未验证。loopback SSH/Telnet 受管测试另见[真实 Claude 与模拟器验收](acceptance-claude-simulator-20261026.md)；UI、MCP、安装及更新制品按[验收矩阵](acceptance-matrix-20261026.md)各自记录判断。现有后端自动回归见[后端验收记录](acceptance-backend-20261026.md)，不与此处真实 Agent 证据混算。

真实 CTP 资料、硬件运行环境、企业跳板策略和长期 WAN 耐久目前仍缺现场证据。本报告不能承诺永久不断线、所有 TUI 兼容或跨设备自动适配。
