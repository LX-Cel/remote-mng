# Linux 制品与隔离更新验收（2026-10-26）

> 公开报告中的用户名、工作区与远端验收目录已使用占位符脱敏；原始路径核对证据保留在私有验收档案中。

本记录覆盖 WSL Ubuntu 中的 Linux x86_64 本地候选及更新隔离复验。当前最终控制台候选为 **0.9.1，未发布**，位于 `dist/v091-console-final-linux-20261026/`，包含实际 UI 验收后冻结的三个前端脚本修正，关键制品复验通过。此前 reviewed 文案候选、完整功能候选的五项实测及原失败均保留在下文。早期目录名称中的 `final` 只是当时的构建名称，不应混用不同摘要的同版本包。本文**不替代实际浏览器 UI 验收或真实 CTP 设备适配**。

## 环境与证据

使用既有隔离 Python `/home/<user>/.cache/remote-mng-test-venv/bin/python`，源码在 `<workspace-wsl>`。历史构建输出为 `/home/<user>/.cache/remote-mng-build-v091-final-20261026/`；真实 uv 为隔离目录内的 `0.13.5`，没有加入用户全局 PATH 或更改系统 Python。

历史候选元数据与后续隔离复验已复制到 `.test-state/platform-results-20261026-i_r19o4u/`，共 32 份 Linux/Windows 结果文件；`archive-manifest.json` 保存原路径、字节数及 SHA-256，每份副本均与原文件核对。原始失败文件继续保留，未覆盖。原始日志与安装夹具均留在私有验收目录，不提交仓库。

## 当前最终控制台候选：三个冻结脚本与关键制品检查通过

新构建目录为 `/home/<user>/.cache/remote-mng-build-v091-console-final-20261026/`。隔离 runner `.test-state/acceptance-linux-20261026/validate_console_final.py` 在构建前后对比 reviewed 候选，严格确认 72 个源文件集合不变，差异仅限以下三个已统一冻结的脚本：

- `assets/dashboard/app.js`：页面成功反馈作用域、活动阻塞原因显示、任务与日志切换上下文。
- `assets/dashboard/console.js`：删除/导入/恢复后的反馈和焦点、预览异步上下文、常用操作目标选择及终端环境文案。
- `assets/dashboard/testing.js`：进入测试页或设备与规则时更新连接引用，繁忙时补刷，保留草稿/选项/原版本及运行参数；手动暂停原因显示。

没有改业务后端、Skill、helper 或构建脚本。构建和关键 smoke 前后，72 个源文件摘要均保持一致；21 个资源逐一在源码、ZIP 和 wheel 中一致。记录在 `source-delta.json`、`candidate-before-smokes.json`、`candidate-after-smokes.json`；原 reviewed 目录没有覆盖。

