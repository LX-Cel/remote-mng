# 目标、认证与管理进程

以下 `rmg` 表示 SKILL.md 指定的 CLI 入口。`TARGET` 和其他大写占位符替换成已确认的实际值。文档模板不代表用户已授权这些地址或命令。

## 选择环境和已有目标

```sh
rmg --json target list
rmg --json target get TARGET
rmg --json server status
rmg --json target check TARGET
```

`target get` 在本机读取设备定义、认证引用可用性、`revision`、`target_generation` 和 `target_config_fingerprint`。检查指定身份时，给 `target check`、`target inspect`、`target inspect-start` 加 `--expected-generation GENERATION --expected-fingerprint FINGERPRINT`。启动诊断回执丢失时用 `target inspect-request TARGET REQUEST_ID` 只读查询。Helper 的 `health`、`storage`、`install` 支持 `--revision REVISION --expected-generation GENERATION`。身份冲突时先重新核对设备。

Windows 原生、WSL 和 Linux 分别使用其自身的用户目录、SSH 配置与管理进程。默认状态目录是该环境用户的 `~/.remote-mng`；可用 `RMG_HOME` 或每次一致的绝对 `--home` 指定其他目录。进入另一个项目不会自动切换目标配置；每次明确选择目标。

需要跨窗口或在预览后沿用用户的设备选择时，用 `target list --with-identity`，MCP 使用 `target_list(with_identity=true)`。保留同一快照中的 `target_generation` 和 `target_config_fingerprint`，提交前核对并按操作契约传入。若 `binding_state` 为 `unavailable`，停止选择并重新核实，勿仅凭设备名重试。

新任务按同一清单的 `workflow_actions` 筛选。常用命令用 `exec`，后台作业用 `job`，前台用 `session`，取文件用 `download`，接收文件用 `upload`。`test` 需再核对指定测试的 `runnable_targets`。筛选不能替代预检、授权或资源锁，不得把已指定的任务改发给其他设备或本机。

`target list` 等常规调用可按需启动管理进程，`server status` 本身不启动它。若返回 `daemon_unreachable`、`stage: startup` 和 `business_input: not_sent`，本次业务尚未派发。先用 `server status` 核对原管理器是否就绪，不要并行启动。若宿主限制独立子进程，出现 `daemon_start_failed`，让开发者在独立终端用同一 CLI 入口运行 `server start` 预启动，再继续任务。不要为普通远端错误反复重启管理进程，重启会断开共享的交互会话；受管作业仍保留远端记录。

**如果 `error.details.reason = process_breakaway_not_permitted`，立即停止本轮启动尝试。** 这是 Windows 宿主的进程限制，不是远端连接故障。不得循环 `server start`，不得换成后台 `server run`，也不得尝试 `cmd /c start`、计划任务、WMI 或关闭沙箱来绕过限制。报告本地管理进程需要从宿主外的独立安装/启动入口预启动；在用户或已授权的独立安装流程完成此前置步骤后，用同一 `RMG_HOME` 的 `server status` 验证，再继续任务。预启动尚未完成时，远端业务未派发；保留现状，不捏造业务失败，也不要把自己的排障命令当作任务完成。

## 设备分组

在一个管理器中，Agent 和设备页共享分组。先读分组 `revision`、`groups` 及 `members`。用设备名筛选部署或终端目标时，核对具体连接别名。组里可能有多个节点，一个分组名称不能确定执行目标。

```sh
rmg --json target group list
rmg --json target environment TARGET
```

使用核对过的 `GROUP_ID`、分组 `REVISION` 和目标的 `target_generation`。创建时 `--target TARGET GENERATION` 可省略，创建和移动均可重复传它来选择多条连接。移回“未分组”时用 `--ungrouped` 作为移动目的地。

```sh
rmg --json target group create "组名" --revision REVISION
rmg --json target group rename GROUP_ID "新组名" --revision REVISION
rmg --json target group move --to GROUP_ID --target TARGET GENERATION --revision REVISION
rmg --json target group dissolve GROUP_ID --revision REVISION
```

解散会将该组的连接移回“未分组”。遇到 `group_conflict` 或 `target_binding_changed` 时读取新快照和目标代次，再核对是否仍应操作同一个组和节点。回执丢失时先核对现有分组与成员，避免重做已生效的更改。成功后向用户报告分组名称和有关连接。

