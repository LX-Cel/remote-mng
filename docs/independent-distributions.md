# 独立发行、同步和回退

核心、扩展和发行清单可以分别维护。核心仓库只提供通用协议和构建工具。扩展各自发布版本化的 `.rmgx`。发行仓库只需要保存自己的 `distribution.yaml`、`distribution.lock` 和构建说明。下载到的核心 ZIP、配套 VSIX、扩展包和签名私钥都不放进源码仓库。

Windows 的深层缓存仍可使用显式密钥和 Windows OpenSSH Agent。若 PyWin32 图形组件的完整路径达到 260 个 UTF-16 代码单元，打包程序会跳过 Pageant 窗口探测，避免加载时退出。依赖 Pageant 的设备请使用较短的程序缓存路径。

## 首次构建

下面以 `lab-tools` 为例。在一个新目录旁准备已核验来源的构建输入。运行 `rmg distribution identity` 可以区分当前程序版本、发行版本和扩展 API。从源码打包时，先提交核心、构建脚本、依赖清单和配套插件的修改。VSIX 使用的共享终端脚本、样式和许可证也参与来源检查。构建需要带有 `extension_api`、`revision` 和完整文件清单的上游独立 ZIP。早期未提供这些字段的安装包不能直接重组。

```sh
rmg distribution init lab-tools --source offline
git -C lab-tools init
rmg --json distribution sync lab-tools \
  --core "$WINDOWS_ZIP" --core "$LINUX_ZIP" \
  --extension "$NOTES_PACKAGE" --extension "$ENDPOINT_PACKAGE" \
  --vscode "$CORE_VSIX"
rmg --json distribution verify lab-tools
rmg --json distribution build lab-tools
```

只需要一个平台时只传一个 `--core`。不需要 VS Code 时省略 `--vscode`。输入文件要与发行目录处于同一卷，建议在固定的相邻目录还原输入。清单保存相对路径，锁文件固定版本、源码提交、平台摘要、扩展摘要和权限。不同平台需要使用相同核心版本和提交。`verify` 只读检查当前输入，不执行扩展和候选程序。

发行维护者在加入或替换扩展时须核对源码和锁文件中的权限差异。签名发行安装后会按发行清单启用内置扩展的已声明权限，用户在本机禁用的扩展保持禁用。需要由个人逐项授权时，使用独立扩展包安装，更新时也要明确批准完整权限集合。

第一次初始化在构建者状态目录的 `signing/发行标识.key` 保存 Ed25519 私钥。也可以在初始化和构建时指定 `--signing-key`，使用仓库外已有的 32 字节原始私钥文件。妥善备份并限制访问。发行清单只有公钥。发布者必须单独核对上游摘要与来源，锁文件只记录已经选择的内容。身份、来源或签名公钥发生变化时使用新的发行与独立目录。

## 安装与分发

`build` 默认在发行目录的 `dist/` 产生独立程序 ZIP、项目 Skill ZIP、可选 VSIX、摘要、签名与索引。`--out` 可指定发布暂存目录。每个发行独占一个下载目录。只对外提供已验证的发行资产，不发布构建目录、私钥、状态或历史记录。

在与输入匹配的上游源码检出中，用带 `bundle` 依赖的 Python 运行以下命令，可额外生成当前平台的离线安装器。其他平台在各自原生构建机执行，使用相同输入，核对所嵌 ZIP 的摘要。

```sh
uv sync --frozen --group bundle
uv run --frozen --group bundle rmg distribution build "$RELEASE_PROJECT" --installer --out "$OUTPUT"
```

合并两个原生构建机的输出时，先逐字节比对通用文件，再放入各自的安装器、摘要和签名。以当前锁文件核对准备发布的目录，验证过程不需要私钥，也不运行候选程序。

```sh
rmg --json distribution verify lab-tools --artifacts "$OUTPUT" --require-installers
```

每个平台都应出现一套已签名的安装器。只提供程序 ZIP 时可以省略 `--require-installers`。检查会比对发行身份、锁定输入、版本索引、程序、Skill、可选 VSIX 和目录中该版本的安装器。签名索引中的 `lock_sha256` 固定整份锁文件。每个安装器须同时提供 `.sha256`、`.sha256.sig` 和 `.json`，后者把安装器绑定到本次签名索引。安装器只能从锁定的核心提交构建，构建脚本、源码及依赖清单必须保持干净。缺包、混入不同版本的当前索引或修改摘要都会阻止验收。核对清单后仍需在各目标平台实装验证。