| 当前交付文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-linux-x86_64.zip` | 31,963,804 | `7b1202ee1a507b0a0198e72a26961c2bf81fc89997fa0b4ae70bea45dca71e56` |
| `remote-mng-0.9.1-linux-x86_64-setup.run` | 39,290,424 | `8bc537f20f10e5c7004e7da4030f815dc9d3c8d75460123a641ebbe50ab9203f` |
| `remote_mng-0.9.1-py3-none-any.whl` | 340,647 | `6f2ca5d13acc0e954da76cafa49047114e77cbfd240b23ae211df5fd246a19a4` |

| 当前候选实际检查 | 结果 |
| --- | --- |
| 构建与冻结运行时 | 构建 exit 0，42.05 秒；独立 home、仅系统 PATH 的 `runtime-info` 确认 0.9.1 / frozen=true。 |
| `smoke_release.py` | passed，17.80 秒：发行版启动器和 Skill、本机 SSH/SFTP/Telnet、真实旧包 0.8.0 升级/回退、helper 跨管理器替换保留且副作用一次。 |
| `smoke_testing_release.py` | passed，8.84 秒：打包模拟器 SSH PASS、Telnet FAIL、同请求去重、JSON/JUnit 报告；模拟器和专用管理器均已停止。 |
| `smoke_bootstrap.py` | passed，23.67 秒：离线新装、重复安装、真实旧版 0.8.0 升级；显式安装目录/home/Claude 目录，保留任务和个人说明；下载 transport 禁用，使用内嵌资源。 |

所有阶段使用全新 WSL 临时 HOME、RMG_HOME、Claude、缓存和安装夹具。默认安装 767 个文件、Skill 11 个文件，以及启动器、USER.md、默认配置和数据库的前后 SHA-256 完全一致（安装/Skill 排除 Python 缓存）；构建和每项检查后均复核，默认安装与 Skill 始终为 0.8.0。`final-validation-result.json` 为 passed，`outside_full_bytes_unchanged=true`，原始摘要及日志保留在新私有构建目录。

没有重新运行完整独立 worker、source worker、真实模型或远端实验；相关既有证据仍引用下文完整功能候选，不声称在本包重复通过。源码前端回归和根任务实际浏览器复验分别记录；包内资源一致性、HTTP/运行时检查不能替代浏览器交互结果。共享 Windows U04 夹具保持由根任务管理，本轮 Linux 检查没有连接或停止它。

当前交付目录 [`dist/v091-console-final-linux-20261026`](../dist/v091-console-final-linux-20261026) 包含 **15 个顶层文件**：13 份制品、校验及元数据，经 WSL 复制校验和 Windows PowerShell 独立 SHA 校验；另有脱敏 `validation-summary.json` 与 `artifact-manifest.json`。没有复制 runtime 配置、token、私有日志或用户数据；没有推送、创建 GitHub Release 或改动默认安装。

## 上一版文案重建：指定差异与关键检查通过

最终构建为 `/home/<user>/.cache/remote-mng-build-v091-reviewed-20261026/`。`.test-state/acceptance-linux-20261026/validate_reviewed.py` 在构建前、构建后分别比较完整功能候选的 72 个源文件摘要，确认只有以下两项变化，文件集合没有增减：

- `assets/dashboard/console.js`：设置页简介纠正前台模板的位置。
- `assets/dashboard/app.js`：已观察到的更新说明提供中文解释，供组件提示显示。

构建及验证结束时 **72 个源码摘要一致**，**21 个资源**分别在源码、ZIP 和 wheel 中一致。`source-delta.json` 记录精确允许范围，`candidate-before-smokes.json` 与 `candidate-after-smokes.json` 记录前后资源核验。没有在此阶段增加功能、修改业务后端或重复全部 worker 实验。

| 该版交付文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-linux-x86_64.zip` | 31,961,482 | `cb9a635ff6994269843f966db472b1f4667ec7c0121370706cedd7cee9978a59` |
| `remote-mng-0.9.1-linux-x86_64-setup.run` | 39,287,296 | `b24181b51be2ee9293df9a1fb62d903977385911061eb45aa52d13f57794c9a0` |
| `remote_mng-0.9.1-py3-none-any.whl` | 338,270 | `216f3e721232083e5681035d53dac9a9af42c07979e43f59ccf32aa7ea73d392` |

实际关键检查均通过：冻结 `runtime-info` 返回 0.9.1 / frozen=true（PATH 仅保留系统目录）；打包模拟器 SSH PASS、Telnet FAIL、同请求去重与 JSON/JUnit 报告；离线安装器完成新装、重复安装、真实旧版 0.8.0 升级，使用内嵌资源且下载 transport 被禁用。后两项分别用时 7.09 秒和 27.55 秒，模拟器与专用管理器均已停止。安装/更新完整业务链的较重 worker 证据引用下一节的完整功能候选，不冒充在最终文案包上重复执行过。

构建和每项检查均使用新 WSL 临时 HOME、RMG_HOME、Claude 目录与缓存。默认安装 767 个文件、Skill 11 个文件、启动器、USER.md、默认配置及数据库前后 SHA-256 一致（安装/Skill 排除 Python 缓存），默认版本和 Skill 仍为 0.8.0。证据为 `reviewed-validation-result.json`、各阶段 `outside-after-*.json`、`outside-before.json` / `outside-after.json`。

