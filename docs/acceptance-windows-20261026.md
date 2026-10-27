# Windows 验收与离线包准备

日期：2026-10-26。本记录区分源码测试、版本收敛和发行制品验收。已生成五轮 0.9.1 Windows 本地候选，没有发布 GitHub。当前交付候选为 `dist/v091-final-ui-windows-20261026/`，摘要与关键复验见第 9 节；前四轮保留历史证据，不覆盖、不作为本次前端收尾后的交付。对应问题与 WSL 恢复见 [更新目标识别修复](incident-update-target-20261026.md)。本记录的 Windows 测试没有观察到用户默认安装被改动；第三至第五轮有默认安装/Skill/启动器完整前后摘要证据。

## 1. 环境与隔离

- 宿主：Windows 11，版本 `10.0.26300`，x86_64；Python `3.12.11`。
- 测试工具：pytest `9.1.1`、pytest-asyncio `1.4.0`、ruff `0.16.7`、Node `24.19.0`。
- 构建工具：build `1.6.1`、PyInstaller `6.22.3`、uv `0.10.9`；Git Bash 位于 `E:\Git\bin\bash.exe`。
- 证据根：`.test-state/windows-acceptance-20261026-010644/`。
- pytest 的 `--basetemp`、缓存、`RMG_HOME`、`CLAUDE_CONFIG_DIR`、临时目录和子进程个人目录均指向该证据根。没有使用默认 remote-mng/Claude 状态，没有访问 VPS。
- 测试采用本机夹具与回环 SSH/Telnet；Linux helper、真实 POSIX PTY 和真实设备验收由对应记录说明。

## 2. 本轮源码验证

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 全量 Windows pytest | **1115 passed，109 skipped，0 failures，0 errors**；收集 1224 项，125.76 秒；没有 warnings summary | `pytest.log`、`pytest.xml`、`pytest-summary.json` |
| ruff 全仓检查 | 通过 | `ruff.log`、`ruff-exit.txt` |
| JavaScript 语法 | dashboard 的 5 个 JS 与既有浏览器 smoke CJS 共 6 个文件通过；仅解析，没有运行浏览器 | `javascript-syntax.json` |
| 全量执行期间源码变化 | 采集的源码/测试/打包文件摘要没有变化 | `source-sha256.json`、`source-changes-during-test.json` |
| 0.9.1 版本收敛回归 | **174 passed，9 skipped**；发行安装、Skill、版本发现、测试配置兼容与 MCP 版本契约 | `version-pytest.log`、`version-pytest.xml` |
| 概览诊断复用与前端流程 | 版本收敛后补修概览诊断翻译，相关五组 **57 passed**；包含实际 app.js 与 console.js 联合执行测试 | `test_console_usability_frontend.py` 对应联合脚本回归；属于后续定向检查 |

109 个跳过中，101 个需要 Linux/POSIX 环境，8 个需要当前 Windows 进程没有的符号链接权限。没有为了通过而删除、改写或缩小全量测试。跳过细目保留在 XML；它们不能被算作 Windows 已通过。

上表首次全量测试在版本仍为 0.9.0 的改版工作树上执行。升为 0.9.1、概览诊断和 Skill 修正之后，第二次 Windows 全量为 **1116 passed、109 skipped、0 failures、0 errors**，收集 1225 项，209.80 秒，无 warnings summary，测试期间所采集源码摘要未变；ruff 与 6 个 JS/CJS 语法检查通过。证据：`.test-state/windows-acceptance-20261026-012223/`。该次全量早于更新目标识别修复；后者另行验收。重叠结果不累计为“总通过数”。

## 3. 版本与已有制品

本轮使用 **0.9.1 未发布本地候选**。`pyproject.toml`、`src/remote_mng/__init__.py`、`uv.lock` 的本项目版本已一致，`uv lock --check --offline` 通过。未升级依赖；测试中的历史版本夹具、受管测试最低版本 0.9.0 以及原有 0.9.0/0.8.1 发布说明保持原含义。

原因：已有不同字节的 0.9.0 安装包。同版本包不会被当作正常升级；分发验证会拒绝同版本内容冲突。新版本号允许实际验证 0.9.0 → 0.9.1。