## 迁移或分享设备

用 `target export TARGET [TARGET ...] --output FILE --json` 导出指定设备。用 `target import FILE --json` 预览，重名时可加 `--rename SOURCE=NEW` 或 `--skip SOURCE`，选项变化后重新预览。用户确认后在同一条命令加 `--apply --plan-id PLAN_ID --request-id REQUEST_ID`。回执丢失时保留原请求号、文件和选项。

导入后根据设备详情补齐本机凭据和路线，按用户意图再执行连接测试。通过导入新增的设备使用新身份，历史任务保留原绑定。

## 首次没有可用目标

用户已授权本地添加设备且给出别名、地址或命令时，直接用 `rmg --json target enroll 'ssh dev@board'` 或 `rmg --json target enroll 'telnet board 23'`。也可用 `target enroll --stdin` 读取一行 UTF-8 地址。不要把密码等秘密放进连接命令。命令只保存本地配置，不会登录。同一连接返回 `created=false` 和已有设备标识。若有多条匹配，先区分用户要用的目标。

跨端展示用 `display_name`，没有时显示 `name`。后续命令都用 `name`。用户要重命名时，用 `rmg --json target rename TARGET '新名称' --expected-generation GENERATION --expected-name '原名称'`。撤销时互换两个名称，保留原设备代次。收到 `display_name_changed` 时保留最新名称，先核对 `details.current_display_name`，不要自动替换。重命名不需要删除、重建、重新绑定或核对密钥。完整 MCP 对应 `target_enroll`、`target_rename`。

只在要设置独立文件账号、跳板机或特殊登录流程时准备配置文件。执行任务时只补齐影响授权、目标和结果且不能从项目查到的信息。不要索取对话中的密码或私钥。

```sh
rmg --json target save TARGET --file ./remote-target.json
rmg --json target save TARGET --file ./remote-target.json --revision REVISION --apply
```

第一条仅预览，默认拒绝同名覆盖。第二条使用预览返回的 `revision`。有 SSH 别名或登录命令时先用 `target ssh-preview 'ssh ALIAS'` 解析本机配置。局部修改用 `target patch TARGET --file PATCH.json --revision REVISION --expected-generation GENERATION`，核对后加 `--apply`。只有明确要替换完整定义时，才在预览和应用时都加 `target save` 的 `--replace`。替换时还须把预览返回的 `target_generation` 和 `target_config_fingerprint` 分别传给 `--expected-generation` 和 `--expected-fingerprint`，避免覆盖同名新设备。旧命令 `target add` 会直接替换同名目标的完整配置。

## SSH 配置模板

下面所有 `*_FROM_USER` 与 `/LOCAL/PATH/...` 都是待替换值。端口 22 仅是 SSH 默认值，实际非默认端口应明确写入。

```json
{
  "protocol": "ssh",
  "host": "HOST_FROM_USER",
  "port": 22,
  "username": "USERNAME_FROM_USER",
  "client_keys": ["/LOCAL/PATH/id_ed25519"],
  "known_hosts": "/LOCAL/PATH/known_hosts",
  "shell": "posix",
  "helper_dir": "~/.local/share/remote-mng"
}
```

常用字段：

- `password_env`：保存密码的环境变量**名称**；不保存其值。
- `passphrase_env`：加密私钥口令的环境变量名称。
- `client_keys`：本地私钥路径列表，支持 `~`。省略时保留默认密钥和 agent 行为，空列表关闭默认私钥文件加载。
- `known_hosts`：已核验的主机密钥文件；省略时使用该运行用户的 `~/.ssh/known_hosts`。
- `ssh_config`：要读取的 OpenSSH 配置文件路径列表；只支持底层实现具备的配置项，不等于系统 OpenSSH 的全部行为。
- `encoding`、`term_type`、`cols`、`rows`：终端编码与类型、初始尺寸，默认 `utf-8`、`xterm`、80、24。
- `connect_timeout`、`transfer_timeout`：连接和传输的超时秒数。
- `allowed_actions`：可选动作范围，使用 `check`、`exec`、`session`、`transfer`、`job`；不提供时不额外限制，空列表拒绝这些目标动作。遇到拒绝先核对现有授权，不以扩大配置绕过用户意图。
- `helper_dir`：持久作业辅助程序和记录的远端目录，须为绝对 POSIX 路径或以 `~/` 开头。

