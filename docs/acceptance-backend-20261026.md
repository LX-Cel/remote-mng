# 2026-10-26 WSL 后端回归记录

> 公开报告中的用户名、工作区与远端验收目录已使用占位符脱敏；原始路径核对证据保留在私有验收档案中。

本报告对应 [62 项验收矩阵](acceptance-matrix-20261026.md) 的本机自动化部分。没有连接 `bwg-vps`，没有调用 Claude 模型，也没有执行浏览器验收。不能把本报告计作真实 VPS、真实 Claude 或控制台操作通过。

## 环境和隔离

- WSL Ubuntu，Python `3.12.3`，解释器 `/home/<user>/.cache/remote-mng-test-venv/bin/python`。
- 导入代码为 `<workspace-wsl>/src/remote_mng` 的 0.9 工作区；工作区已有改动保留。
- 运行目录 `<workspace-wsl>`；pytest 的文件和夹具均位于新建的 `/tmp/remote-mng-backend-20261026-sp5tynpf/pytest`。
- 兜底 `RMG_HOME` 和 `CLAUDE_CONFIG_DIR` 分别指向该隔离根下的 `fallback-home`、`fallback-claude`。没有启动默认管理器或使用真实设备配置。
- 收集全部 47 个 `tests/test_*.py`，排除文件名包含 `frontend` 或 `dashboard` 的 5 个文件，避免与正在改版的前端并行验收。
- 记录所有 Python 产品源码运行前后 SHA-256；本次主回归期间这些源码摘要没有变化。前端文件和文档不属于这项冻结证明。

原始记录保存在 `.test-state/backend-acceptance-20261026/`（本机忽略目录）：`run.py` 是执行器，`run.json` 包含完整命令、时间、环境覆盖、排除列表及源码摘要，`pytest.log` 为 stdout/stderr，`results.xml` 为 JUnit。

## 结果

| 验证 | 结果 | 时间 | 说明 |
| --- | --- | --- | --- |
| 47 文件主后端集合 | **1023 passed / 51 skipped / 0 failed**，1 warning | pytest 143.84 秒；执行器 148.21 秒 | 1074 项；跳过不算通过 |
| 既有 BusyBox 的真实 ash PTY 补验 | **7 passed / 27 deselected** | 10.90 秒 | 补验主集合中因 PATH 缺 BusyBox 跳过的 7 项，没有安装系统软件 |
| GC 警告触发处的单测诊断 | **1 passed**，没有复现警告 | 3.97 秒 | 启用 tracemalloc、asyncio debug，将 unraisable warning 视作错误 |
| 整个 transport 文件的诊断 | **37 passed**，没有复现警告 | 8.91 秒 | 同上；与主集合重叠，不累加 |

主集合中的 7 个 BusyBox 条件项补验后，该集合共有 **1030 项取得通过证据，44 项仍跳过**。这是同一集合的覆盖更新，不是把重复运行相加得到的测试总数。诊断重复测试也不计入新增通过数。

主运行从 2026-10-26 00:43:08（Asia/Shanghai）开始。测试没有宣称长期广域网运行、真实 CTP 协议或所有外部服务器策略已覆盖。

## 跳过项

| 原因 | 主回归数量 | 后续状态 |
| --- | --- | --- |
| Windows PowerShell 原生安装器 | 35 | WSL 不适用，Windows 平台另验 |
| Windows PowerShell 5.1 argv | 1 | WSL 不适用，Windows 平台另验 |
| BusyBox 不在默认 PATH | 7 | 使用现存便携 BusyBox 1.36.1 补验，全部通过 |
| 缺少 uv：源码准备、旧绑定检测、真实工具生命周期 | 3 | 待有合适 Linux uv 时补验；测试保护和模拟更新不等同于这三条真实生命周期 |
| 缺少 Node：终端文本显示检查 | 5 | 前端专项另验；没有使用 Windows Node 冒充 Linux Node |

BusyBox 来自已存在的 `/home/<user>/.cache/remote-mng-busybox/extracted/usr/bin/busybox`，版本为 `1.36.1 (Ubuntu 1:1.36.1-6ubuntu3.1)`。仅给补验子进程添加该目录，未改全局 PATH、未创建 applet 链接。另一个已知 bootstrap-tools 缓存只包含 unzip 工具，没有找到 uv。

排除的前端文件为：`test_console_usability_frontend.py`、`test_dashboard.py`、`test_dashboard_frontend.py`、`test_terminal_output_frontend.py`、`test_testing_console_frontend.py`。`test_terminal_text.py` 名称不含该筛选词，但内部 5 项因缺少 Node 跳过，已单独记录。

## 唯一警告与定位

主集合在 `tests/test_transports.py::test_durable_job_over_real_ssh` 期间报告一次 `PytestUnraisableExceptionWarning`：`BaseSubprocessTransport.__del__` 在事件循环已关闭后回收子进程管道，抛出 `RuntimeError: Event loop is closed`。