该版交付目录 [`dist/v091-reviewed-linux-20261026`](../dist/v091-reviewed-linux-20261026) 有 **15 个顶层文件**：13 份制品、校验及元数据逐一核对复制后摘要，另有脱敏 `validation-summary.json` 与 `artifact-manifest.json`。没有复制 runtime 配置、token、私有日志或用户数据。较早的完整功能候选和失败记录原样保留。

## 完整功能修复候选：安装与更新实测通过

新构建目录为 `/home/<user>/.cache/remote-mng-build-v091-fixed-20261026-0904/`。先确认 `build-exit.json` 的退出码为 0，再执行 `.test-state/acceptance-linux-20261026/validate_fixed.py`。未修改生产源码以通过验收，也未使用 `--expect-process-block` 将无法创建进程的失败改写为成功。

| 新修复制品 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-linux-x86_64.zip` | 31,961,445 | `6841761342c92aeaf5bfea8b8164897cb1d90ae94530b0f64b1a4f43224e5554` |
| `remote-mng-0.9.1-linux-x86_64-setup.run` | 39,287,032 | `7603b1699a9b726bd6e066bbacc73c420e1fefb51305c7911587d8f8dfbb2232` |
| `remote_mng-0.9.1-py3-none-any.whl` | 338,002 | `e88552da7a2ca5c3cd2ae38f9de24304621b698bb0eea0b0cd7fb77b56ee3d3c` |

构建记录的 **72 个源码文件**在验证前后均与当前源码一致；**21 个资源文件**在源码、ZIP 和 wheel 中逐一匹配。验证前后结果完全一致，制品 SHA-256 与元数据和 `.sha256` 文件一致。证据为 `candidate-before-smokes.json`、`candidate-after-smokes.json` 和 `candidate-verification.json`。

| 实际执行 | 修复制品结果 |
| --- | --- |
| `smoke_release.py` | passed：冻结程序、启动器/Skill、真实本机 SSH/SFTP/Telnet、旧版 0.8.0 升级与回退、helper 作业跨本地管理器替换保留且副作用只发生一次。网络目标仅限本机夹具。 |
| `smoke_testing_release.py` | passed：打包模拟器的 SSH PASS / Telnet FAIL、相同请求去重、JSON/JUnit 报告。专用管理器和模拟器已停止。 |
| `smoke_bootstrap.py` | passed：离线新装、重复安装及真实旧包 0.8.0 → 0.9.1；保留任务、个人 USER.md、Skill。下载 transport 禁用，外部 HTTP 代理设为关闭的回环端口，使用内嵌资源。 |
| `smoke_update.py` | passed：真实独立 worker 将 0.8.0 升级到 0.9.1，再回退到 0.8.0；历史任务和 Skill 保留；升级与回退 worker 均完成并清理。 |
| `smoke_source_update.py` | passed：真实 uv 0.13.5，原 CLI 退出、source updater 准备后退出、冻结 updater 接棒并更换监控端点，安装新 wheel/重启管理器；离线回退恢复原运行时和精确 Skill，任务、远端作业引用及 USER.md 保留。前驱 0.3.99 是源码测试夹具，并非官方历史发行版。没有遗留活跃更新进程。 |

独立 worker 用时 20.89 秒；source smoke 报告核心流程 90.99 秒，外层含准备共 110.67 秒。对应升级/回退 ID 为 `bf16bd0ef14d49da9b4a8b583144976c` / `4df7165c12a54c0e85740dfb452359e9`，以及 source 的 `a141fdfd6af04ea0981a7043127eafe3` / `c6cf4eeb10d541608695058998e51016`。全部使用既有独立 uv 工具目录，没有安装系统软件或改变用户 PATH。

外层将 HOME、USERPROFILE、APPDATA、LOCALAPPDATA、RMG_HOME、Claude 目录、临时目录与缓存都设在新建的 WSL `/tmp/rmg-fixed-linux-20261026-ytg185c2/`。source smoke 另有独立夹具，并在每个更新调用中显式传入安装和 Claude 目录、核验更新计划归属。前后及每个验证阶段结束时，对默认安装 **767 个文件**、默认 Skill **11 个文件**、默认启动器、USER.md、配置和数据库做完整 SHA-256 比较（安装/Skill 排除 Python 字节码缓存）：`outside_full_bytes_unchanged:true`，默认安装和 Skill 始终为 **0.8.0**。原始摘要保存在新构建目录 `outside-before.json`、`outside-after-*.json` 和 `outside-after.json`，执行总结果为 `fixed-validation-result.json`。

交付目录 [`dist/v091-fixed-linux-20261026`](../dist/v091-fixed-linux-20261026) 共 **13 个顶层文件**：安装器、ZIP、wheel、校验文件、构建/发行元数据、源码/资源摘要、脱敏验证摘要与副本清单。11 份原始制品/元数据逐一复核复制后 SHA-256，另 2 份为 `validation-summary.json` 和 `artifact-manifest.json`。未复制运行时目录、凭据、token、原始 Claude 流或用户配置；原日志和失败证据继续留在私有缓存。

## 历史 Linux 候选

| 制品 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-linux-x86_64.zip` | 31,959,487 | `1584cade70d2a5f5d09e6e3d03b4ece495e0d4d47f8d8d07f7b2a260618f8f8c` |
| 自包含离线 `.run` 安装器 | 39,285,616 | `78bcc4cabbc72fe913cc12bb4e4907f9bbfda73dddd804119f6e30854f930ce6` |
| `remote_mng-0.9.1-py3-none-any.whl` | 336,454 | `3a5d343631baf4aeda395804690cb5fa5e31125b924cc8d90beb1abb02e756a8` |