已核对可用的 Windows 升级基线，SHA-256 与各自 `build-result.json` 一致：

| 版本 | ZIP | SHA-256 |
| --- | --- | --- |
| 0.9.0 | `dist/v090-final-windows/remote-mng-0.9.0-windows-x86_64.zip` | `b112f9255efe6f049dc311807439426ef0eecebc63eae7ea9fcd046b4a99fc66` |
| 0.8.1 | `dist/terminal-v081-final-windows/remote-mng-0.8.1-windows-x86_64.zip` | `48ca868aa60cb7a0fe2c82883f0f66221988b3148cfe6a38689a3a0c4bc930d0` |

这些旧包只作为基线，不能替代本轮新包。结果另存 `existing-artifacts.json`。

## 4. 构建入口

`scripts/build_release.py` 会依次构建 wheel、PyInstaller onedir、校验 frozen runtime、生成逐文件摘要和 ZIP，再调用 `build_offline_installer.py` 生成自包含安装器。无需重复调用后一个脚本。

构建前刷新本项目 editable 元数据，使源代码与已安装元数据均为 0.9.1。最终构建已执行该步骤，只重装本项目，不升级依赖：

```powershell
uv lock --check --offline
uv sync --frozen --group bundle --offline --reinstall-package remote-mng
.\.venv\Scripts\python.exe -c "import importlib.metadata as m; from remote_mng import __version__; assert m.version('remote-mng') == __version__ == '0.9.1'"
.\.venv\Scripts\python.exe scripts/build_release.py --output dist/v091-acceptance-windows --prerelease
```

输出目录应是本轮新建目录；若已存在则换一个新的明确目录，不覆盖基线。构建进程的 TEMP/TMP 和测试 home 继续指向新的专用证据目录。

`hatchling` 没有直接安装在主 `.venv` 中，uv 缓存已有符合约束的候选。现有 wheel 构建使用隔离环境，可能从构建机包源获取构建依赖；安装器本身将完整运行时、依赖、网页、Skill 和 helper 打入包内。若构建机也要求离线，应先准备隔离构建依赖，不能把目标安装离线与构建机依赖获取混为一谈。

预期交付：`remote-mng-0.9.1-windows-x86_64-setup.exe`、对应校验文件、原始 ZIP、release 元数据、wheel、`build-result.json` 和 `offline-installer-result.json`。安装器元数据固定原 ZIP 摘要，解包前校验路径与每个文件，安装时使用本地嵌入包。

## 5. 最终制品 smoke 顺序

以下命令在代码收敛、构建成功后执行。所有脚本使用独立临时安装与状态目录；执行者还应把 TEMP/TMP 指向本轮专用证据根。`$candidate` 与 `$baseline` 是普通脚本变量，不修改系统 HOME。

```powershell
$candidate = 'dist/v091-acceptance-windows/build-result.json'
$baseline = 'dist/v090-final-windows/build-result.json'
.\.venv\Scripts\python.exe scripts/smoke_testing_release.py --build-result $candidate
.\.venv\Scripts\python.exe scripts/smoke_bootstrap.py --build-result $candidate --previous-build-result $baseline
.\.venv\Scripts\python.exe scripts/smoke_bootstrap.py --build-result $candidate --previous-build-result $baseline --offline-installer-result dist/v091-acceptance-windows/offline-installer-result.json
.\.venv\Scripts\python.exe scripts/smoke_release.py --build-result $candidate --previous-artifact dist/v090-final-windows/remote-mng-0.9.0-windows-x86_64.zip --previous-sha256 b112f9255efe6f049dc311807439426ef0eecebc63eae7ea9fcd046b4a99fc66
.\.venv\Scripts\python.exe scripts/smoke_update.py --build-result $candidate --previous-build-result $baseline
.\.venv\Scripts\python.exe scripts/smoke_source_update.py --build-result $candidate
```

需要分别记录：

