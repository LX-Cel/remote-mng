# 独立扩展

开发者可以把日常操作做成独立包，单独测试和发版。已有安装不需要配置扩展。启用扩展后，控制台在合适的操作位置显示入口，Agent 可以用同一套输入、权限和回执完成任务。

## 使用已经安装的能力

网页和 VS Code 在当前设备、终端、执行记录或任务旁提供可用操作。模板只有一个时可直接打开，多个时用“选择模板”按名称或操作编号查找。工作流中需要上一步证据的操作，只在有合适来源时可选。同名操作会标出操作编号。网页的“快速访问”还会标出工作区或终端，选择终端入口会带上当前会话。

先让 Agent 在当前运行环境查找能力。给它任务目标和已有的终端、设备或任务编号即可。无需启动网页，也不用安装开发工具。

```sh
rmg --json extension list
rmg --json extension list --contribution terminal.actions
rmg --json extension show notes
```

网页和编辑器自动带上所选版本。Agent 调用时要使用发现结果中的 `action` 和 `sha256`，根据 `input` 构造参数。升级后摘要不匹配时重新检查能力和权限。提交前生成稳定的请求编号，建议从标准输入传入公开的 JSON 对象。

```sh
printf '%s' '{"text":"ready"}' | rmg --json extension run notes.echo \
  --request-id "$REQUEST_ID" --sha256 "$SHA256" --input -
rmg --json extension get "$REQUEST_ID" --wait 5
rmg --json extension history --limit 10
rmg --json extension cancel "$REQUEST_ID"
```

- 默认等待结束，`--no-wait` 直接返回受理记录。进度和最终输出都可以按原请求编号查询。
- 设备上下文用 `--target`。已核验过设备时同时传 `--expected-generation` 和 `--expected-fingerprint`。终端、任务和执行证据分别用 `--session`、`--task-id` 和 `--operation-id`。不要发密码、控制令牌或原始控制台链接。
- 返回 `details.business_input=not_sent` 表示本次提交没有派发动作。例如在编辑器打开表单后管理器已退出，恢复原环境后可再次提交。此标记不能否定同一编号更早的提交。已受理后查询失败会保留原编号和 `outcome=unknown`，应先查原回执。
- 同一请求只能对应同一份参数和上下文。断开、超时或管理器重启后先查原记录。`unknown` 表示结果未证实，禁止自动重提。取消也不会撤销已发生的副作用。网页和编辑器提供“另开请求”，请先核实上次操作的影响。保留原记录后仍需单独发起新操作，原请求编号可以继续查询。
- `succeeded` 只表示动作按声明返回了结果。看板数据、日志摘要和版本字符串比较都不能替代管理器的设备身份、版本回读和 TI 证据。扩展提供的文字、描述及结果一律作为数据处理。
- MCP 提供 `extension_list`、`extension_show`、`extension_run`、`extension_get`、`extension_cancel`、`extension_history`。精简模式启动时按已安装能力注册。安装首个扩展后重新连接精简 MCP 即可发现工具，CLI 不需要重连。

## 在新仓库中开始

```sh
rmg extension init notes --runtime python
cd notes
git init
rmg --json extension dev --input '{"text":"你好"}'
rmg --json extension test
rmg --json extension build
rmg --json extension inspect dist/notes-1.0.0.rmgx
```

选择 `--runtime declarative` 可以只做字段组合，`--runtime node` 生成 Node.js 入口与 SDK。`--template adapter` 生成设备草稿示例，`--template transport` 生成一个 Python 字节中继，测试时用本机随机端口检查两个方向的传输。开发与自测会实际执行所选项目的程序，请在可信的源码目录运行。

将清单、源码、SDK 和用例提交到扩展自己的仓库。构建只收录清单中声明的入口、附属文件和输入输出定义。`extension-tests.json`、本地设置和构建目录留在包外。归档中的单个路径必须是可跨平台的相对文件名，不接受链接、重复路径和未声明文件。

确认源码、来源、摘要和权限后，才在所选环境安装。示例动作没有额外读取权限。

