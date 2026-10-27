# 本轮验收环境清理记录

> 公开报告中的用户名、工作区与远端验收目录已使用占位符脱敏；原始路径核对证据保留在私有验收档案中。

状态：**已按后续授权完成归档、逐文件验证、精确远端目录清理和专用管理器停止。** 下方保留先前预览范围，最终执行证据见文末。本次远端收尾没有修改默认 Claude 配置、默认 remote-mng 状态、SSH 配置或服务器已有服务。

## 精确范围

| 对象 | 唯一允许范围 | 当前核对结果 |
| --- | --- | --- |
| 远端验收根目录 | `/root/.remote-mng-acceptance-20261026.<run-id>` | 所有权标记与本轮 run.json 一致；不是符号链接；readlink 规范路径完全匹配 |
| helper | 上述目录下的 `helper/` | 本轮专用 helper；7 个验收 job 均已终态，所有 job 身份与退出记录目前仍在 |
| 业务夹具 | 同一根目录下的 `package/`、`release/`、`uploads/`、`download/`、验收包、计数文件、release 标记、`.owner` | 全部属于本轮目录。部署计数 2 保留；不清零来改变失败历史 |
| WSL 本地验收根目录 | `/home/<user>/.cache/remote-mng-acceptance-20261026-4c883dda` | 独立 home、Claude 配置/Skill、work、downloads、evidence；不要扩展到其父目录 |
| 本地管理器 | 使用上述本地根下 `home/` 的专用实例 | 最后核对版本 0.9.1、PID 872、sessions=0；若之后仍运行，删除本地状态前重新核对并只停止该实例 |

远端逐项文件/目录/类型/大小清单已保存在本地私有 `evidence/cleanup-preview.json`，对应 `cleanup-remote-inventory-{operation,logs}.json`。核对时共有 104 个普通文件、28 个目录，普通文件合计 25456 字节。不得使用名字通配符扩大删除范围；执行前需要重新检查根路径、所有权标记、活动作业与本地会话，不能假定预览之后环境没有变化。

## 必须先保留的证据

将需要保留的内容另存到本轮待清理根目录之外，并核对文件摘要后，再决定是否删除原目录：

- `evidence/`：六轮真实 Claude 流、各阶段 prompt、退出和进程记录、停机与恢复证据、Skill 快照、前后计数、SCP 摘要、服务器基线及清理预览。
- `work/`：原验收包、命令目录和模拟前台配置；`downloads/artifact.txt`：下载产物。
- `run.json`：本地/远端测试路径与所有权关联，仅私有保存。
- 仓库内 `.test-state/backend-acceptance-20261026/` 的审计断言和回归记录，以及 `docs/acceptance-*.md`：继续保留，不在此次删除清单内。

原始工具流可能含会话控制令牌和终端主机信息；原始 Claude 设置可能包含继承的认证环境。保留必要证据时应使用私有位置，不发布到 GitHub，也不为了归档而复制整个个人配置目录。清理方案没有要求修改或备份默认个人认证配置。

## 明确不在范围内

`~/.ssh`、默认 `~/.claude`、默认 remote-mng home、其他验收目录、测试 Python venv、BusyBox/工具缓存、项目源码与用户已有远端目录均不删除。不停止或重启 VPS 系统服务，不修改 SSH、用户、防火墙或软件包，不按进程名批量结束进程。

后置只读基线对照显示：boot ID 未变，26 项运行服务和 9 个 TCP 监听端点集合均与开始时一致。该结果与本清理预览分开保存，不等于已经执行清理。

## 最终归档与实际清理

后续主任务已明确授权：只归档并清理上述精确 owned remote root，先保存完整归档并验证，再停止本轮管理器。实际执行前重新核对 `.owner`、readlink 规范路径、根目录不是符号链接、7 个作业终态、会话全部关闭及 PID 872 的进程身份与隔离 home。

传输补验后远端共有 **107 个普通文件、30 个目录**。流式下载的 `owned-remote-root.tar.gz` 为 **12,747 字节**，SHA256 为 `ad66632b7ee3ba138a46631c9843b4ab4209b970ba20c47f0e18e2369c39e5b6`。本地 tar 中每个普通文件的 SHA256 与远端清单一致，归档前后远端清单一致；归档保存了所有权标记、7 个作业记录和失败历史 `deployment-count=2`，没有重置计数。

完整归档放在独立私有缓存目录，实际路径见原验收 `evidence/final-archive-verification.json` 的 `archive` 字段；同目录保存逐文件摘要和验证结果。原本地验收根目录与所有 Claude 流、传输记录、下载文件继续保留，未归档或复制默认个人认证目录。

再次核对作业、会话与远端文件清单未变化后，仅删除 `/root/.remote-mng-acceptance-20261026.<run-id>`，远端返回 `OWNED_ROOT_REMOVED` 且确认路径不存在。随后通过隔离 home 停止 PID 872，进程退出且 `server status` 返回 `daemon_not_running`。没有按进程名批量结束进程。

清理后的最终基线与最初比较：boot ID 未变化，运行服务 **26 → 26**、TCP 监听端点 **9 → 9**，集合完全一致。该结论只覆盖这些观察项。

主要证据：私有 `final-archive-verification.json`、三次 `final-remote-file-hashes*.bin`、`final-cleanup-remote-delete.txt`、`final-cleanup-daemon-*.json`、`baseline-final-after-cleanup.txt`、`final-cleanup-result.json`。脱敏断言位于 `.test-state/backend-acceptance-20261026/final-cleanup-assertions.json`；传输尾段另有 `transfer-cases-assertions.json`。这些归档和清理操作由独立审计脚本执行，不能计作 Claude 自行清理的证据。