1. 冻结程序无需开发 Python/PATH，资源、运行时版本和打包摘要一致。
2. SSH/Telnet 模拟器的测试预检、提交、去重、证据和报告能跨独立 CLI 进程使用；清理只针对本次模拟器和管理器。
3. 离线新装、重复安装、0.9.0 → 0.9.1 升级保留设备/任务和个人 USER.md，托管 Skill 完整且绑定正确。
4. 离线 smoke 禁止 release transport、把外部 HTTP 代理指向关闭的回环端口、启用 UV_OFFLINE，同时保留本机管理器连接；`update check` 必须返回离线更新提示且不联网。
5. 更新工作进程、回退、源安装恢复和任务身份保留分别有结果。如果宿主禁止独立进程创建，应如实报告该阻塞；不得直接启用 `--expect-process-block` 把正常升级失败计作成功。
6. 重算安装器/ZIP 摘要，保存构建与 smoke JSON、日志及清理结果；最后再由主流程检查候选 UI 和 Skill 与源码一致。

浏览器视觉与操作验证见主流程记录。本机静态检查、模拟器 smoke 和 Windows pytest 都不替代真实 CTP 设备适配，也不替代真实 Claude 工具调用审计。

## 6. 两轮候选的边界与当前结果

第一轮输出 `dist/v091-acceptance-windows/`，证据 `.test-state/windows-candidate-091-20261026-011602/`。它已通过冻结受管测试、离线新装/重复安装/0.9.0 升级、release 与 bootstrap smoke。其 ZIP 摘要为 `01e62f51e7eb978552fc0471d51dfe553690c2a15bb7a7368fa981dc7db480ca`，安装器摘要为 `dd888d1b61f9ce4ac16e2b36ca04b5c8cf6f2c30b1f681fd491e8db14b108c4a`。随后 Skill 补充了准确的等待/取消用法和新 UI 路径，因此这轮只保留验收证据，不作为最终交付。

第二轮输入包含上述 Skill 修正，使用新目录 `dist/v091-final-windows-20261026/`，证据 `.test-state/windows-candidate-091-20261026-012146/`。目录中的“final”是当时构建名称，不代表包含后续修复。两轮没有在同一个同版本安装根互相覆盖。

| 第二轮历史候选 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-windows-x86_64-setup.exe` | 38,422,592 | `133e7549e8c465f1cb4eb626e9fe6c44c6d475bd781e07e1b9947dbac3b74ade` |
| `remote-mng-0.9.1-windows-x86_64.zip` | 30,379,790 | `bd02b26e4c02f8200987254bc667a534c0d03f36066a406c9d0ae8f9be5bcaa8` |
| `remote_mng-0.9.1-py3-none-any.whl` | 336,454 | `8fe912a8faa9dfd8947f59b5928a8b807c275d84590c057e89e7a48bb0b5cf1a` |

第二轮构建前后源文件摘要一致；独立重算 803 个 manifest 文件摘要。全部 21 个网页、Skill 与 helper 资源在当前源码、ZIP 和 wheel 中逐字节相同，`runtime-info` 确认为 frozen 0.9.1。结果见 `artifact-verification.json`。

第二轮冻结 SSH/Telnet 受管测试、离线安装、release 和 bootstrap smoke 通过，包括新装、重复安装、0.9.0 升级，原管理器 PID/任务/个人 USER.md 保留、托管 Skill 验证，以及禁止外部 release transport 的离线检查。正常 update-worker 与 source-update-worker 均在下述独立进程预检处失败，整轮 runner 记录为 `completed_with_failures`，没有将它们改记为通过。所有 worker 已终止并清理；原始失败记录仍保留。

### 当前 Windows 宿主的更新工作进程限制

第一轮正常模式 `smoke_update.py` **没有通过升级验收**。原始更新记录显示：`update_blocked` → `independent_process_unavailable`，`spawned: false`、`winerror: 5`、`errno: 13`、`process_context.in_job: true`，且 `automatic_bypass: false`。这是当前执行进程处于 Windows Job Object 且独立启动被拒绝的直接观测，不能据此推断所有 Windows 环境都不支持更新。

保护证据：终态 `blocked`、`installation_changed: false`；事件未进入 quiescing/activating/verifying/recovering；当前版本指针和 Skill 仍为 0.9.0；`update-smoke-history` 任务仍在；没有 maintenance gate。该 smoke 在升级前主动停止旧管理器，检查后其 descriptor 仍不存在，因此没有“保留运行 PID”的结论。清理记录确认本次 worker 已停止。证据为第一轮的 `update-blocker-summary.json`、`update-blocker-protection.json` 与 `worker-smoke-result.json`。

没有绕过预检、替换进程宿主或把 `--expect-process-block` 当作正常升级成功。前台离线安装器实际通过与独立更新 worker 的失败分开记录。

构建日志另有两个非失败提示：uv 跨盘无法硬链接，自动改为完整复制；PyInstaller 的可选 `tzdata` hidden import 未找到。当前项目没有 `ZoneInfo`/命名时区调用，冻结 runtime 与受管测试已运行；没有为了消除提示而随意增加依赖。构建机隔离环境实际使用 hatchling 1.32.4。

## 7. 更新目标修复后的 Windows 候选

第三轮目录：`dist/v091-fixed-windows-20261026/`；证据：`.test-state/windows-candidate-091-20261026-090201/`。这轮包含更新目标识别修复和已冻结的异步交互改动，构建耗时 43.27 秒，前后源码摘要没有变化。后续发现设置页简介仍提到已迁移的前台模板，因此此包作为完整验收过的修复候选保留，等待统一文案修正后在新目录重建，不能覆盖本轮证据或称作最终用户交付。

| 修复候选 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-windows-x86_64-setup.exe` | 38,425,629 | `911f813f15140656caf85b772e69d0ee2c46ec3612daca5143793cd3108bcbdc` |
| `remote-mng-0.9.1-windows-x86_64.zip` | 30,381,447 | `d279b4cdbe40f3d7d58417a208a1ef11d17543dacaacfa4c6bbd0ff4c7b69359` |
| `remote_mng-0.9.1-py3-none-any.whl` | 338,002 | `9f3b8b0e7687cb45abe2911a5dec07b1783fc61f46687733006e837721ca85b8` |

