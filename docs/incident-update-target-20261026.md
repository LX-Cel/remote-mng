# 更新目标识别修复（2026-10-26）

## 原因与影响

验收时发现两处问题叠加：源码更新 smoke 没有为每次调用固定安装根和 Claude 目录；生产 `updates._context` 在非 frozen 的 Python/uv CLI 中，也会先读取系统默认独立版安装标记。若机器同时安装了独立版，当前源码/uv 更新就可能被识别成那份独立版，并采用标记中的 Claude 目录，而非 `CLAUDE_CONFIG_DIR`。显式 `--claude-dir` 本身没有被标记覆盖；遗漏该参数或依赖环境变量时会暴露此问题。

WSL 验收因此意外将默认独立版及托管 Skill 从 0.8.0 更新为本地 0.9.1 测试包。主验收流程已恢复程序和 Skill 到 0.8.0，并核对用户配置和数据库未变。原始安装元数据完整字节没有事前快照，不能宣称逐字节恢复全部旧元数据。测试版本被单独保留，不再作为默认版本。证据：`.test-state/accidental-source-update-20261026/`。

Windows 对应 smoke 的记录只指向独立测试目录，并在创建独立管理器的预检处终止，未进入安装切换。只读检查时默认独立版根不存在，默认 Skill 文件修改时间仍为 2026-09-13；没有事前文件摘要，不能将时间戳表述为前后全字节比对。证据：`.test-state/windows-candidate-091-20261026-012146/default-install-readonly-audit.json`。

## 修复后的目标选择

| 调用入口 | 未指定 `--install-dir` 时的目标 |
| --- | --- |
| Python、uv、源码 CLI 或其控制台 | 当前解释器的 `sys.prefix`；不读取默认独立版标记，保留传入或环境选择的状态/Claude 目录 |
| 安装在 `versions/<version>/` 内的 frozen CLI | 从自身可执行文件位置识别独立版根，复用该安装已有上下文 |
| 安装器 | 明确表示安装意图；优先发现经过完整性验证的自有 Skill 绑定，否则采用平台默认独立版目录 |
| 显式 `--install-dir` | 使用明确指定的根；直接给出的 `--home`、`--claude-dir` 优先于安装标记 |

源码 checkout 和不受支持的普通 Python 环境仍不能被自动替换成独立版；更新预检会返回原有 `source_installation` 阻塞。受支持的 uv 环境继续使用其独立更新工作进程与回退机制。

这项修复确定程序安装归属，不会替用户新建独立的状态库或 Claude 配置目录。多份程序仍可能由用户配置为共享同一 `RMG_HOME` 或 Claude 目录；测试必须继续明确设置独立路径，不能把程序目标修复当成全局状态隔离。

先前针对默认独立版生成的计划，不能从修复后的源码/uv 隐式上下文直接启动：安装根不一致会返回 `invalid_update_plan`。应重新检查当前安装，或在明确要管理另一份安装时显式指定其根；修复不会自动迁移或重放旧计划。

smoke 的隔离修复与生产目标修复分别验收。前者补齐全部安装根/Claude 目录参数、校验返回路径，并在任何选择越界时停止；后者通过真实临时独立版标记与独立 Python 前缀验证，不依赖用户的任何默认安装。

## 验证与交付限制

新增 `tests/test_update_context.py` 覆盖源码、uv、普通 Python 的 status/check/start，直接参数和环境目录选择、显式独立版管理、frozen 安装根、安装器默认选择、旧计划拒绝，以及无关损坏标记隔离。只替换版本发现和 worker 创建边界，不执行真实安装。

Windows 更新、源码更新、分发、安装器、bootstrap、CLI、控制台兼容/API 和 smoke 隔离单测共 **417 passed**，无跳过或 warnings summary；相关 ruff 检查通过。证据：`.test-state/update-target-regression-20261026-085158/`。随后补强自定义 frozen 根和首次空目录安装的覆盖，最终目标识别文件 **12 passed**，证据 `.test-state/update-target-regression-20261026-085449/`。两次结果有重叠，不累加；这些回归不代替重新构建后的冻结制品验证。

前两轮 Windows 本地 0.9.1 候选没有包含本修复，保留其摘要与历史验收记录，不作为修复后的交付。第三轮在 `dist/v091-fixed-windows-20261026/` 重新构建并验证修复；第四轮 `dist/v091-reviewed-windows-20261026/` 包含文案修正；实际 UI 收尾后，第五轮 `dist/v091-final-ui-windows-20261026/` 为当前交付候选。这三轮均通过冻结测试、离线新装/重复/0.9.0 升级及真实默认安装/Skill/启动器前后摘要核对。第三轮两个正常 worker smoke 因当前 Job Object 宿主的独立进程创建限制而失败；后两轮仅修改批准的前端文件，没有重复 worker 全链。详见 [Windows 验收记录](acceptance-windows-20261026.md)，不能将保护性阻塞或有限刷新检查通过计作正常在线 worker 升级成功。