无登录步骤的 SSH 默认假设 `shell: "posix"`，Telnet 默认 `auto`；配置 `login_steps` / `login_flow` 时默认 `unknown`。实际远端不是 POSIX Shell 时明确设为 `unknown`，使用适合该设备的交互入口。`auto` 只用于新建独立命令通道的只读验证；逐条 `session exec` 仍需显式确认当前 Shell，不能借用另一连接的识别结果。

遇到 `host_key_untrusted` 时，按错误中的实际入口选择 `--route target`、`jump`、`transfer` 或 `transfer.jump`，逐个核对。通过跳板时先核实跳板。

```sh
rmg --json target hostkey probe TARGET --route target
rmg --json target hostkey trust PROBE_ID --fingerprint SHA256:VERIFIED --revision REVISION --confirm
```

当探测返回 `trusted=true` 时，沿用这个入口已核实的密钥。遇到 `identity_state=revoked` 时停止，不可批准。其余探测结果尚未受信。只有从服务器控制台或管理员等独立可信渠道核实同一主机、端口和指纹，且已获授权时，才执行第二条预览。核对后加 `--apply` 保存。原动作明确尚未派发时才可继续。结果不明时按原请求号查询。更换已有密钥须单独确认更换原因和新指纹，在预览和应用时都加 `--replace`。超时、设备身份或原信任文件变化时重新探测。禁止照抄探测结果自动信任、跨入口套用或关闭校验。

## Telnet 配置与传包入口

如果用户确认 `telnet IP` 后直接进入终端，主连接只需 `protocol: "telnet"`、`host`、实际 `port`；省略用户名、密码引用和登录步骤即可。控制台直接选择“无需登录（直接进入终端）”。不要补造 `root` 输入、密码或提权命令；设备决定实际身份。是否为 POSIX shell 仍需独立确认，无认证不代表允许向专用前台发送 Shell 脚本。独立 SSH 传包通道可有自己的认证。

```json
{
  "protocol": "telnet",
  "host": "HOST_FROM_USER",
  "port": 23,
  "shell": "unknown",
  "encoding": "utf-8",
  "login_steps": [
    {"expect": "login: $", "send": "USERNAME_FROM_USER"},
    {"expect": "Password: $", "send_env": "REMOTE_TARGET_PASSWORD"},
    {"expect": "ACTUAL_FINAL_PROMPT_REGEX", "timeout": 15}
  ],
  "transfer": {
    "host": "SSH_TRANSFER_HOST_FROM_USER",
    "port": 22,
    "username": "SSH_USERNAME_FROM_USER",
    "password_env": "REMOTE_TARGET_PASSWORD",
    "known_hosts": "/LOCAL/PATH/known_hosts"
  }
}
```

`expect` 是实际设备提示的正则表达式；上述登录提示也须按设备修改。每一步匹配前一步之后的输出，`send` 用于普通文本，秘密通过 `send_env` 引用；默认发送 CRLF，可用 `newline: false` 关闭。

无登录步骤的 Telnet 默认 `shell: "auto"`；上述示例含登录步骤，保留 `unknown`，适用于尚未确认其最终环境的情况。实际需要 Linux Shell 操作时，明确改为 `auto`：每次独立命令连接先观察就绪，再做只读随机标记验证，通过后才在同一连接发送业务命令。不会把回显当执行结果，也不会复用 SSH 的权限或验证结果。显式 `unknown` 不发送 Shell 探测；不要为绕过专用前台限制而改为 `posix`。

原设备卡片提供“自动识别并检查”，只保存 `shell=auto` 并检查 Helper，保留原登录步骤、密码与传包设置；不会自动安装组件。编辑设备时“登录后的命令环境”也可直接选择。CLI 在已确认用户希望使用该设备的 Linux Shell 时，先 `target snapshot TARGET` 取得 `revision`，把 `{"shell":"auto"}` 写入本地 JSON 文件，再用 `target patch TARGET --file ./shell-mode.json --revision REVISION` 预览；核对后加 `--apply` 应用同一补丁与版本。不要用 `target add` 重建完整配置。