安装器和 ZIP 的摘要及校验文件一致；安装器嵌入包摘要与 ZIP 一致。逐项校验 803 个 manifest 文件，21 个网页/Skill/helper 资源在 ZIP、wheel 和本轮构建输入中逐字节相同；wheel 内 `updates.py`、`installer.py` 与修复源码相同。记录为 `artifact-verification.json`。

| 本轮制品检查 | 结果 |
| --- | --- |
| 冻结 SSH/Telnet 受管测试 | 通过，9.89 秒；模拟器预检、执行、稳定去重、日志和 JSON/JUnit 报告，包含正确识别失败 verdict；结束后停止本轮管理器和模拟器 |
| 离线安装器 | 通过，49.56 秒；新装、重复安装、实际 0.9.0 → 0.9.1，保留目录、任务、USER.md，验证 Skill；外部 release transport 禁用、HTTP 代理指向关闭回环端口 |
| release smoke | 通过，35.25 秒；稳定入口、Git Bash/Skill 参数边界、资源/加密/控制台、SSH 退出码、SFTP 校验传输、Telnet 去重及兼容回退 |
| bootstrap smoke | 通过，57.97 秒；新装与既有安装升级完整流程 |
| 独立版 update worker | **未通过**，37.41 秒；正常模式遇到独立管理器创建预检阻塞 |
| uv source update worker | **未通过**，37.56 秒；正常模式完成独立 worker 接棒后，在独立管理器创建预检阻塞 |

两项 worker 的原始记录均是 `update_blocked` / `independent_process_unavailable`，`winerror: 5`、`errno: 13`、`process_context.in_job: true`、`spawned: false`，`installation_changed: false`，没有 maintenance gate。独立版版本指针与 Skill 仍为 0.9.0；uv 环境的实际 METADATA 与 Skill 仍为 0.3.99。未调用绕过参数。两个 smoke 清理已结束，没有保留活动更新。对应证据：`worker-blocker-evidence.json`、`worker-retained-versions.json` 和产物目录的两个 worker smoke 结果。runner 总结果明确为 `completed_with_failures`，不将保护性阻塞写作正常升级通过。

