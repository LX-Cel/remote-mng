# 目标环境与会话工具准备

在设备卡查看管理平台、芯片、操作系统、机器架构和终端入口，以及各项的证据来源。终端工具能否启动取决于当前账号和 Shell。同一台板卡的 Telnet 调试入口、SSH 管理菜单和 SSH 文件通道可有不同能力。

## 检查与选择环境

- `rmg --json target environment TARGET` 只读本地报告。首次可见未知字段。`rmg --json target inspect TARGET` 主动检查已配置的入口，并保存与设备身份、配置绑定的证据。控制台、CLI、MCP 均使用管理器的结果。
- 普通系统 Shell 从发行信息识别 Ubuntu 或 openEuler。BMC 平台与底层系统分别展示。管理 CLI 上的受限命令、芯片型号或单个产品字符串可能被多种产品共用，证据不足时保留未知。
- 对已知的 Hi1712/openUBMC 调试设备，在设备卡选择对应规则。CLI 可从同一次本地报告取出 `target_generation` 和 `target_config_fingerprint`，执行下面的命令。iBMC 管理入口可选 `ibmc-cli`；恢复自动选择使用 `auto`。手动选择保留来源；识别冲突时先核对设备及入口。旧设备未指定时沿用自动规则。

```sh
rmg --json target environment-set TARGET --profile hi1712-openubmc --expected-generation GENERATION --expected-fingerprint FINGERPRINT
```

## 在真正要使用的终端里准备

在控制台打开并控制目标 Shell，或由 Agent 调用 `session open TARGET` 得到 SID 和控制令牌。观察登录结束后的实际入口并确认 POSIX Shell，再启用 `session shell-enable SID --confirm-posix --token TOKEN`。管理菜单和 CTP 前台使用其应用交互方式。终端页可以显式准备工具，其他观察者可读同一回执。

```sh
rmg --json session prepare SID --tools mdbctl,ipmitool --request-id prep-1 --token TOKEN
rmg --json session prepare-get SID prep-1
rmg --json session exec SID "mdbctl help" --prepared-request-id prep-1 --prepared-tool mdbctl --request-id query-1 --token TOKEN
rmg --json session exec-get SID query-1
```

只需要其中一个工具时，`--tools` 填单个名称。准备先检查原 Shell；请求的工具已就绪时直接返回。匹配 Hi1712/openUBMC 规则、确有需要时，在同一个 Shell 单独执行 `. /etc/profile`，最多一次，随后用独立命令复验。页面刷新和回执查询都不执行加载。

| 工具 | 验证证据 | 业务使用 |
| --- | --- | --- |
| mdbctl | 工具名解析成功，`mdbctl help` 正常完成且匹配已知帮助内容。支持通过 profile 定义的别名。 | 一次性查询在同一 SID 执行；需要 `attach` 的工作进入同一个 mdbctl 进程，在其前台继续。 |
| ipmitool | `ipmitool -V` 正常完成并输出可识别的版本。 | 要验证 IPMI 通信，再使用已授权的接口执行相应只读查询。 |

mdbctl 的帮助判据取自 openUBMC 组件文档中的 `Usage: help` 和 `Usage: lsmc`。组件可返回零退出码并打印业务错误。固件输出格式无法辨认时，回执保留实际解析状态并标记启动待确认。[openUBMC 的 mdbctl 帮助与执行示例](https://www.openubmc.cn/docs/zh/latest/feature_dev/component_interface_spec/mdbctl.html)

两个工具各自返回结果。部分可用时 CLI 返回 1，仍可读取 JSON 并使用已验证工具的 `next_action`。响应丢失时先用 `prepare-get` 查询原请求。若回执的 `reason` 为 `observation_timeout`，持权方可用原 SID、原工具列表和原请求 ID 再调 `session prepare`，继续等待已发送的步骤，再完成余下检查。控制台对应“继续原准备”操作。

工具就绪仅适用于当前受控 Shell。控制权转移、终端输入或断线后查看 `current`。业务命令携带准备 ID 和工具名，会在即将发送的时刻复核状态。新的独立通道重新准备。

受限管理 CLI 只使用适用于目标固件的管理查询。SSH/Telnet 回环可验证命令发送次数、输出与结果恢复，实际 Hi1712/openUBMC、iBMC 固件支持范围按相应机型和账号验收。
