# 个人任务与状态控制台

以下入口中的 `<SKILL_BASE_DIR>` 替换为加载 Skill 时的实际目录。任务 ID 表示一次用户工作，step-id 表示其中一次行动；提前分配稳定 ID，响应丢失后用它们查询。不要把反复调用原步骤当成查询，也不能换 ID 盲目重发。

受管 CTP/TI 的排队、执行和证据由 [交互测试任务](testing.md) 管理，具有独立测试运行 ID。`task` 的步骤完成不能代替测试 `verdict`；测试命令不套用 `--task/--step-id`。部署步骤和测试结果分别保留其 ID，按实际证据汇总。

## 续办已有工作

先 `task get TASK_ID --refresh` 读取原步骤的参数、状态、结果和关联资源；ID 不明时用 `task search --query 关键词` 搜索全部任务，按需要加 `--state active`，再用返回的 `next_offset` 翻页。只读核对本轮所需的前置产物，例如脚本是否位于记录中的路径、包摘要或版本是否符合要求。已满足的前置步骤直接复用；缺失或失配时先查明原因，只补当前阶段必需且已获授权的部分。未知结果按原 ID 查询，不把缺少证据解释成必须重做。

例如部署已完成，本轮只要求安装 helper 并启动长任务，就核对已有脚本，检查或安装 helper，再提交该长任务；不重新上传、解包或部署。命令示例和 `project inspect` 输出是可选操作，不是待执行清单。已有部署不能通过改用独立 `exec` 或新 ID 绕开原步骤；用户明确要求的新一次部署才是新工作。

## 检查和创建

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json doctor
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json target inspect lab --directory /tmp
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task create deploy-01 --title "部署并验证测试包" --target lab --artifact-file ./build/package.tar.gz
```

本地 doctor 不启动 daemon。目标检查建立连接并进行只读探测，不部署或安装；`not_checked` 不是通过。检查旧 daemon 时不要未经核对活动会话就重启。

**计划使用 `job` 时，首次提交前确认检查结果中的 `helper` 和 `job_dependencies` 均为 `pass`。** 辅助程序缺失且安装属于当前任务需要和授权范围时，先安装、再检查；不要直接尝试 `job start` 来探测安装状态：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json helper install lab
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json target inspect lab --directory /tmp
```

已检查通过则跳过安装；普通 exec 或前台操作不因缺少 helper 而必须安装。更多能力条件见 [持久作业](jobs.md)。

## 跟踪每一步

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json file upload lab ./build/package.tar.gz /tmp/package.tar.gz --wait --task deploy-01 --step-id upload --label "上传产物"
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json job start lab --script ./deploy.sh --job-id deploy-01 --task deploy-01 --step-id deploy --label "部署"
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task get deploy-01 --refresh
```

长任务详情返回 `step_count` 和 `next_offset`。用 `task get TASK_ID --offset N` 读取下一页，用 `task get TASK_ID --from-step STEP_ID` 直接查看 `decisive_step_id` 指向的异常步骤。控制台与 MCP 的 `task_get` 采用同一分页和脱敏规则。

等待前一步实际完成后才启动依赖它的步骤。`job start` 返回 running 表示仍在运行，不能直接执行验证。`task get --refresh` 查询关联远端作业，默认 get/list 只观察本地记录。网络失败时保留的 `last_confirmed_state` 不是当前状态。

步骤出现错误时先检查该次提交的 `error.code`。遇到 `helper_not_installed` 或 `helper_upgrade_required`，请在授权范围内安装或更新 Helper。对于同时带有 `business_input=not_sent` 的 `helper_home_unavailable` 或 `helper_shell_required`，请先修复目录或 Shell。在这些前置条件修复后，使用原 task/step/job ID 和相同参数显式继续。后续查询失败只影响该次观察。`job_id_conflict` 表示旧作业归属于另一请求，先核对冲突，再为确属新的工作创建新步骤和作业 ID。

其他 `unknown`、超时或响应丢失应使用 `task get --refresh`、原 `job status` 和日志查询，**不要循环原 `task invoke` 或 `job start`**。重复步骤返回旧记录不代表重新执行。`job_not_found` 也不能证明从未执行；检查目标与状态目录后仍无足够证据，就说明任务暂时阻塞及需要核实的内容，保留原 ID，不靠重发命令推进。

部署已确认成功后，再在共享终端执行项目约定的验证。以下示例假设部署已将验证脚本安装到 `/tmp/releases/current/verify.sh`：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session run lab 'sh /tmp/releases/current/verify.sh' --request-id deploy-01-verify --task deploy-01 --step-id verify --label "验证版本与功能"
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task seal deploy-01
```