本轮 runner 在启动任何构建/安装前，根据调用进程原始个人目录解析真实默认安装、Skill、USER.md 和 `.local/bin` 的 rmg 启动器；只读保存全部文件 SHA-256，不跟随链接。无论验证是否成功，均在 `finally` 再采集并比较。初始结果为未验证，变化或无法核验会导致失败。实际结果为 `verified_unchanged`、差异空列表：默认独立版仍不存在，默认 Skill 的 10 个文件及已有 `rmg.exe` 启动器摘要均未变。证据：`default-install-before.json`、`default-install-after.json` 和 `results.json`。仅测试目录产生安装与更新记录，未连接 VPS。

## 8. 第四轮历史文案候选

最终文案版目录：`dist/v091-reviewed-windows-20261026/`；证据：`.test-state/windows-candidate-091-20261026-090930/`。仍为 **0.9.1 本地预发布候选，未发布 GitHub**。

相对第三轮全部构建输入的摘要变化，恰好只有 `src/remote_mng/assets/dashboard/app.js`、`src/remote_mng/assets/dashboard/console.js`。直接比较两轮 ZIP 中的原文件，变化仅为设置页简介与两条已知默认诊断的中文解释/调用点；未知诊断原文保留。差异存入 `reviewed-input-diff.txt`。构建前后源码摘要一致，构建耗时 41.19 秒；没有改动更新、安装器或工作进程实现。