构建时采集的 72 个源文件摘要一致；21 个网页、Skill 和 helper 资源在当时源码、ZIP、wheel 中一致，冻结版本为 0.9.1。契约版本为 daemon 2、database 1、helper 1、Skill 1。证据是该构建目录的 `candidate-verification.json`；后续源码修复不在此摘要中。

| 实际执行 | 结果与边界 | 结果文件 |
| --- | --- | --- |
| 冻结受管测试 | 通过：回环 SSH 的 PASS、Telnet 的 FAIL、相同请求去重、JSON/JUnit 导出；专用 daemon 和模拟器已停止 | `testing-release-smoke-result.json` |
| 离线安装器 | 通过：新装、重复安装、真实旧包 0.8.0 → 0.9.1；保留原任务、个人 USER.md、受管 Skill，安装过程使用内嵌资源 | `offline-installer-smoke-result.json` |
| 冻结 release smoke | 通过：启动器、参数边界、冻结 daemon 跨 CLI 保留、SSH 退出码 7、SFTP、Telnet 去重、真实旧版升级及回退；helper 跨本地 CLI/管理器替换保留且副作用计数为 1 | `smoke-result.json` |
| 独立更新 worker | 通过：真实 0.8.0 升级到 0.9.1，再回退；任务和旧 Skill 保留，两个 worker 已终止清理 | `worker-smoke-result.json` |
| 原 source-update smoke | **失败并导致默认安装误更新**；原始结果中 `global_install_changed:false` 的检查不足，不能作为隔离证据 | `source-worker-smoke-result.json`；事件见下一节 |
| 补充真实 uv 回归 | **3 passed，6.93 秒**：旧 uv 环境依赖快照、不下载/迁移的旧安装保留、真实 prepare/activate/离线依赖回退 | `uv-special-tests.log` |

后三项 uv 回归是此前后端环境跳过项的补验；与相关套件有重叠，不累加为新的全量通过数。源码后端测试和 POSIX fixture 修正见 [后端验收](acceptance-backend-20261026.md)。

## 原误更新与恢复

