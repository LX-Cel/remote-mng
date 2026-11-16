# 使用、分享和接续工作流

先用本 Skill 的绑定包装脚本运行 `--json workflow list`，按名称找到 ID，再用 `--json workflow get ID` 读取步骤、脚本依赖、当前修订号与本机绑定。每个 CLI 示例均通过 SKILL.md 指定的包装脚本执行。控制台和 Agent 使用同一管理器时共用定义与运行记录。

- 用户要查看或接手既有运行时，先 `workflow status RUN_ID`。只有流程名时用 `workflow runs --id FLOW_ID` 找到原运行。
- 导入同事的文件时，先 `workflow import FILE` 读取步骤、脚本全文和缺失依赖。核对与需求一致后用 `workflow import FILE --apply --sha256 DIGEST --request-id REQUEST`。新副本的设备和目录均从接收方本机选取。
- 用 `workflow bind FLOW_ID --revision N --binding project=/absolute/path --binding device=ALIAS` 绑定实际声明的角色，并核对返回的新修订号。设备别名对应的身份有变动时，先用 `target environment ALIAS` 核对目标，再用 `--expected-generation device=GENERATION` 明确绑定该设备。需要本地脚本或构建工具时核对绑定项目能提供这些依赖。
- 在执行授权范围内，用 `workflow run FLOW_ID --revision N --request-id REQUEST` 开始一次运行。保存请求编号，丢回执后使用 `workflow request-get FLOW_ID --request-id REQUEST`，后续用 `workflow status RUN_ID --wait` 查询。不得因超时另起一次部署。
- 等待人工确认时，报告步骤名和输出。取得对应确认后才使用 `workflow approve RUN_ID STEP_ID`。已派发操作的结果未知时，根据步骤中的原操作、会话、作业编号查证，避免重放。
- 导出使用 `workflow export FLOW_ID --revision N --output FILE`。仅在确实要随包分享时逐个添加 `--script 相对路径`。分享前核对命令与脚本中的内容。