| 第四轮制品 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-windows-x86_64-setup.exe` | 38,425,497 | `946d719f239cb11522004f39c42e5ad5820c0dfe66b4537a5299d9716f7e3d64` |
| `remote-mng-0.9.1-windows-x86_64.zip` | 30,382,182 | `9538c4e8e523de59dc8c45745bfb474c41cfa6399db22ae81c35137a32dcdcb2` |
| `remote_mng-0.9.1-py3-none-any.whl` | 338,270 | `91b51c6703836265ab706e2067afd1658b118263bc7bfcd6e555856992080e18` |

本轮检查全部通过：

- frozen runtime 为 0.9.1；安装器嵌入包、ZIP、wheel 与各自校验文件摘要一致，803 项 manifest 文件通过，21 项网页/Skill/helper 资源与构建输入一致，wheel 的更新目标修复代码一致。
- 冻结 SSH/Telnet 受管测试通过，9.86 秒，验证预检、执行、去重、证据和 JSON/JUnit 报告。
- 离线安装器新装、重复安装及实际 0.9.0 → 0.9.1 升级通过，54.44 秒；保留任务和 USER.md，验证 Skill，禁止外部 release transport，使用关闭的回环 HTTP 代理。
- 真实默认安装、10 个 Skill 文件及既有启动器前后摘要相同，`verified_unchanged`、差异 `[]`。

本轮 runner 为 `passed`，含义仅是上述受控刷新检查通过。因为输入仅有这两处前端文案修改，没有重复第三轮已经执行过的 release、一般 bootstrap 和两个 worker 全链；它们的原始结果保持独立。特别是 Windows Job Object 宿主下独立管理器启动被拒绝这一限制仍存在，不能因刷新检查通过而把 Windows 在线 worker 升级改记为成功。

第二轮历史候选的构建/摘要、6 项 smoke 终态，以及第二次 Windows 全量摘要、ruff 和 JS 语法结果，已另存 `.test-state/platform-results-20261026-i_r19o4u/` 中的 `windows-*` 子目录。归档共包含 32 份跨平台结果，逐份重算 SHA-256 与原件核对；原件与失败记录均保留。归档清单为 `archive-manifest.json`。这份归档仍不包含后续生产目标修复的新制品，Linux 安装与隔离复验另见 [Linux 验收记录](acceptance-linux-20261026.md)。

## 9. 当前前端收尾交付候选

目录：`dist/v091-final-ui-windows-20261026/`；证据：`.test-state/windows-candidate-091-20261026-221304/`。版本仍为 **0.9.1 本地预发布候选，未发布 GitHub**。本轮包含实际 UI 验收后互审通过的行为修复：常用操作保持所选目标、任务切换隔离日志与迟到响应、配置操作局部反馈及焦点、已知状态文案，以及测试页按需刷新设备/模板引用而保留草稿和原修订号。

以第四轮全部构建输入摘要为基线，实际变化恰好为 `app.js`、`console.js`、`testing.js` 三个已批准文件。构建开始前另外记录了这三个 JS 与三份互审行为测试的摘要，见 `.test-state/final-ui-frozen-inputs-20261026.json`；完成后六份文件均未变化。整个构建输入的前后摘要也一致，构建耗时 75.34 秒，没有修改生产源码或依赖版本。

| 当前制品 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `remote-mng-0.9.1-windows-x86_64-setup.exe` | 38,428,937 | `003b426004c12c9e754ec65153ef82ff073994d72442e289beb5a3d25edc1b95` |
| `remote-mng-0.9.1-windows-x86_64.zip` | 30,384,556 | `cf9acbc34b8688391dd268ac827b21f8356f917825d5b77a3f482ce02a836139` |
| `remote_mng-0.9.1-py3-none-any.whl` | 340,647 | `4bec1f75c516fd7bb99ffdfb54066b199f8e5b602a1efa4cdcc21cce2ea825ad` |

关键复验通过：

- runtime 为 frozen 0.9.1；安装器嵌入 ZIP、各制品和校验文件摘要一致。803 个 manifest 文件校验通过；全部 21 项网页、Skill、Helper 资源在源码、ZIP、wheel 中一致；更新目标识别修复代码仍一致。
- 用于重启 GUI 的 `dist/v091-final-ui-windows-20261026/onedir/rmg/rmg.exe` 所在目录也逐项核对全部 803 个文件，匹配 ZIP manifest。可执行文件 SHA-256 为 `b614ce60db9f572eb35116da6ae8a3924c3175cd812aeacb4ee73c47bf403572`。证据为 `onedir-and-freeze-verification.json`。
- 冻结 SSH/Telnet 模拟器测试通过，10.25 秒：预检、提交、稳定去重、日志及 JSON/JUnit 报告；SSH 得到 pass，故意失败的 Telnet 测试得到 fail。管理器和模拟器随后清理，未连接真实设备。
- 离线安装器关键复验通过，52.89 秒：独立目录新装、重复安装及实际 0.9.0 → 0.9.1 升级；保留任务、USER.md 和适用的管理器 PID，核对 Skill。新装和升级显式指定 home、install-dir、claude-dir；其中一次重复安装刻意省略路径参数，以验证从隔离 CLAUDE_CONFIG_DIR 内的既有 Skill 绑定找回同一安装，HOME/USERPROFILE 等仍指向测试目录。外部 release transport 禁用，HTTP 代理指向关闭的回环端口。
- 真实默认安装、托管 Skill、个人扩展及默认启动器前后摘要一致，`default_installation_check: verified_unchanged`，差异 `[]`；子进程继续使用独立个人目录、状态目录与 PATH。

本轮有限刷新结果为 `passed`。没有重复 release、一般 bootstrap 或两个更新 worker 全链；第三轮已记录的 Windows Job Object 独立启动限制仍有效，未绕过、未改记成功。本轮包含前端行为修改而非只有文案；runner 的范围说明已据此更正，原始执行结果完整保留为 `results-original.json`，没有更改任何检查结果或制品身份。

实际 GUI 路径由主验收流程使用上述 onedir 验证，本节的模拟器与安装结果不替代浏览器交互验收、真实 Claude 工具调用或真实 CTP 设备适配。

为最终 U10 浏览器验收另外准备了 `.test-state/console-update-ui-final-20261026/`：使用本节同摘要安装器单次安装至新的独立目录，显式绑定 home、install-dir、claude-dir；确认 frozen 0.9.1、standalone、offline/preview，并启动该安装的本地管理器，未自动打开浏览器。URL 仅写入私有 `evidence/ui.stdout.json`；`fixture-result.json` 记录安装、runtime、更新状态及默认目录前后摘要检查，默认文件差异为 `[]`。这项准备不覆盖旧 U10 fixture，也不代表 U10 浏览器旅程已通过。

2026-10-27 已另外完成该 final U10 的真实浏览器操作：页面显示独立安装包、离线/预览通道、本地来源，以及 CLI/管理器/Skill 0.9.1；没有联网检查按钮。导出、文件选择导入、自动备份恢复、设备配置增删与测试选项同步也已实际验证。证据和截图见[控制台报告](acceptance-console-20261026.md)。它们只补充 UI 路径，不覆盖上面的 Windows worker 阻塞，也不将手机视口当成真实 200% 缩放。