旧 source smoke 未显式固定所有安装/Claude 目录，生产上下文又会误采用默认独立版标记，最终把 WSL 默认安装和 Skill 从 0.8.0 切到测试 0.9.1。旧 smoke 还以 `The original uv CLI must exit to release its own runtime` 断言失败。该失败及默认安装误选均保留，不能用后续成功覆盖。

默认安装已恢复为已知 0.8.0，Skill 为 0.8.0 且完整性验证通过；用户配置和数据库摘要未变。测试版本和旧 runtime 单独保留。由于没有事发前完整原始安装元数据快照，只能证明已恢复已知版本及用户数据，**不能声称所有原安装元数据逐字节恢复**。证据为 `.test-state/accidental-source-update-20261026/restoration-result.json`。根因、生产修复和回归边界见 [更新目标识别修复](incident-update-target-20261026.md)。

## 修正 smoke 后的独立 Linux 实测

重新审查 `scripts/smoke_source_update.py` 后，使用全新 fixture 和结果目录，固定 `HOME`、`USERPROFILE`、`APPDATA`、`LOCALAPPDATA`、`RMG_HOME`、`CLAUDE_CONFIG_DIR`、uv tool/bin/cache 目录；每次更新调用显式传入 `--install-dir` 与 `--claude-dir`，提交前 `assert_fixture_plan` 核验 plan 中所有归属路径。release 与依赖使用本地固定摘要夹具。

独立 runner 为 `.test-state/acceptance-linux-20261026/recheck_source_isolation.py`。成功证据：`.test-state/linux-source-isolation-20261026-guugmwiw/`。实际执行为：

```sh
/home/<user>/.cache/remote-mng-test-venv/bin/python -m pytest \
  tests/test_smoke_source_update.py -q -ra \
  --basetemp /tmp/remote-mng-source-isolation-20261026-g5zo356u/unit-tmp \
  --junitxml <workspace-wsl>/.test-state/linux-source-isolation-20261026-guugmwiw/unit.xml

/home/<user>/.cache/remote-mng-test-venv/bin/python scripts/smoke_source_update.py \
  --build-result <workspace-wsl>/.test-state/linux-source-isolation-20261026-guugmwiw/build-result.json
```

结果：隔离单测 **14 passed，0.36 秒**；真实 source smoke **passed，75.7 秒**。真实 uv CLI 退出释放自身运行时，源更新器准备并退出，冻结更新器接棒、更换监控端点、安装 0.9.1 wheel 并启动管理器。离线回退恢复精确的先前 Skill；任务、远端作业引用和个人 USER.md 保留。前驱版本 **0.3.99 是当前源码制作的测试夹具，不是官方历史发行版**。验收结束没有遗留活跃更新 worker。

独立外层检查在前后对默认安装 **767 个文件**（排除 Python 缓存）、默认 Skill **11 个文件**及相关启动器/个人说明进行完整 SHA-256 比对，结果 `outside_full_bytes_unchanged:true`；默认版本与 Skill 均保持 **0.8.0**。原始摘要保存于 `outside-before.json`、`outside-after.json`，执行结果保存于 `execution.json`。这个前后比较从恢复后的 0.8.0 开始，不用于证明误更新前的原始元数据。

第一次新 runner 将 pytest 临时目录放在 `/mnt/e`，在捕获输出的 `tempfile.truncate` 处报 `FileNotFoundError`，**尚未运行测试**；外部摘要保持一致。该记录在 `.test-state/linux-source-isolation-20261026-m_6ja4mx/`。仅将 runner 的临时目录迁到 WSL `/tmp` 后，用全新目录完成上述复验，未改测试断言或生产实现规避失败。

这次较早实测验证修正后的显式隔离 harness 及真实 uv/worker 接棒，所用制品仍为旧候选。随后包含 `updates._context` 隐式目标识别修复与异步确认保护的新 Linux 包已完成本文前面的五项实测；仍不应据此宣称浏览器全部交互或真实 CTP 设备已经通过。