`helper_shell_required` 表示当前配置未允许 Shell，不代表实际设备只能运行受限 CLP。`login_required` 表示登录未完成，需配置实际用户名/密码提示；`shell_not_confirmed` 表示本次连接尚未取得 Shell 执行证据，停止业务输入，核对登录步骤及最终提示。安静无提示或特殊提示符可配置最后一条只观察的登录步骤/`finish` 节点；没有可观察输出且用户已确认是 Linux Shell 时才明确选择 `posix`。

同一设备的 Telnet 可以是 root、SSH 可以是 Administrator，二者各用自身登录身份。不要改用低权限 SSH 作为 Telnet 修复办法，也不自动切换账号或提权。Shell 身份和命令能力按连接验证，真实 openUBMC 固件仍需现场资料；Telnet 独立命令的 stdout/stderr 合并。

Telnet 本身不传文件。`transfer` 单独指定 SSH 入口；明确写入它的主机、端口、用户名和认证字段，并核对文件路径是否属于预期设备。没有 SSH 文件入口时，不承诺 SCP/SFTP 传包成功。Telnet 在线传输为明文，环境变量引用不会改变协议本身。

## 凭据更新

控制台默认提供“在本机记住密码”，配置保存 `vault:` 引用；`memory:` 引用只在当前管理器中有效。已有可用引用直接复用，不要索取或打印密码。从 `target get TARGET` 或 MCP `target_get` 的 `password_endpoints` 确认能直接更新的账号，按出错的入口提示开发者。直连 Telnet 可能只有文件账号。没有对应选项时先核对实际登录方式，不替换密钥和环境变量设置。开发者也可在设备的快速访问中更新对应密码。

用 `rmg vault status --json` 核对当前管理器的库状态。首次设置使用 `rmg vault setup`，系统保护可用时优先采用系统保护，需要库密码时由开发者在普通本机终端无回显输入并确认。遇到 `credential_locked`，让开发者在控制台或用 `rmg vault unlock` 解锁一次整个库，再检查原设备。系统保护暂不可用时恢复保护后重试解锁，保留原库。

先用 `rmg target snapshot TARGET --json` 核对目标和 `revision`。开发者可以在普通本机终端运行下列命令，提示时无回显输入。CLI 和控制台须使用相同的 `--home` 或 `RMG_HOME`。

```sh
rmg target password set TARGET --revision REVISION --request-id REQUEST_ID
rmg target password status TARGET --request-id REQUEST_ID --json
```

默认更新主登录入口。跳板用 `--endpoint jump`，独立文件账号用 `--endpoint transfer`。文件通道单独配置了跳板才用 `--endpoint transfer.jump`，继承的跳板仍用 `jump`。由人在本机输入，Agent 只查原回执。CLI 会加密保存密码。可信本地自动化可将密码从本地提供者直接送入 `target password set --stdin`，也可用 `vault setup --stdin` 或 `vault unlock --stdin` 提供库密码。不要把密码作为命令参数或粘贴进对话、共享终端及日志。响应丢失时用原请求编号查询，确认结果后再决定下一步。保存成功后，主入口用 `target check` 单独核对登录；其他入口可查看 `target inspect` 对应阶段。

用 `credential list` 查看引用、有效期和关联设备。临时凭据由开发者在本地 `credential set NAME` 无回显输入，或由可信本地提供者经 `--stdin` 直接传入。把返回的引用填入 `password_ref` 等对应字段。

若文件浏览报 `inspect_client_keys_path`，从 `target get` 的 `file_key_endpoints` 按 `diagnostic.route` 找出实际来源。`login` 对应主连接，其余为相应子字段。用户已指定新路径时，只替换 `client_keys` 中 `client_key_index` 指向的那项，索引从 0 开始。保留其他路径，用 `target patch` 按原修订和设备代次预览、应用。不要读取密钥内容。

浏览目录时若需修复登录、主机身份或密钥，保留 `requested_directory`。在原设备上完成授权修复后只重读该目录，不重发传输。如果值为 `null`，重新选择目录，不能把脱敏文本当路径。

