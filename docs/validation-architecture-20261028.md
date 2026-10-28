# v0.9.5 原理说明与制品验证

本轮更新 README 的工作原理和实现框架，运行代码仅调整版本号。技术说明来自当前源码核对，不把历史设计、模拟器协议或尚未完成的真实设备适配当作已实现能力。

## 文档核对

| 说明 | 当前源码依据 |
| --- | --- |
| CLI/MCP 使用认证本地 RPC，网页使用同一管理器的独立 UI API | `client.py`、`daemon.py`、`mcp_server.py`、`dashboard.py` |
| 管理器持有持续连接，输入控制权共享，CLI 结束不关闭会话 | `core.py`、`session_shell.py` |
| 独立 exec、持续 session、远端 job 和本地受管 test 生命周期分别处理 | `core.py`、`jobs.py`、`testing.py` |
| helper 使用独立命令连接，安装时探测与原子替换，不向当前应用前台注入 Shell 指令 | `jobs.py`、`transports.py` |
| helper 监督进程使用 setsid、忽略 HUP、stdin 接 /dev/null，并在远端记录请求与退出证据 | `assets/job-helper-v1.sh`、`assets/job-storage-v1.sh` |
| 配置 JSON、SQLite 记录与有界日志、临时凭据、重启后的未知状态 | `config.py`、`store.py`、`credentials.py`、`testing.py` |
| 技术栈及独立打包方式 | `pyproject.toml`、`uv.lock`、`scripts/build_release.py`、`packaging/` |

原理章节经独立审阅；修正了图中 helper 通道易被误认为复用当前终端、测试会话易被误认为附着任意人工前台、标准输入表述不精确三处问题。README 内相对文件链接和章节锚点已核查；版本文件及锁文件保持一致。

本轮没有新增应用行为测试。运行逻辑未改变，不把 v0.9.4 的 120 次浏览器导航及 93 项前端测试算作本版重新执行的结果；那些记录仍在 [v0.9.4 验证记录](validation-topbar-20261027.md)。

## 安装包验证

两平台均从冻结的最终 README 和源码构建，核对最终 wheel/冻结程序中的 README 元数据、版本、资源及归档 manifest。升级基线是实际发布的 v0.9.4 ZIP，已再次将其大小和 SHA-256 与 GitHub Release 元数据核对一致。所有验收使用独立目录和本机回环服务。

| 验收 | Windows | Linux / WSL |
| --- | --- | --- |
| 离线首次安装、重复安装、v0.9.4 升级 | 通过 | 通过 |
| 裸命令 rmg / remote-mng、状态目录绑定、显式 --home | 通过 | 通过 |
| rmg ui 启动本地管理器与控制台响应 | 通过 | 通过 |
| 冻结程序 SFTP 上传下载、目录浏览与请求去重 | 通过 | 通过 |
| 冻结程序 SSH/Telnet 交互测试模拟器 | 通过 | 通过 |
| 最终资源、源码、版本与完整 README 元数据一致性 | 通过 | 通过 |
| 默认安装、Skill、配置前后快照 | 无变化 | 无变化 |

Windows 命令检查使用隔离子进程 PATH，不写真实用户 HKCU PATH；Linux 使用独立 HOME 和安装目录。最终资产随 Release 提供 SHA-256 与 `release-validation.json`，关联实际源码提交。制品由本地 Windows 与 Linux/WSL 构建，不代表 GitHub Actions 已通过。

Linux x86_64 包要求 **glibc ≥ 2.39**。未修改的浏览器布局和自动更新 worker 路径本轮未重复验收；真实浏览器 200% 缩放、当前 Windows 宿主下正常自动更新 worker，以及真实 CTP 设备适配继续保留原有验证边界。