开启 `PYTHONASYNCIODEBUG=1`、`python -X tracemalloc=10` 和 `-W error::pytest.PytestUnraisableExceptionWarning` 后，单项及整份 transport 测试均通过，没有取得可重复的同一错误，因此不能宣称已经修复。

检查发现：`posix_telnet_target` 测试夹具创建 Shell 子进程及输出任务，但 teardown 原先只关闭监听器；没有等待已接受连接的处理任务结束。这是确定存在的夹具生命周期缺口，但仍不能认定它就是原警告的唯一原因。

经主任务授权，仅修改该夹具的 teardown：追踪客户端处理任务及 writer，关闭 listener 和已接受连接，等待各 handler 自己关闭 Shell 的 stdin、等待子进程及输出任务结束，再让 pytest 回收事件循环。未修改生产传输代码。修改后开启同样的 asyncio debug、tracemalloc 和严格警告设置，整份 `test_transports.py` **37 passed，9.05 秒，没有该警告**。记录为 `transports-cleanup.{log,xml}` 和 `transports-cleanup-command.json`。原警告未稳定复现，故表述为修补生命周期缺口并定向回归通过，不声称已确定根因并根除。

修补后首轮复验曾复用先前已不存在的 `/tmp` 父目录，导致 20 项 fixture setup 的 FileNotFoundError、17 passed；这是审计启动路径错误，记录在 `transports-fixed.xml`。随后执行器使用新 `tempfile.mkdtemp` 创建独立根目录，37 项全部通过。该错误不应混入产品回归失败或覆盖统计。

## 执行命令

主回归实际启动命令：

```text
wsl -d Ubuntu --cd <workspace-wsl> -- /home/<user>/.cache/remote-mng-test-venv/bin/python .test-state/backend-acceptance-20261026/run.py
```

执行器将筛选出的 47 个文件逐一传给 pytest，参数为 `-q -ra --basetemp <独立根>/pytest --junitxml <证据目录>/results.xml`；完整展开命令保存在 `run.json.command`，不依赖 shell 通配符。

BusyBox 补验实际调用：

```text
wsl -d Ubuntu --cd <workspace-wsl> -- env PATH=/home/<user>/.cache/remote-mng-busybox/extracted/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin RMG_HOME=/tmp/remote-mng-backend-20261026-sp5tynpf/busybox-home CLAUDE_CONFIG_DIR=/tmp/remote-mng-backend-20261026-sp5tynpf/busybox-claude /home/<user>/.cache/remote-mng-test-venv/bin/python -m pytest tests/test_session_shell.py -q -ra -k busybox --basetemp /tmp/remote-mng-backend-20261026-sp5tynpf/busybox-tests --junitxml <workspace-wsl>/.test-state/backend-acceptance-20261026/busybox-results.xml
```

补验最初的 shell 启动形式因继承 PATH 中的 Windows 空格路径发生引用错误，pytest 没有启动；改成直接传递仅含 Linux 目录的子进程 PATH 后执行成功。该启动错误记录在 `busybox.log`，成功运行在 `busybox-recheck.log`，不是 remote-mng 的测试失败。

诊断运行的产品测试参数为：

```text
PYTHONASYNCIODEBUG=1 python -X tracemalloc=10 -m pytest tests/test_transports.py::test_durable_job_over_real_ssh -q -ra -W error::pytest.PytestUnraisableExceptionWarning
PYTHONASYNCIODEBUG=1 python -X tracemalloc=10 -m pytest tests/test_transports.py -q -ra -W error::pytest.PytestUnraisableExceptionWarning
```

两次诊断同样指定各自的隔离 home、Claude 目录、basetemp 和 JUnit 输出；分别记录于 `warning-check.{log,xml}`、`transports-diagnostic.{log,xml}`。这些命令仅是本次记录，不应把已有 basetemp 直接用于不清楚归属的再次运行。

夹具修补后的复验入口为：

```text
wsl -d Ubuntu -- /home/<user>/.cache/remote-mng-test-venv/bin/python <workspace-wsl>/.test-state/backend-acceptance-20261026/check_transport_cleanup.py
```

该执行器为本轮新建独立临时目录，再传入与上述整份 transport 诊断相同的 pytest 参数；完整展开命令见 `transports-cleanup-command.json`。其结果与原 37 项重叠，不增加“通过用例总数”。

## 同步修正的三处文档

- README：仓库当前为私有，已获授权账号才能访问源码及发行资产；未把本地 0.9 候选称为已发布。
- Agent 指南：helper 已有每作业、每流配额和轮转；默认 stdout/stderr 各 16 MiB；没有所有作业的总容量保证；明确预览式日志清理。
- Skill 更新参考：去除“0.6 安装器尚未发布”的历史断言，改为核对实际发行记录，区分已发布安装包与本地候选。

这些文档改动不涉及用户配置、真实服务器或产品执行代码。
