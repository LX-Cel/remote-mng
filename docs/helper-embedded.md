# 精简 Linux 与 openUBMC 的 Helper

Helper 需要真正的 Linux Shell 执行入口。SSH 或 Telnet 登录成功，不代表可以执行 Shell 脚本。openUBMC 的具体固件、账号权限、BusyBox 裁剪选项和存储分区可能不同；不能仅凭系统名称判断支持。

## 在控制台配置

1. 设备卡片的 **后台任务 · Helper** 区域直接点击 **检查可用目录**。检查通过设备的主 SSH/Telnet 连接执行，显示实际账号、UID、主目录和各候选目录的写入结果。
2. 检查会在候选目录或最近存在的父目录创建很小的私有探测文件并清理，不安装 Helper、不保存配置。还可输入设备提供的专用绝对路径进行检查。选择通过检查的目录后，确认安装位置，一次完成配置保存、安装及状态复查。
3. 默认目录 `~/.local/share/remote-mng` 不可写时，候选项包含独立的 `/tmp/remote-mng-<UID>-<随机后缀>`。只有明确选择才使用；重启或清理可能使 Helper 和记录丢失，不承诺持久性。非临时路径也需按实际分区确认保存期限。
4. 原目录已有 Helper、远端作业、已占用的作业 ID 或提交结果未知时，请保留原位置，可在原位置更新。首次 `job start` 如果在 Shell 或 HOME 预检阶段明确返回 `business_input=not_sent`，这次拒绝会记入历史。确认原目录没有既有作业且新目录可写后，可选定新目录完成首次安装。安装使用当前终端账号已有的权限，保留旧记录与系统目录权限。

**Telnet root 与 SSH Administrator 是两个权限上下文。** Helper 安装脚本由主 Telnet 连接执行，不通过 SCP。文件页使用单独配置的 SSH/SCP 账号，显示该账号并默认浏览 `/tmp`；能浏览目录不代表能写入。文件上传不能继承 Telnet root 权限，也不会把上传失败的包自动复制到特权目录。

如果配置已保存但安装未完成，卡片保留选定目录并提示当前结果；先检查状态再决定是否重新安装，不会自动反复执行。目录检查计划有时效并绑定设备身份与配置版本，提交前再次检测权限与旧目录数据。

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

目录不可写时运行 `rmg --json helper storage TARGET`（可追加 `--path /专用目录`）。在授权范围内选定返回的可写路径，核对临时性与 `relocation` 后，使用 `rmg helper install-at TARGET PATH --plan-id PLAN_ID --revision REVISION --generation GENERATION --confirm`。这些值必须来自本次检查；响应丢失先查状态，不重放旧计划。MCP 对应 `helper_storage` 和 `helper_install_at`。

## 验证范围与官方资料

本版用真实 BusyBox 和隔离的精简环境验证通用兼容路径，不是 openUBMC 固件仿真。具体 openUBMC 版本和设备仍需实机验收，见 [v0.10.4 验证记录](validation-embedded-helper-v0104-20261030.md)。

- [openUBMC CLI 组件：受限 CLP](https://www.openubmc.cn/docs/zh/latest/feature_dev/component_interface_spec/cli.html)
- [openUBMC 调试工具安装指导](https://discuss.openubmc.cn/t/topic/415)：参考官方作者正文，BusyBox 默认调试路径为 `/opt/debug/busybox`。
- [openUBMC 持久化机制](https://www.openubmc.cn/docs/zh/latest/feature_dev/feature_dev/data_persistence/persistence_mechanisms_introduction.html)
