# 架构治理

基线为 `v0.26.7`（`a9ce1a6`）。业务词汇见 [CONTEXT.md](../CONTEXT.md)，会话、作业、日志与断线恢复的行为约定见 [architecture.md](architecture.md)。本页跟踪代码责任、治理决策与未完成工作。

## 依赖与责任

`python scripts/architecture_graph.py` 汇总 Python 运行时包的显式源码导入，`--dot` 输出完整有向图，`--json` 输出所有模块的邻接表。统计包括函数内导入。通过 `manager` 持有的运行期依赖、脚本装载顺序和存储层跨表读取见下表。

```mermaid
flowchart LR
    Agent["Claude / CLI / MCP"] --> RPC["本机 RPC"]
    Browser["浏览器控制台"] --> HTTP["本机控制台 HTTP"]
    RPC --> Manager["Manager 应用调度"]
    HTTP --> Manager
    Manager --> Session["会话与共享终端"]
    Manager --> Workflow["工作流定义与运行"]
    Manager --> Testing["交互测试"]
    Manager --> Target["设备配置与身份"]
    Manager --> Job["受管作业"]
    Session --> Transport["SSH / Telnet / SFTP"]
    Workflow --> Transport
    Testing --> Transport
    Job --> Transport
    Session --> Local["本地记录与输出"]
    Workflow --> Local
    Testing --> Local
    Target --> Local
    Job --> Helper["远端 Helper 及运行记录"]
    Distribution["发行、安装与更新"] --> Runtime["已安装运行时及控制台资产"]
    Runtime --> RPC
```

| 范围 | 权威模块或入口 | 依赖与调用规则 |
| --- | --- | --- |
| 入口与身份 | `cli`、`client`、`mcp_server`、`daemon`、`session_identity` | daemon 认证和转发，Manager 调度。请求来源和调用者身份由 `session_identity` 提供，显示身份与终端控制令牌分别管理。 |
| 控制台 | `app.js`、`console.js`、各视图脚本、`dashboard`、`console_http` | `app.js` 提供 API 客户端和概览，`console.js` 持有已选页面和导航版本，视图各自持有筛选及草稿。HTTP 请求解析和安全响应有共同入口，通用敏感字段过滤归 `redact`。 |
| 控制台组件与交互 | `index.html`、`style.css`、`console-views.css`、`work-views`、设备/工作流专用样式 | HTML 组织区域与加载顺序，视图 CSS 细化布局。键盘、终端滚动和选择状态由各视图控制。样式级联的历史叠加见任务池。 |
| 设备与连接 | `config.Target`、`target_lifecycle`、`connection_routes`、`transports`、`credentials` | 设备别名可重用，代际身份和完整配置指纹分别校验。入口模型校验跳板与代理配置，交互登录协议由路由模块验证，已登记凭据统一经凭据模块解析。 |
| 终端 | `core.Session`、`session_shell`、`session_collaboration`、`shared_terminal`、`direct-terminal.js` | 会话保有 PTY 和控制权，Shell 协议记录退出证据，共享终端处理定位与显式交接。浏览器渲染 xterm 并提交输入请求。 |
| 持久任务与日志 | `store`、`request_journal`、`start_requests`、`taskbook`、`activity` | Store 管理通用记录、日志偏移与淘汰。请求按类型及原 ID 恢复，任务保留步骤证据，活动查询聚合各类型的公开投影。 |
| 受管作业 | `jobs`、`helper_storage`、`assets/job-helper-v1.sh` 等 | 远端 Helper 拥有运行、结果和日志。管理器持有原始目标绑定和本地引用。 |
| 诊断与观测 | `diagnostics`、`inspection_runs`、`monitoring`、`monitor_evidence`、`target_environment` | 探测负责阶段和计时，运行记录负责保存与恢复。独立监测连接保留观测来源、时间和代际。 |
| 工作流 | `workflows`、`workflow_definition`、`workflow_library`、`workflow_runner`、`workflow_execution` | `Workflows` 提供公开动作和生命周期接口。定义、绑定、运行快照、步进与重试分别由专属模块管理。 |
| 交互测试 | `testing`、`testing_models`、`testing_evidence` | 测试引擎排队并锁定实际资源，证据规则判定结果。测试表记录权威历史，`records` 保留旧版本访问用的兼容投影。 |
| 发行与安装 | `release_assets`、`releases`、`distribution`、`runtime`、`package_resources`、`updates` | 资产名有统一来源，构建和运行时核对资源清单。独立离线安装器核验包，更新 worker 管理进程与收尾回执。 |
| 开发验收 | `pyproject.toml`、`uv.lock`、`tests`、`scripts/smoke_*.py` 和 `scripts/smoke_*.cjs`、`.github/workflows` | 普通 CI 运行 Ruff、pytest、包构建和 Chromium。最终标签检查冻结包、离线安装、前一版升级、回退及发行资产。 |

## 状态所有权

