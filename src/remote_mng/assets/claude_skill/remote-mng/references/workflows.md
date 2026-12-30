# 编写、分享和接续工作流

`workflow validate --file -` 从标准输入接收 UTF-8 定义，先校验结构和依赖。保存使用同一份定义及稳定请求号，保存不会运行。任务库变更丢回执时，先用 `workflow change-get --request-id INTENT --scope library` 查询原修订。环境和分组改用 `environment`、`group`。MCP 对应 `workflow_validate`、`workflow_change_get`。未找到记录时保留未知状态，不能自动重放。

从正常对话发起时，通过 SKILL.md 指定的 CLI 入口调用 CLI。从控制台复制的委托带有管理器所在系统、CLI 参数和 `--home` 时，在该系统使用给定入口和目录。每次调用都使用同一个管理器，控制台即可看到同一份定义和运行记录。

## 从记录起草与切换环境

先用 `workflow draft --review-only ID1 ID2` 核对用户选定记录的复用条件与排除原因。用 `workflow draft ID1 ID2` 生成草稿，不重发操作。核对原终端的目录和依赖，补足缺项。已有工作流内部的操作须回原任务处理，保留审批和核验。

用 `workflow environment list FLOW_ID` 获取环境编号和修订号，再用 `workflow environment resolve FLOW_ID ENV_ID --revision N` 核对绑定和实际路径。控制台的默认环境不会自动用于 CLI。指定环境时给预检和运行都传 `--environment ENV_ID`。仅在用户要求运行时使用同一修订、核对令牌和稳定请求号提交。环境失效时停止并重新核对设备身份，不自动改用原位置。

需要临时变更时，复制已核对的 `run_settings`，用 `--settings FILE` 或 `--settings -` 取代 `--environment`。只在用户要求保留时才用 `workflow environment save FLOW_ID NAME --revision N --environment-revision E --settings FILE --request-id ID` 另存。检查文件与终端账号各自看到的实际目录；仅在确认同一角色的目录关系后设置 `path_links`，不要批量替换命令正文。命令和测试参数只传公开值。

## 连续构建、传输、核验与回归

已明确命令和执行位置时，用一次 `workflow save --file FILE --binding ROLE=TARGET --expected-generation ROLE=GENERATION --request-id REQUEST` 创建并绑定。工作目录角色也可用 `--binding ROLE=PATH`。完整 MCP 的 `workflow_save` 接受 `bindings` 与 `expected_target_generations`。新建可省略 `name`，校验只建议名称，保存回执含最终名称。明确指定的重名不覆盖。按 `workflow get` 的 `role_actions` 和 `role_tests` 分别核对设备清单的 `workflow_actions`、`runnable_tests`。分享前检查定义，设备绑定保留在本机。

用户明确要再次执行同一项只读查询时，先看 `workflow list --summary` 的 `repeatable` 和 `latest_run.id`，或使用预检的 `repeat_of`。只有符合条件时才可用 `workflow run FLOW_ID --revision N --repeat-from PREVIOUS_RUN_ID --request-id NEW_ID`。MCP 对应 `workflow_run(repeat_from=...)`。管理器会复查成功回执、设备身份、执行环境和任务修订。条件变化后按正常预检核对。查找未决结果时始终用原请求号，不能再次运行。

已有流程先查 `workflow list` 和当前修订。在用户授权的范围内预检，核对设备、执行位置、产物、覆盖影响及测试判据，再发起一次运行。

```sh
rmg --json workflow preflight FLOW_ID --revision N
rmg --json workflow run FLOW_ID --revision N --review-token REVIEW --request-id INTENT --wait
rmg --json workflow report RUN_ID --wait --wait-timeout 120
```

