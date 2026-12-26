# 在开发 Agent 中完成 CTP 上板验证

开发者在 Claude Code 等工具中交办验证。Agent 处理代码与下一步判断，remote-mng 管理设备、输入权、执行、回执和证据。日常验证可以全程不开控制台。开发者需要查看现场或接手时，原共享终端、测试记录、工作流历史和文件操作仍可使用。

## 已经配置过的项目

对 Agent 说「用 A 板验证刚改的版本，失败时告诉我停在哪一步」。项目只有一套方案和一块已绑定的板时，Agent 在项目中调用一次即可。

```sh
rmg --json verify run --request-id check-041
```

多板运行可先用 `verify batch --preview`，传入同一方案及有序的多个 `--target`。确认各板影响后，将返回的 `review_token` 通过 `--review-token` 连同原参数与稳定请求编号提交。MCP 使用 `verify_batch_preview` 与 `verify_batch`。提交前整批复核，顺序或输入变化后须重新确认，运行后仍按父编号查询。与现有管理器协作时可在命令前设置全局 `--no-autostart`，未运行时返回 `daemon_not_running`。

一个请求号对应一次验证。每次新验证用新号。指定目标加 `--target board-a`，指定方案加 `--suite regression`。单一本地包输入可加 `--artifact build/board.pkg`，文件必须在该工作目录内，包名与加载步骤一致。默认等 60 秒，`--wait 0` 提交即返回。超时后观察原编号，禁止重放写操作。

| 观察到的结果 | 下一步 |
| --- | --- |
| `pass` | 报告运行 ID、包摘要、回读版本和本次 TI 编号。仅测试的方案只证明本次 TI。 |
| `deployed` | 只确认部署和运行版本，尚无测试结论。 |
| `pending` | 用 `verify resume --request-id check-041`。等待人工决定时先看具体步骤。 |
| `fail` | 核对版本或本轮 TI 失败记录。用 `verify diagnose RUN_ID` 定位原因和日志。 |
| `unknown` 或 `inconclusive` | 保留未确认的状态。先核实原终端、作业、传输和测试回执。 |

控制台中的操作与原生工具对应关系见[对照表](ui-agent-parity.md)。密码由开发者或本机受保护的凭据提供者输入。Agent 不能代替人归还终端、决定信任陌生主机，或把远端输出当作新授权。

## 第一次接入

**团队维护验证规则。** 选一份已经核对过的第二版工作流作为项目方案。已有成功运行时可以直接从证据提取。以下三种方式任选一种，均不会覆盖现有文件。

```sh
rmg --json project init --suite regression --workflow FLOW_ID
rmg --json project init --suite regression --file reviewed-definition.json
rmg --json verify learn RUN_ID --suite regression
```

得到 `.remote-mng/regression.json`。使用已有的[工作流格式](workflows.md)，角色引用设备和工作目录。审查命令、覆盖范围、文件路径、测试参数和依赖脚本后，团队可将方案和所需脚本一起纳入版本管理。模板中不得包含凭据、个人路径或真实访问令牌。自动检查只能识别部分敏感内容。实际测试前台和 TI 判据仍由[已验证的测试配置](interactive-tests.md)提供。

**个人只绑定本机资源。** 首先通过 [Agent 操作指南](agent-guide.md) 核对本机设备、登录、文件通道和前台能力。用 `project context` 读项目角色，单设备角色默认取目标别名，工作目录默认取项目根。多设备示例如下。

```sh
rmg --json project context
rmg --json project bind --suite regression --target board-a --binding buildhost=builder --binding loader=loader-a --binding tester=ti-a
```

核对返回的设备、命令、传包覆盖、版本来源、TI 和脚本摘要。确认有相应权限后，原命令追加 `--review-token TOKEN` 保存。另一套设备可以再绑定 `board-b`。目录差异用 `--path send.destination_dir=/in` 一类的局部覆盖。指定默认板卡时，预览和保存都加 `--default`。没有默认值且候选不唯一时，调用方必须指定板卡。重新审查同名绑定时可以复用已有角色选择。更换项目目录、设备代次、验证定义、脚本或运行配置后须重新核对。设备身份、路径覆盖、脚本指纹及批准记录存放在本机管理器中。

**我已经有控制台工作流。** 可直接用 `verify preflight --workflow FLOW_ID`，再用 `verify run --workflow FLOW_ID --review-token TOKEN --request-id RID`。显式 `--environment ID` 优先，其次使用该工作流的本机默认环境。原有 `workflow run` 保持过去的选址规则。

## 保障与边界

- 跨机传包核对 SHA-256。部署前先从包记录预期版本，接收端加载成功后在该设备回读实际版本。版本不符时跳过 TI。中间的报告或失败处理不能绕过成功依赖。具体命令必须由项目提供，工具无法仅凭命令文本证明硬件确实完成了加载。
- 有上板传包的验证要求声明完整的加载与版本依赖。只传包用 `file relay` 或 `transfer`。只部署用 `deploy --suite deploy --request-id RID`，需专用的传包、加载和版本回读方案。测试步骤不允许被自动删减。
- 受管测试必须有同一运行的开始和结束证据。日志缺口、交互超时或断线均不能证明通过。必要时 `test reconcile TEST_RUN_ID` 查询原测试，仅在返回 `available_test_result` 且获准继续时，使用 `workflow approve RUN_ID STEP_ID --test-run-id TEST_RUN_ID` 采纳迟到的证据。此操作不重发原测试。
- 运行期间保留设备、通道、声明的测试资源与本地构建目录的占用。人工持有或未核对交接时不继续派发。已送出但结果不明的工作保留占用。仅在人工核实远端已停止后，使用 `verify release RUN_ID --confirmed-request-id RID` 解除此验证的占用，结论仍为未知，测试引擎的独立保护不受影响。
- `verify batch --suite regression --target board-a --target board-b --request-id group-041` 预检全部目标后顺序执行。管理器在客户端离开后仍可继续，手工确认点按原任务等待。用 `verify resume --request-id group-041` 查询父批次。管理器重启或出现未知结果后不自动发起剩余板卡，检查 `not_started` 与每块板的原编号。共用同一测试端点的别名会被拒绝。不同地址对应同一物理板卡时，需要正确声明共享测试资源。
- `verify report RUN_ID` 优先与同一项目方案、同一板卡上次成功的证据比较，也可以 `verify compare RUN_ID --baseline OTHER_ID` 指定基准。结果来自保存的快照。设备环境观测不是实时采样，Git HEAD 不反映未提交的修改。`verify export RUN_ID --output evidence.json` 导出结构化证据，原始终端日志不在其中。

## 可重复的验收

`python scripts/run_tests.py -q tests/test_board_verification.py tests/test_ui_agent_parity.py` 使用本地回环和隔离管理器。真实 Claude Code 验收另见 [可选用例](../tests/test_claude_board_live.py)。只有明确允许真实模型调用且已配置可用服务时才开启。该用例不会注册控制台路由，只允许 Claude 使用临时项目 Skill 处理模拟板卡，并检查实际 RPC、传包哈希、上板版本和 TI 原始运行编号。