1. 核对首次取得的离线安装器、独立 Skill 和 VSIX 的发布者及摘要。安装器支持原有的 `--home`、`--install-dir` 及 `--agent claude-code` 等参数。普通使用者也可以单独选择项目 Skill。
2. 示例发行默认使用 `rmg-lab-tools` 与 `remote-mng-lab-tools` 两个命令名、独立安装目录和独立状态目录。执行 `rmg-lab-tools --json distribution identity` 检查运行身份。不要让不同发行共用状态目录。原有 `rmg` 仍指向原程序。
3. 项目 Skill 解压到项目的 `.claude/skills/` 下，目录名为 `remote-mng-lab-tools`。Agent 应按 Skill 内给出的入口调用，先确认身份和版本。缺少程序时，经授权后由 `scripts/rmg.sh --prepare` 按固定摘要准备对应版本。完全离线时用 `--prepare --offline ZIP绝对路径 SHA256`。程序与 Skill 各自拥有独立缓存。维护 Skill 使用包内的 `scripts/skill-update.sh` 和更新指引。
4. VSIX 使用独立的插件、命令、视图和设置标识。选择安装目录时，编辑器先核对安装记录和发行身份。可以与原版并存，业务操作仍由同一个选定管理器处理。

| `--source` 取值 | 更新方式 |
|---|---|
| `offline` | 默认。只读取已提供的本地包，不查询在线版本 |
| `file:///绝对目录` | 读取目标系统的本地绝对目录，例如 `file:///D:/tools` 或 `file:///srv/tools`。跨平台分发可改用 HTTPS 或完整离线安装器 |
| `https://example.org/releases/tools` | 只访问指定的静态目录，不允许 URL 内嵌凭据。HTTP 仅允许本机回环测试 |
| `github:owner/repository` | 按 GitHub Release 标签 `vX.Y.Z` 和最新稳定发布读取资产。要求程序可以直接访问发布资产 |

在线与目录更新会核对签名、身份、版本、平台和摘要，失败时不会切换到其他来源。公开索引最后发布。无程序时独立 Skill 使用本机 OpenSSL 3 校验签名，缺少验证工具时请从可信渠道核实离线包和摘要。只有明确授权后才安装、更新或回退。

## 同步一项变更

```sh
rmg --json distribution sync lab-tools --version 1.0.1 --extension "$NEXT_NOTES_PACKAGE"
rmg --json distribution verify lab-tools
rmg --json distribution build lab-tools
rmg --json distribution sync lab-tools --version 1.1.0 \
  --core "$NEXT_WINDOWS_ZIP" --core "$NEXT_LINUX_ZIP" --vscode "$NEXT_CORE_VSIX"
```

- 每份发行最多使用 64 个扩展。`sync` 写入前检查合并结果，根据扩展 ID 增量替换，保留其他扩展。要移除时明确指定 `--remove-extension ID`。更新核心需提供原有各平台的完整集合。未列入本次更新的包发生变化会阻止同步。
- 如果手工编辑清单，增加发行版本并用 `distribution lock` 重新检查、固定输入。提交前复核两个文件的差异，尤其是新增权限与目标平台。已有版本不可覆盖成其他内容。
- 仅更新扩展也要用当前构建器重建 Skill。构建器兼容旧模板中 Windows 解压的固定前缀，会改为按实际目录名截取。遇到无法识别的模板会停止，不能直接复用旧 Skill。
- 可选的 VSIX 要从与核心相同的提交打包。同步时会核对插件身份、独立发行协议和提交，版本号相同也不能混用。早期未写入提交标记的核心与插件只能配对使用，构建器会检查其独立发行模块，无法证明历史插件的提交。
- 升级上游时，先在单独的核心检出中同步所选提交并构建对应平台包，或取用经验证的发布包。对新版运行各扩展的 `extension test`，再同步清单、安装验证和标记发行版本。扩展 API 不匹配时保留旧版，先在扩展仓库适配。以上操作不需要向上游合并扩展代码。

## 升级与回退

```sh
rmg-lab-tools --json update check
rmg-lab-tools --json update --plan-id "$PLAN_ID" --wait
rmg-lab-tools --json update status --id "$UPDATE_ID"
rmg-lab-tools --json update rollback --to-version 1.0.0 --wait
```

离线升级重新运行新版完整安装器。更新与回退沿用原管理器的会话收尾和恢复规则，可能结束该安装中的活动会话。先确认目标和影响，按更新编号查询原结果。程序、内置扩展和已绑定的托管 Skill 应一起核对，个人设置和用户指引留在本机。项目内的 Skill 与 VSIX 由各自安装入口更新或回退，不能假设程序切换时已经改写了项目或编辑器。

验收时同时查 `distribution identity`、`extension list` 和 `server status`，复测至少一个真实动作。检查锁定的核心提交、各扩展摘要、工作流预览、权限、历史回执和本地设置。不要对已经执行过的设备操作重复提交。

相关参考有[扩展开发与运行](extensions.md)、[更新与恢复](updates.md)和[安装说明](distribution.md)。