有脚本时，预检返回 `script_sha256`。核对来源与摘要后使用同一预检标识，实际暂存的脚本变化会阻止启动，需先复核。用预检实际返回的 review_token。临时设置要逐项沿用。运行已返回完整报告时不需要第三条命令。响应丢失用 `workflow request-get FLOW_ID --request-id INTENT` 先找回运行。等待超时不取消任务。遇到 waiting 时，在原运行核实指令、文件候选或覆盖差异，等授权后继续。不得自动确认。

报告对比上次成功运行，可用 `--baseline RUN_ID` 指定同一工作流的记录。先看 `state`、`test_verdict` 和 `tests_skipped`。按 `timeline` 回查版本、文件摘要、日志和原始测试编号。环境为历史快照。项目 HEAD 不含未提交修改。比较有权限读取的项目源代码和日志，给出证据与待验证的解释，不把时间先后当作根因。排查请求不授权重跑。

先用 `activity list --grouped` 查看每项工作的整体进度。查单步、选取保存来源时用 `activity list` 找到独立成功操作，`workflow draft ID ...` 只返回草稿。保存时仅写出其 definition，绑定时核对设备身份。检查每步的独立 Shell、项目相对路径和环境。文件来源要明确指向本次构建产物。已有工作流的内部操作回到原工作流处理。

用 version 2 格式。构建步骤声明 `produces`，传输步骤 `source` 引用 `{{steps.build.output}}`。另设一条只输出公开版本标识的命令，使用 `capture_version: true`。加载成功后从实际运行的设备回读单行版本，以 `verify_version_from` 指向上游版本步骤 ID。测试步骤用 `kind: test`、已配置的 `test` 名和 `parameters`，按 `needs` 串联版本核验。受管测试设备不接收直接 Shell 部署。未知结果只查原测试，补证后按授权使用 `workflow approve RUN_ID STEP_ID --test-run-id TEST_RUN_ID` 采纳。

## 根据一句话制作并保存

可复用的一条命令也可保存为单步工作流。使用 `remote` 执行独立设备命令，使用 `job` 提交 Helper 后台作业。旧快捷命令继续用原模板名称和回执查询。

1. 用 `--json workflow list` 定位已有工作流。编辑时再用 `--json workflow get FLOW_ID` 读取最新定义和修订号。只改用户提出的部分，保留已有步骤编号、脚本和条件。
2. 从授权的项目文件核对实际命令、脚本位置和运行需要的输入。只追问影响结果且从项目中查不明白的信息。把项目目录和设备写成角色，接收方可在首次运行时选取自己的实际位置。
3. 在临时目录写 UTF-8 定义文件。下面的最小示例假设项目确实有 `tools/summarize.py`。使用项目脚本时，把相对路径写入 `requires` 和对应步骤的 `script`。直接输入命令时改用 `action`，不需要脚本的工作流使用空的 `requires`。制作新的普通命令步骤时给 `local` 或 `remote` 设置 `"command_mode":"checked"`。每行一条命令；同一步内共享 Shell，失败即停。需要运行目录时设置 `cwd`，本地用项目相对路径，设备用绝对路径。可把服务就绪检查单列为一步。编辑已有的高级命令或脚本时保持原执行方式。普通顺序清单从第二步起用 `needs` 引用上一步的编号。

```json
{
  "format": "remote-mng.workflow",
  "version": 1,
  "name": "汇总项目测试结果",
  "description": "",
  "roles": [{"key": "project", "kind": "workspace", "label": "项目目录"}],
  "requires": ["tools/summarize.py"],
  "steps": [{
    "id": "summary", "kind": "local", "role": "project", "label": "汇总测试结果",
    "script": "tools/summarize.py", "needs": [], "when": "success"
  }]
}
```

4. 使用 `--json workflow save --file FILE --request-id REQUEST` 保存，修改时附上 `--id FLOW_ID --revision N`。保存会校验定义。每次新编辑使用新的请求编号，同一次保存丢回执时用相同定义和原请求编号重新查询保存结果。若提示修订冲突，先重新读取、核对并合并用户修改。
5. 用 `--json workflow get FLOW_ID` 回读，向用户报告名称、步骤摘要、工作流编号及还需提供的位置。用户可以从控制台「工作流」按名称选中并继续修改。收到执行指令后再核对本次位置和启动。