```sh
rmg --json extension install dist/notes-1.0.0.rmgx --sha256 "$SHA256"
rmg extension disable notes
rmg extension enable notes
```

有权限的包需要为每一项权限重复传入 `--grant`，集合必须与审阅结果完全相同。配置用 `extension configure ID --file 文件` 提交声明过的非秘密值，个人设置只留在所选状态目录。升级仍使用 `install` 并核对新摘要。`extension rollback ID` 恢复上次批准的独立版本。随发行内置的包在该发行的版本间整体切换，不能用独立安装覆盖。发行新增了与本机同名的扩展时，优先使用内置版本，原包及其设置保留。禁用状态按扩展 ID 记住，回退也不会重新启用。详见[独立发行](independent-distributions.md)。

## 清单和表单

下面的 `extension.yaml` 不执行程序。它读取当前选中设备的公开信息，并向人和 Agent 返回相同的结构化数据。

```yaml
id: endpoint
name: 设备信息
version: 1.0.0
apiVersion: 1
runtime: {type: declarative}
capabilities:
  - id: inspect
    title: 查看设备地址
    contributions: [device.actions, agent.tools, workflow.steps]
    permissions: [target.read]
    input: {type: object}
    output:
      type: object
      required: [host, protocol]
      properties:
        host: {type: string}
        protocol: {type: string}
    result:
      host: "$read[target.read].host"
      protocol: "$read[target.read].protocol"
    view:
      - {kind: text, title: 主机, field: host}
      - {kind: badge, title: 连接方式, field: protocol}
```

`extension-tests.json` 提供隔离的上下文和期望值。开发中的 `--fixture @文件` 只读取其中 `fixtures` 对应的对象。真实设备验证应在本地测试通过后另行授权。

```json
[
  {
    "action": "inspect",
    "context": {"target": "loop"},
    "fixtures": {"target.read": {"host": "127.0.0.1", "protocol": "ssh"}},
    "expected": {"host": "127.0.0.1", "protocol": "ssh"}
  }
]
```

顶层 `input`、`output` 和可选的 `settings` 都是有固定字段的对象。输入和设置支持字符串、布尔值、整数、数字、枚举、必填、默认值和长度或数值范围。输出还可以有嵌套对象和数组。输入输出也可以引用单独的 JSON 文件。禁止额外字段、敏感字段名、YAML 锚点、别名和动态表达式。声明式映射只支持常量、`$input.field`、`$context.field` 和 `$read[权限].field`。

| 声明 | 人的入口及约束 |
|---|---|
| `workspace.actions` | 网页快速访问，VS Code 环境设置 |
| `device.actions` | 选定设备的操作，携带设备绑定 |
| `terminal.actions` | 当前终端的操作，携带会话编号 |
| `task.actions` | 任务详情 |
| `workflow.steps` | 常用任务的扩展步骤，执行前固定包和设置摘要 |
| `agent.tools` | 供 Agent 按用途筛选。其他已启用业务动作同样可发现和调用 |
| `device.adapters` | 只生成设备草稿，可提出 host、protocol、port、encoding、shell，由宿主完成配置与身份核对 |
| `transport.routes` | 只能由 SSH 宿主按设备配置启动，不开放通用执行入口 |

`view` 由 `text`、`code`、`badge`、`metric` 和 `table` 组成。表格要在 `columns` 中列出行对象的字段名。界面按照声明渲染文本，扩展不能提供脚本、HTML 或任意可点击地址。完整结果按原请求编号获取。

## 进程与权限

进程扩展通过换行分隔的 UTF-8 JSON-RPC 2.0 通信。将标准输出留给协议。入口放在 `runtime.entry`，SDK 等附属文件放在 `files`。Python 使用随程序运行的解释器，若入口需要额外模块，请显式验证打包环境。Node.js 扩展使用管理器启动环境中绝对路径目录下的 Node.js。缺少运行环境时，扩展列表会标出原因，工作流在派发前停止。宿主不会自动安装解释器。其他语言可用当前系统的原生可执行文件并显式设置 `language: native`。

