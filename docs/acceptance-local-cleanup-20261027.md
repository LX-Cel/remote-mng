# 本轮本机验收进程收尾（2026-10-27）

本轮具名本机验收进程已停止。最终只读核对：**8 个 owned Windows PID 均已退出，清单中的 9 个端口均无监听，Linux 本轮 owned 进程为空**。主 GUI 的全部 4 个测试记录均终态、没有资源占用；配置、日志、原始失败证据及安装包全部保留，没有删除文件或请求停止用户默认服务。

汇总为 `.test-state/local-process-cleanup-20261027/cleanup-result.json`，13 项收尾一致性检查通过。原始进程命令行、启动时间、监听端口、停止前后 status 和各阶段结果位于同一私有证据目录。`cleanup-plan.md` 是停止前的计划快照，最终状态以本报告和结果 JSON 为准。

## 实际停止结果

| 本轮进程 | 归属与端口 | 实际处理 |
| --- | --- | --- |
| 主 GUI，PID 32060 | `console-final-20261026/home`；5683 | 根任务先在网页接管并关闭精确会话，未发送 TI 或 exit；随后 CLI 复核 sessions 0、ready=true，显式 home 执行 server stop，exit 0。进程和端口已释放。 |
| 旧 offline UI，PID 15876 | `console-update-ui-20261026/home`；5387 | owner 标记、完整启动命令及端口匹配，sessions 0、ready=true；显式 home 的 server stop，exit 0。 |
| 新 offline UI，PID 34552 | `console-update-ui-final-20261026/home`；11043 | 完整进程身份、启动时间和端口再次匹配；sessions 0、ready=true，server stop exit 0。 |
| U04 SSH 夹具，PID 18532 / 启动器 26416 | `u04-terminal-20261026/run-59cc35d345`；10236 | 核验路径、进程身份后写该 run 唯一 STOP 标志；夹具自行退出，`stopped.json` 确认 listener_closed=true、connections_remaining=0，启动器也退出。 |
| 当前测试模拟器，PID 35040 | `console-final-20261026`；6630/6631 | 根任务通过原 exec session 93685 发送 Ctrl+C，返回 exit 1；随后独立核对进程消失、两端口释放。此退出码记录为验收服务中断结束，不解释成测试业务失败。 |
| 旧 console-product 模拟器，PID 32140 / 启动器 3908 | `console-product-20261026`；3896/3897 | 无可用原终端句柄；根任务明确授权后，再次比对 exe、完整命令行、启动时间、配置与独占端口，定点 Stop-Process 结束 32140。启动器自行退出。**这是明确的进程终止，不是优雅退出。** |

停止过程中没有批量 kill、按程序名清理、递归删除、绕过受管测试护栏或停止默认安装。旧 PID 已复用的情况单独排除，见下文。当前模拟器的原 exec 句柄由根任务持有；本子任务第一次发送 Ctrl+C 收到 `Unknown process id 93685` 后没有强制结束它，而由根任务实际发送并完成，原限制如实保留。

## 主 GUI 的一条连接不是仍在运行的测试

停止前唯一 open 会话 `8c75571578be445fb05a67a6a27e82b2` 是运行 `1358efffcc3a4af5af637d748701efdf` 核实结果时建立的 sim-ssh 前台。该 run 已 completed/pass、resource_held=false；其他三个 run 也已终态，没有测试资源占用。

operation list 没有 running/pending exec，两个历史 unknown 会话输入记录继续保留原语义。`update_readiness` 同时显示的一个 active_operations 与该会话的输出读取 pump 相符：源码通过 `launch(pump_session)` 维护连接，并将此后台任务计入活动计数。API 没有暴露协程名称，因此这是代码与状态交叉推断，不称直接读取了内部协程身份，也没有把历史 unknown 档案误判为活跃 TI。

根任务在网页关闭精确会话后，独立读取到 closed；主管理器停止前再次确认 sessions 0、ready=true、blockers 为空。没有为清理重跑测试、发退出命令或修改测试结果。

## 已排除的 stale PID

旧 `console-product-20261026/home/runtime/server.json` 仍写着 PID 31620、端口 5414、版本 0.9.0，但真实 PID 31620 已是 `C:\WINDOWS\system32\conhost.exe`，5414 没有监听。该 PID 被明确排除，未发送停止指令；最终核对时此无关 conhost 仍存在。不能拿旧 runtime 元数据代替当前进程身份。

## 最终核对与保留

`windows-final-check.json` 和 `linux-final-check.json` 记录最后检查。核对端口为 5683、5387、11043、10236、6630、6631、3896、3897，以及本来已失效的 5414；均无监听。Linux 仅检查本轮隔离 daemon、模拟器、Claude lab 和构建/验收 runner 的归属模式，没有终止任何额外 Linux 进程。

最终 SQLite 只读查询确认：主会话 closed，4 个测试记录全终态、`resource_held=false`、testing_claims 为空。U06 的 events/raw/normalized 三份原文件仍为 1798 B。当前最终 Linux 与 Windows 候选的 ZIP、wheel、离线安装器共 6 份制品仍存在，重新计算 SHA-256 均与各自 build-result 一致。目录分别为：

- `dist/v091-console-final-linux-20261026/`
- `dist/v091-final-ui-windows-20261026/`

本清理只覆盖本轮明确归属的验收进程；不构成整台机器的进程审计。没有删除默认配置、Skill、用户数据、测试记录或失败证据，也没有发布 GitHub 版本。
# 浏览器窗口边界

上述停止清单只针对独立管理器、模拟器和 SSH 夹具进程，不包含浏览器。用于尝试真实 200% 验收的原生 Edge 窗口仍存在；工具因无法可靠识别当前 URL 拒绝控制该窗口，因此没有强行关闭。收尾时窗口标题显示新建标签页及另一个页面，未把未知页面当成可删除的测试内容。内置浏览器的本轮测试标签页已关闭，用户原有项目说明页保留。这不影响本轮服务端口和资源占用清理结论，但不能称为关闭了机器上的所有浏览器窗口。