## 在多个环境之间传递文件

为新建的跨环境工作流设置 `"version": 2`。每个执行位置一个角色。管理器上的项目用 `workspace`，远端开发机和测试机各用独立的 `device`。角色留给接收方绑定。先核对各环境、编译命令、产物名或模式、接收及解压目录、实际启动命令，再制作。所在环境决定路径含义，远端 Linux 的 `/opt` 可以直接保存。共享包中的 `requires` 和 `script` 仍使用可移植的相对路径。

例如，已定义设备角色 `dev` 和 `test` 时，下面是一个顺序清单的 `steps`。示例中的项目路径和脚本名需要换成现场值。

```json
[
  {"id":"build","label":"编译","kind":"remote","role":"dev","cwd":"/work/ctp","action":"./build.sh","command_mode":"checked","timeout":3600,"produces":"/opt/ctp-*.tar.gz","needs":[],"when":"success"},
  {"id":"ship","label":"传包","kind":"transfer","from_role":"dev","role":"test","source":"{{steps.build.output}}","destination_dir":"/data/incoming","needs":["build"],"when":"success"},
  {"id":"unpack","label":"解压","kind":"remote","role":"test","cwd":"/data/incoming","action":"tar -xzf {{steps.ship.output}}","command_mode":"checked","timeout":3600,"needs":["ship"],"when":"success"},
  {"id":"load","label":"启动","kind":"remote","role":"test","cwd":"/data/incoming/ctp","action":"./load.sh","command_mode":"checked","timeout":3600,"needs":["unpack"],"when":"success"}
]
```

命令在指定目录运行，下一步等待成功退出。长时间构建可设置合适的 `timeout`。生成文件支持明确路径或文件名中的 `*`、`?`，先后两次检查用于识别本步生成或更新的普通文件。传输的 `role` 是接收方，`from_role` 是来源。可以直接填写已知源文件，也可以引用同一来源前一步的文件。把收到的文件传给目标命令时将引用写成独立参数。默认保护同名文件；只有用户明确需要替换才设置 `overwrite: true`。

## 使用已保存的工作流

