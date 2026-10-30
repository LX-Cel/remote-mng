# 精简 Linux 与 openUBMC 的 Helper

Helper 需要真正的 Linux Shell 执行入口。SSH 或 Telnet 登录成功，不代表可以执行 Shell 脚本。openUBMC 的具体固件、账号权限、BusyBox 裁剪选项和存储分区可能不同；不能仅凭系统名称判断支持。

## 在控制台配置

1. 在设备卡片点击 **兼容与存储设置**，确认连接使用的是已授权的 Linux Shell。
2. 默认目录为 `~/.local/share/remote-mng`。如果设备没有有效主目录或主目录只读，填写当前账号有权写入的专用绝对路径。工具不会修改根文件系统权限，也不会自动换到临时目录。
3. 保存配置后，点击 **安装 / 更新**。安装前检查入口和依赖能力，再验证正式脚本；安装完成后，控制台重新读取状态和存储。
4. 需要在设备重启后保留任务记录时，确认所选文件系统的生命周期。更换目录不会迁移旧任务，查询旧记录需要使用原保存目录。

仅更换 `shell` 设置不能把受限终端变成 Linux Shell。若登录后只能执行 `ipmcget`、`ipmcset` 等命令，应继续使用交互终端能力，并请设备管理员提供已授权的 Shell 入口；不要向受限终端反复粘贴安装脚本。

## 自动适配范围

- 优先使用已有系统命令；缺少 PATH 中的命令入口时，检查已存在的 BusyBox 及所需 applet。包括 openUBMC 调试环境可能使用的 `/opt/debug/busybox`。
- 运行时兼容不安装系统软件、不覆盖 `/bin/busybox`、不创建系统 applet 链接、不永久修改 PATH，也不自动提升权限。
- 存储读取兼容精简 `df` 参数和设备名折行，并保留命令的失败状态。无法确定容量时不会把未知值作为可用空间放行。
- 安装探测包含实际使用的命令功能；缺少功能时返回具体错误。`setsid`、Linux 进程身份、FIFO 和日志读写能力依然是必要条件。
- 为避免累计日志游标溢出，运行 Shell 需支持 64 位整数运算；判断的是 Shell 编译能力，不按 CPU 架构拒绝 32 位设备。
- 普通终端、文件传输与 Helper 是独立能力。Helper 不可用时，仍可使用设备本身支持且配置正确的终端或独立 SSH 文件通道。

不会将文件名 `busybox_x` 自动视为标准 BusyBox；你使用的测试前台入口可能是另一个程序。

## 存储与“持久”的边界

| 保存位置 | 需要注意 |
| --- | --- |
| 用户主目录 | 先确认目录存在、可写，以及所在文件系统是否持久 |
| `/tmp`、`/run`、`/dev/shm` 等 | 可能在重启或清理时丢失；不能承诺跨重启保留 |
| openUBMC `/opt/bmc/pram` | 官方机制区分复位保留与掉电保留；不能当作永久存储 |
| 设备提供的持久分区 | 按固件及管理员要求选用，检查权限、空间和闪存写入限制 |

“断线后可查询”不代表“断电后任务继续运行”。持久目录可以保留已有状态和日志，设备重启后的未完成作业通常需要按 `unknown` 核查。所有目录都可能受配额、其他程序写入和管理员清理影响。

## Agent 和 MCP

CLI、Skill、MCP 和控制台使用同一套 Helper 实现。Agent 先运行 `rmg target inspect TARGET`，需要时安装，再检查 `rmg helper health TARGET`。报告当前入口、缺少的能力和目录问题；不能用重复提交任务探测是否恢复，更不能自动切换目录后声称旧任务消失或已结束。

## 验证范围与官方资料

本版用真实 BusyBox 和隔离的精简环境验证通用兼容路径，不是 openUBMC 固件仿真。具体 openUBMC 版本和设备仍需实机验收，见 [v0.10.4 验证记录](validation-embedded-helper-v0104-20261030.md)。

- [openUBMC CLI 组件：受限 CLP](https://www.openubmc.cn/docs/zh/latest/feature_dev/component_interface_spec/cli.html)
- [openUBMC 调试工具安装指导](https://discuss.openubmc.cn/t/topic/415)：参考官方作者正文，BusyBox 默认调试路径为 `/opt/debug/busybox`。
- [openUBMC 持久化机制](https://www.openubmc.cn/docs/zh/latest/feature_dev/feature_dev/data_persistence/persistence_mechanisms_introduction.html)