共享终端验证没有收到结果时，用 `session run-get lab deploy-01-verify` 查询原命令。seal 表示本次计划的所有步骤已经提交，不能把失败或未知状态改成成功。任务 `succeeded/outcome=steps_completed` 表示记录步骤完成；`business_verification=not_inferred` 表示工具没有替你判断业务。根据验证脚本退出码、版本和测试输出总结实际结果。

## 前台操作

按交互参考配置 profile 并打开前台，把实际返回值替换到命令：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session step SESSION_ID "TI RUN SMOKE" --token CONTROL_TOKEN --request-id smoke-01 --expect "RESULT PASS" --timeout 20 --task deploy-01 --step-id smoke
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session step-get SESSION_ID smoke-01
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json session step-observe SESSION_ID smoke-01 --timeout 10
```

`request-id` 标识会话中的输入，`step-id` 关联个人任务。`step` 先记录再发送，默认按区分大小写的文本匹配。`step-get` 查原回执，`step-observe` 按原条件继续观察，两者均无需携带令牌和任务标志。后续发生其他输入或终端断开时，旧步骤可能保持未知。缺少匹配时先核对证据，保留原请求编号。

重复 task 中的 session.open 只返回会话 ID，不保存控制令牌。根据 `control_required/advice` 重新取得写入权；`claim --force` 会撤销当前控制者，需核对是在恢复自己这次工作。已确认退出后直接关闭或释放，不再次发送退出输入。

## 换对话与个人配方

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task list
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task get deploy-01 --refresh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json project inspect --file ./rmg-project.json
```

project inspect 验证本地输入文件、计算摘要并输出步骤 method/params，**不执行清单中的命令**。先核对是否对应用户本次任务；将已核对步骤 params 保存为临时 JSON 后，可显式调用：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json task invoke deploy-01 --step-id upload --method transfer.start --params-file ./upload-params.json --label "上传产物"
```

也可使用普通 CLI 加 --task/--step-id。清单只引用一个已配置的本地目标，凭据不写入清单，构建仍用业务项目已有工具。

## 查看与取消

用户要查看时调用 `ui` 打开本地网页，`ui --no-open` 仅返回地址。URL 含本地访问密钥，不分享。页面显示任务、设备检查、执行日志、观察时间和日志缺口。

控制台也支持设备与认证引用、交互模板、Helper、配置备份和人工接管。配置被开发者修改后，重新读取 snapshot/目标状态；出现 revision 冲突时不强行覆盖。已有作业占用的设备别名不能改指向另一台设备，必要时创建明确的新别名。

已知多步骤计划可在首次创建任务时传 `--plan-file ./plan.json`，文件为 `[{"label":"...","method":"exec.start","params":{"command":"..."}}]`。计划供开发者审查，不会被自动执行，也不证明相关步骤已完成；实际行动仍使用稳定的 task/step ID。

开发者在控制台「工作流 → 快捷命令」保存的固定命令可由 Agent 复用：

```sh
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json template list
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json template get OPERATION
bash "<SKILL_BASE_DIR>/scripts/rmg.sh" --json template run OPERATION --target TARGET --request-id REQUEST_ID --revision REVIEWED_REVISION
```

最后一条默认仅预览。核对目标、固定命令、工作目录和现有授权后，用相同参数加 `--apply` 提交。保存返回 task_id，随后 `task get TASK_ID --refresh` 和读取日志；不把 submitted 当成功。响应不明时重用原 request-id/版本只返回原任务，不换 ID 重发。命名操作不插值变量，不在命令中嵌入密码；长任务选择 job 模板并先确认 Helper 能力。

明确需要取消时，用网页确认或 `task cancel TASK_ID`。只取消本任务自己创建的受管作业；取消请求不等于已经退出，之后刷新确认。普通 exec、前台应用和其他业务进程不会因此被终止。