- 用户要求归类时，用 `workflow list --query 名称` 找工作流编号，用 `workflow group list` 找分组编号及分组修订号。用 `workflow group create NAME --workflow FLOW_ID --revision N --request-id REQUEST` 新建并移入，或用 `workflow group move FLOW_ID --to GROUP_ID --revision N --request-id REQUEST` 移到已有分组。移出时使用 `--ungrouped`。可用 `workflow group rename` 或 `workflow group dissolve` 修改分组，解散会把组内工作流移回未分组。每次变更使用新的请求编号，丢回执时用相同参数及原编号重试。
- 用户要查看或接手既有运行时，先 `workflow status RUN_ID`。只有流程名时用 `workflow runs --id FLOW_ID` 找到原运行。
- 导入同事的文件时，先 `workflow import FILE` 读取步骤、脚本全文和缺失依赖。核对与需求一致后用 `workflow import FILE --apply --sha256 DIGEST --request-id REQUEST`。新副本的设备和目录均从接收方本机选取。
- 用户明确要求保存默认位置时，用 `workflow bind FLOW_ID --revision N --binding project=/absolute/path --binding device=ALIAS` 绑定已声明的角色，并核对新修订号。设备别名对应的身份有变动时，先用 `target environment ALIAS` 核对目标，再用 `--expected-generation device=GENERATION` 绑定。需要本地脚本或构建工具时核对项目依赖。
- 用户说「这次部署到另一台设备」「这次换个接收目录」时，用 `workflow run-config FLOW_ID --revision N --binding ROLE=ALIAS` 读取本次配置。用 `--path STEP.FIELD=PATH` 提供指定路径。用定义的角色和步骤编号，按结果的 `missing_roles` 和 `missing_paths` 集中取得尚缺的信息。收到已经明确的设备和路径就直接填入。命令或脚本使用传输步骤的输出时，收到的文件路径会随这次传输结果更新。
- 临时运行时，`workflow preflight` 和 `workflow run` 带相同的 `--binding`、`--path`，启动时加 `--review-token`（从预检结果读取）及本次唯一 `--request-id`。这些参数只作用于该次运行。用户只说运行已有工作流时，先使用默认配置。
- 先用 `workflow preflight FLOW_ID --revision N` 核对实际执行位置、传输两端及路径。在执行授权范围内，用 `workflow run FLOW_ID --revision N --request-id REQUEST` 开始一次运行。保存请求编号，丢回执后使用 `workflow request-get FLOW_ID --request-id REQUEST`，后续用 `workflow status RUN_ID --wait` 查询。不得因超时另起一次部署。
- 生成多个文件时，读取等待步骤的 `candidates`。按用户指定的文件选择；无法判定时让用户选择。使用 `workflow select-file RUN_ID STEP_ID --path PATH --expected-request-id STEP_REQUEST_ID`，编号取自原步骤的 `resource.request_id`。选择丢回执时读取原运行。传输收据或执行结果未知时按原资源编号核对。
- 等待人工确认时，报告步骤名和输出。取得对应确认后才使用 `workflow approve RUN_ID STEP_ID`。已派发操作的结果未知时，根据步骤中的原操作、会话、作业编号查证，避免重放。
- 若等待步骤含 `conflict`，向用户报告源文件、目标位置、两边的字节数及可选决定。取得对这一个目标的明确授权后，用 `workflow resolve-conflict RUN_ID STEP_ID --expected-request-id STEP_REQUEST_ID --conflict-id CONFLICT_ID --decision overwrite` 仅覆盖这一次并继续。选择保留原文件时将决定写为 `keep`，结束原运行。两个编号分别取当前步骤的 `resource.request_id` 和 `conflict.id`。结果丢失时先用 `workflow status RUN_ID` 查询同一次运行。若目标文件变化并出现新的冲突编号，向用户展示新文件并重新确认。
- 运行失败时，从 `workflow status RUN_ID` 的 `steps[].diagnostic` 读取执行位置、工作目录、实际失败命令（有行号时）、退出码、关键报错及原日志引用，再用 `skipped_steps` 说明哪些步骤没有执行。分别核对标准输出和标准错误的截断状态。程序未给出原因时如实报告退出情况。操作日志、作业日志和会话日志按对应资源分页读取，遇到缺口保留未知。
- 原日志引用按 `kind` 读取。普通命令用 `rmg --json operation logs ID --stream stderr --offset 0 --limit 65536`，后台作业用 `rmg --json job logs TARGET ID --stream stderr`，终端用 `rmg --json session read ID --offset 0`。按返回的 `next_offset` 翻页。上传或下载用 `rmg --json operation get ID` 核对原传输记录。
- 顺序流程明确失败后查看 `retryable_step`，核实本步已有副作用。得到用户对此次再次执行的授权后，使用 `workflow retry RUN_ID STEP_ID --expected-request-id FAILED_REQUEST_ID` 接续，编号取自该字段。本步从头执行，之前成功的步骤保留。若 `revision_changed` 为真，原运行仍对应旧定义。读取和预检当前修订，列出重新执行的步骤，获得新运行授权后另取请求编号。已派发而结果待确认时只查原资源。
- 导出使用 `workflow export FLOW_ID --revision N --output FILE`。仅在确实要随包分享时逐个添加 `--script 相对路径`。分享前核对命令与脚本中的内容。

项目已配置上板验证时，优先用 [verify run](boards.md)。`workflow recent` 查找可复用的成功操作组。经用户明确确认后，`workflow delete ID --revision N --request-id RID` 删除选定工作流及本机绑定，保留历史运行。