| 状态 | 权威写入 | 下游读取及边界 |
| --- | --- | --- |
| 配置、设备分组与凭据 | `Config`/管理事务写 `config.json`，`DeviceGroups` 持有分组表，`CredentialVault` 管理内存及加密凭据 | 浏览器仅显示经审查投影。终端与文件通道按实际账号验证。 |
| 设备代际与正在连接的操作 | `TargetLifecycle` 写 `target_generations`，以进程内登记跟踪操作与任务 | 开启/删除设备及更新关停依此核对。历史记录保留原绑定。 |
| 终端和直接输入 | `Session` 控制令牌、Shell 协议，`SessionCollaboration` 写终端事件与输入回执 | 关停会丢失活 PTY，日志和回执证据保留。浏览器的焦点、尺寸和滚动状态仅属本页。 |
| 通用操作与任务 | `Store` 写 `records`/本地日志，`request_journal` 写启动去重，`TaskBook` 写任务与步骤 | 活动检索与控制台展示同一份原记录。短时客户端退出后仍以原 ID 查证。 |
| 远端进程 | 受管作业目录的请求摘要、进程身份、退出与截断证据 | 本地作业引用保留目标身份与最近观测，状态未知时查原作业。 |
| 测试 | `testing_runs`、`testing_events`、`testing_claims` 由测试引擎写入 | 历史投影与日志归属原运行，观察失败和测试结论分别记录。 |
| 工作流 | 工作流库与库请求表由 `WorkflowLibrary` 写入，`WorkflowRunner` 记录每次运行与步进 | 设备绑定和项目目录本地保存，导出的定义按规则选择附带脚本。 |
| 安装与更新 | 安装标记、运行时所有权记录、更新回执 | 源码环境、冻结安装和离线安装器拥有不同信任边界。版本切换校验本地记录及发行资产证据。 |

## 决策与验收记录

| 决策 | 考虑过的方案与选择 | 当前验收 |
| --- | --- | --- |
| 设备身份与操作登记回到设备生命周期 | 比较独立身份模块、保留管理模块和移动到实际所有者。只有设备生命周期使用代际身份，保留原散列并把双登记表并成一份。 | 身份迁移 88 项通过，包含基线持久散列。操作登记迁移 274 项通过、1 项跳过，包含直接调用及 RPC 遇到关停的清理。 |
| 诊断自身负责阶段和计时 | 比较保留记录层工具、提炼只有两处调用的独立模块和归属诊断。计时与探测结果协同，持久记录层调用该接口。 | 63 项通过、1 项跳过。两处测试时钟替换迁至探测模块。 |
| 工作流动作规格集中在 `workflows` | 比较各入口继续登记、全局方法注册器和扩充原动作表。采用领域动作表，分别表达一般读取和更新中允许的读取。启动与关停经既有工作流服务。 | 动作策略 95 项通过、3 项跳过。生命周期 29 项通过、1 项跳过。校验 MCP 提示、审计和关停回执。 |
| 控制台 HTTP 共用边界 | 比较继续从路由文件互导、把安装器合成一处、迁入独立边界。选择移动共有解析与响应，保留设备投影、更新 JSON 兼容语义及终端 CSP。 | HTTP 迁移 330 项通过、1 项因 Windows 符号链接权限跳过。剥离观察记录过滤后 228 项通过、1 项跳过。 |
| 控制台导航共享页面版本 | 比较事件驱动的重复缓存、全局状态库与现有控制台导航的只读状态。采用第三种，保留同页重选及跨页版本差异。 | 165 项前端测试和 Windows Chromium 5 套用例通过。 |
| 发行资产名和资源清单集中 | 比较各脚本保留模板、部署环境强制安装产品、复用源码中的轻依赖模块。选择轻依赖模块，独立离线校验与既有 wire 文件名仍由发行契约测试验证。 | 命名 262 项通过、1 项跳过。资源 147 项通过，Windows 冻结版全部 50 项资源与源码一致，缺失时拒绝通过检查。 |
| 设备路由模型和凭据解析各归其主 | 比较独立路由配置模型、委托注入和回到现有 `Target`。采用后者，运行时 SSH/Telnet/代理使用同一凭据解析。 | 217 项通过、8 项跳过。回环 HTTP 与 SOCKS 验证环境引用和内存凭据。 |

## 任务池与发布检查

| 状态 | 工作项 | 验收或影响 |
| --- | --- | --- |
| 进行中 | 清理 `command_install` 与 `distribution` 的互导 | 标记、稳定启动器、旧 worker 和离线更新要按原顺序运行。 |
| 进行中 | 清理 `transfer_batch` 与 `transports` 的互导 | 保留目录/文件冲突、断线回执、取消、原子发布及内容校验。 |
| 进行中 | 浏览器日志查询复用 | 保留任务跟随、工作流查询快照、终端命令回显及远端编码。 |
| 待验证 | 统一管理器目录的来源选择 | 实际运行需创建目录并解析真实路径，诊断不能创建目录，更新入口需保留符号链接安全边界。 |
| 待验证 | 核对工作流预检/状态查询偶发写入设备代际 | 配置在管理器外被编辑时当前查询可能顺带登记代际。明确读取与修复分工后，以现有恢复语义为基线。 |
| 待验证 | 浏览器设备绑定与工作流样式的重复规则 | 核对代际/指纹、旧字段缺失和表单脏状态，利用窄屏与 Chromium 证据确定样式归属。 |
| 待验证 | 审计任务、工作流、测试的跨表发现与缓存 | 明确快照及兼容投影，保留 SQLite 事务和回退触发器。 |
| 待确认 | 同设备多个 Agent 是否各自分配默认共享 PTY | 当下一个匹配 PTY 同一时刻有一个输入所有者。调整分配属于产品规则。 |
| 待确认 | 多步测试、工作流和交互终端的重试规则 | 各自持有不同执行证据和输入权限。保留原 ID、未知状态和远端写入界限。 |
| 待完成 | 最终整合、两平台回归及私有 `v0.26.8` | 从最终提交构建并核验发行包，实际安装、升级、回退；验证后再升级本机 WSL 日常安装。 |

基线扫描包含 75 个 Python 模块、314 条显式导入边和四组双向依赖。已消除控制台/Manager、诊断/记录，以及配置/路由间的反向导入。当前保留的循环由 `tests/test_architecture_boundaries.py` 跟踪，新的循环纳入 CI 拦截。该检查只反映源码导入方向，运行时所有权仍通过接口测试、浏览器交互和安装/回退验证审查。