要记住已有的临时主登录密码，先用 `target password remember TARGET` 预览。授权后，沿用预览里的配置修订、凭据修订、设备代次和配置指纹，加 `--revision REVISION --credential-revision CREDENTIAL_REVISION --expected-generation GENERATION --expected-fingerprint FINGERPRINT --request-id REQUEST_ID --apply`。无需重输，跳板和传包密码保持原样。响应丢失时用 `target password status TARGET --request-id REQUEST_ID` 找回原回执。仅当用户也授权转存跳板和传包的临时密码时，才在完整设备定义的 `target save` 预览及应用时都加 `--remember-password`，应用时带上 `--credential-revision` 和预览里的 `credential_revision`。若凭据已变化，重新预览并取得授权，不沿用旧决定。`vault lock` 锁定本机凭据库。

永久删除凭据前，用 `credential list` 核对使用范围，取得用户明确授权后执行 `credential delete REFERENCE --revision REVISION --confirm`。引用和版本号都取自同一次 `credential list`。遇到版本冲突，重新核对并获得确认，禁止自动重试。

采用 `password_env`、`passphrase_env` 或 `send_env` 时，其值仍必须存在于**管理进程启动时**的环境中。另一个终端后来设置变量，不会更新已运行管理进程；可以改用控制台保存密码，或在已有授权下安排重启并说明普通共享终端会断开。不要打印环境变量值或读取私钥内容来诊断。

## 前台、快捷命令与本机设置

先查已有定义。需要新增或修改时用 `profile create NAME --file FILE`、`profile patch NAME --file FILE` 或 `profile delete NAME` 预览。前台文件使用项目给出的 `enter`、`prompt`、`exit`、`exit_prompt`、`timeout`。快捷命令使用对应的 `template` 命令，文件包括 `kind`（`exec` 或 `job`）和 `command`。检查预览后沿用文件和参数，加 `--revision REVISION --apply` 执行。提交结果不明时先用 `get` 或 `list` 查现状。

```sh
rmg --json profile get NAME
rmg --json profile test NAME --target TARGET --revision REVISION --request-id REQUEST_ID
```

前台验证会真正进入专用终端。保留会话 ID 和控制权，核对 `profile_observation.matched` 与实际输出，结束时按配置退出并关闭该会话。回执丢失时按原请求号查询，不能另起一个验证会话。进入前台不代表业务测试通过。已配置的受管测试按[测试指引](testing.md)执行。

`settings get` 查看默认超时和日志限制，`settings patch --file FILE` 预览修改。`config export --output NEW_FILE` 将本机配置写到新文件，包含认证引用和命令，按私有文件保管。`config backups` 查看备份。`config import --file FILE` 和 `config restore BACKUP` 预览全量替换，需特别核对设备删除和地址变更。上述配置变更均须在有授权时用预览的 `--revision REVISION --apply` 提交。

## 删除设备与历史记录

用户要求删除设备时，先预览实际影响：

```sh
rmg --json target remove TARGET --preview
```

预览返回 `revision`、`plan_id`、历史数量、可关闭普通终端和真正阻碍。历史任务和已断开终端不需要先逐个删除。按同一预览应用：

```sh
rmg --json target remove TARGET --revision REVISION --plan-id PLAN_ID
```

只有用户授权关闭这些普通终端时才追加 `--close-sessions`；普通未知操作需要已说明“仅移除设备配置，保留未知结果，不保证远端进程结束”，且用户授权后才追加 `--acknowledge-unknown`。也可打开控制台，让开发者在同一删除窗口选择。活动任务、未核实的 helper 作业和持有资源的测试应先按返回的 ID 处理，不绕过检查或改写成功状态。预览冲突后重新读取，不能照旧关闭新出现的终端。

本地历史保留；删除不清理远端文件。同名新设备有独立身份，旧任务的远端查询/取消会被拒绝；不要通过篡改历史记录或改成新设备名继续旧任务。

`cleanup_preview` / `cleanup` 说明本地清理范围及保留原因。删除会释放工具拥有的终端、跳板、读取任务和设备独占闲置文件缓存；在途远端检查或 helper 调用需结束后重新预览。`target_cleanup_incomplete` 表示配置仍保留，读取已完成部分后重新检查再重试，不把部分清理报告为完整删除。必要的恢复资料和共享缓存保留。普通终端断开不证明远端任意业务进程已结束，不通过 `pkill`、猜测 PID 或清空远端目录来“补清理”。