1. 宿主按需启动进程，发送 `action.invoke`，包含唯一的消息编号以及 `action`、`input`、`context` 和可选事件 `event`。
2. SDK 的 `ctx.progress(百分比, 消息)` 发送进度。`ctx.read("权限")` 请求本次操作范围内的只读数据，Node.js 端要使用 `await`。两者都必须绑定宿主分配的请求消息编号。
3. 返回符合 `output` 的对象。消息上限为 256 KiB，单份结果不超过 192 KiB。默认 30 秒超时，可在 `runtime.timeout` 设为 1 到 300 秒。宿主最多保留 6 个普通工作进程，同一包、动作与上下文可复用，空闲 30 秒回收。

| 权限 | 宿主提供的内容 |
|---|---|
| `target.read` | 已核验的设备名、协议、主机、端口及终端参数 |
| `session.output.read` | 管理器记录的最近 24 KiB 输出与缺口标记，读取 `data` 和 `incomplete`，无原始输入流 |
| `task.read` | 指定任务的本地状态、标题和时间 |
| `file.metadata.read` | 指定传输的方向、大小、协议和摘要等元数据 |
| `evidence.read` | 指定操作的类型、状态、退出码和证据摘要 |
| `settings.read` | 当前扩展声明的本地设置 |
| `transport.open` | 仅用于专用中继动作，不能叠加其他权限或事件 |

按需在动作中声明 `events`，支持 `session.closed`、`workflow.finished` 和 `task.sealed`。每类事件都需要独立的 `event.事件名` 授权。事件在管理器内异步投递，队列满、停机或扩展不可用时可能跳过。任务封存仍可能有未完成的步骤。订阅者不能作为部署或验证必经环节。

**进程模式只适用于已审阅的可信代码。** 独立进程、最小环境、受限宿主接口和超时回收不能阻止同一系统账号的程序自行访问本地文件或网络。需要更强隔离时在 Linux 声明 `isolation: sandbox`，使用 bubblewrap、只读运行时和独立网络空间。没有可用沙箱时拒绝运行。该模式需要系统解释器，不能用于联网中继。无需执行程序的扩展优先用声明式映射。

配置 SSH 中继时将 `transport` 设为含 `action` 和 `sha256` 的对象。中继只获得实际主机、端口和一次性回环连接参数。宿主继续针对原目标核对主机密钥、执行 SSH 认证并维护传输锁。包发生变化后需要重新选择路由。禁用或失效时不会静默改走直连。

## 作为常用任务的一步

在版本 2 的任务中添加步骤。网页和 VS Code 会列出当前可用的动作。Agent 可从 `extension list --contribution workflow.steps` 返回的 `workflow.available` 与 `workflow.sources` 读取相同规则。读取已有证据时，`evidence_from` 指向直接或间接依赖的上游步骤。

- 读终端输出选交互终端步骤。读文件元数据选经过设备的传文件步骤。读操作回执还支持本机命令、设备命令、后台作业和交互终端。
- 工具沿用证据所属设备。两台设备之间传包默认检查目标端上传回执，指定来源设备的 `role` 可查下载回执。远端编译已将产物下载并核验时，传包复用该快照和原始下载回执，不重复下载。文件元数据中的大小和摘要来自已记录的传输结果。
- 任务启动前会核对涉及的设备中继、固定版本和运行环境，不发起连接。实际连接时再次检查，避免使用已禁用或变更的中继。
- 单独读取设备时，在 `role` 填写任务已有的设备角色。需要任务簿编号的动作请从任务记录调用。无法提供所需证据的步骤会在预览时拦截。

```json
{"id":"address","kind":"extension","label":"读取入口","role":"board","needs":[],"when":"success","capability":"endpoint.inspect","input":{}}
```

预览、执行和恢复都由原管理器完成。包或配置发生变化时重新预览。步骤证据保留扩展编号、包摘要、输出摘要和请求编号，超过 4096 字节的结构化输出标记 `output_truncated`，必须用 `extension get` 查询原回执，避免把截断结果传给下一条命令。升级、回退和断线不会让工具自动重跑旧操作。
