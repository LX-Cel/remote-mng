# 控制台与 Agent 的业务操作对照

这里列出控制台注册的每个业务入口。路径省略 `/ui/api/` 前缀，独立更新进度页使用完整路径。CLI 列省略 `rmg` 和具体参数值，MCP 列对应完整版服务。同行的多个命令覆盖不同操作分支或查询同一组信息。需要读参数时执行 `rmg COMMAND --help`。

此表也是 [接口对等测试](../tests/test_ui_agent_parity.py) 的输入。新增端点时，在同一改动中补上接口、对应行和真实行为测试。门禁核对实际注册的路由、动态动作、前端调用的静态路径、命令、关键选项和工具。业务结果仍由各模块的回环与恢复测试验证。

浏览器登录令牌、当前标签页焦点、设备目录折叠显示、开发者租约续期及复制本地编写说明仅服务于浏览器。分组折叠只改变本机视图，CLI 和 MCP 仍列出所有匹配设备。Agent 通过自己的会话和请求号写入、恢复、观察，不能冒充用户接管或同意归还。密码和口令由用户在本机无回显输入，或由可信本地提供者直送 CLI。MCP 只使用引用和系统保护。原始敏感测试证据的导出仍限本机显式授权。

### 扩展

安装和权限授予仅在本机显式进行。网页和编辑器都使用管理器已核准的动作。设备适配只生成待填写的配置，保存、身份核验和接管仍使用原有入口。

| 控制台 | CLI | MCP |
|---|---|---|
| `POST extensions/list` | `extension list` | `extension_list` |
| `POST extensions/run` | `extension run` | `extension_run` |
| `POST extensions/get` | `extension get` | `extension_get` |
| `POST extensions/cancel` | `extension cancel` | `extension_cancel` |
| `POST extensions/history` | `extension history` | `extension_history` |

### 设备与配置

| 控制台 | CLI | MCP |
|---|---|---|
| `GET overview` | `server status`<br>`target list`<br>`target get`<br>`monitor status`<br>`task search`<br>`operation list`<br>`session page`<br>`activity list` | `server_status`<br>`target_list`<br>`target_get`<br>`monitor_status`<br>`task_search`<br>`operation_list`<br>`session_page`<br>`activity_list` |
| `POST launch` | — | — |
| `GET admin` | `settings get`<br>`target list`<br>`credential list`<br>`vault status`<br>`profile list`<br>`template list`<br>`config backups`<br>`target group list` | `settings_get`<br>`target_list`<br>`credential_list`<br>`profile_list`<br>`template_list`<br>`config_backups`<br>`device_group_list` |
| `POST admin/device_group.list` | `target group list` | `device_group_list` |
| `POST device-groups/view` | — | — |
| `POST admin/device_group.create` | `target group create --revision --target` | `device_group_create` |
| `POST admin/device_group.rename` | `target group rename --revision` | `device_group_rename` |
| `POST admin/device_group.move` | `target group move --revision --target --to --ungrouped` | `device_group_move` |
| `POST admin/device_group.dissolve` | `target group dissolve --revision` | `device_group_dissolve` |
| `POST admin/storage.cleanup` | `storage cleanup --apply --expected-plan` | `local_storage_cleanup` |
| `POST admin/target.get` | `target get` | `target_get` |
| `POST admin/target.enroll` | `target enroll` | `target_enroll` |
| `POST admin/target.rename` | `target rename --expected-generation --expected-name` | `target_rename` |
| `POST admin/target.ssh-preview` | `target ssh-preview` | `target_ssh_preview` |
| `POST admin/target.save` | `target save --file --replace --remember-password --revision --credential-revision --apply --expected-generation --expected-fingerprint` | `target_save` |
| `POST admin/target.password.save` | `target password remember --revision --credential-revision --expected-generation --expected-fingerprint --request-id --apply` | `target_password_remember` |
| `POST admin/target.password.set` | `target password set --endpoint --revision --request-id --expected-generation --expected-fingerprint --stdin` | 仅本机可信输入 |
| `POST admin/target.password.status` | `target password status --request-id` | `target_password_status` |
| `POST admin/target.create` | `target save --file --revision --apply` | `target_save` |
| `POST admin/target.patch` | `target patch --revision --expected-generation --apply` | `target_patch` |
| `POST admin/target.delete` | `target remove --preview --revision --plan-id --close-sessions --acknowledge-unknown` | `target_remove` |
| `POST admin/profile.get` | `profile get` | `profile_get` |
| `POST admin/profile.create` | `profile create --file --revision --apply` | `profile_create` |
| `POST admin/profile.patch` | `profile patch --file --revision --apply` | `profile_patch` |
| `POST admin/profile.delete` | `profile delete --revision --apply` | `profile_delete` |
| `POST admin/credential.set` | `credential set --stdin` | — |
| `POST admin/credential.delete` | `credential delete --revision --confirm` | `credential_delete` |
| `POST admin/vault.setup` | `vault setup --stdin` | `vault_setup` |
| `POST admin/vault.unlock` | `vault unlock --stdin` | `vault_unlock` |
| `POST admin/vault.lock` | `vault lock` | `vault_lock` |
| `POST admin/hostkey.probe` | `target hostkey probe --route --expected-generation --expected-fingerprint` | `hostkey_probe` |
| `POST admin/hostkey.trust` | `target hostkey trust --fingerprint --confirm --revision --apply --replace` | `hostkey_trust` |
| `POST admin/settings.patch` | `settings patch --file --revision --apply` | `settings_patch` |
| `POST admin/config.export` | `config export --output` | `config_export` |
| `POST admin/config.import` | `config import --file --revision --apply` | `config_import` |
| `POST admin/config.backups` | `config backups` | `config_backups` |
| `POST admin/config.restore` | `config restore --revision --apply` | `config_restore` |
| `POST admin/template.get` | `template get` | `template_get` |
| `POST admin/template.create` | `template create --file --revision --apply` | `template_create` |
| `POST admin/template.patch` | `template patch --file --revision --apply` | `template_patch` |
| `POST admin/template.delete` | `template delete --revision --apply` | `template_delete` |
| `POST admin/template.run` | `template run --revision --request-id --target --apply` | `template_run` |
| `POST device-packages/export` | `target export --output` | `device_package_export` |
| `POST device-packages/preview` | `target import --rename --skip` | `device_package_preview` |
| `POST device-packages/import` | `target import --plan-id --request-id --apply` | `device_package_import` |
| `POST profiles/{name}/test` | `profile test --target --revision --request-id` | `profile_test` |

### 诊断、监测与 Helper

| 控制台 | CLI | MCP |
|---|---|---|
| `POST targets/{name}/connection-test` | `target check --expected-generation --expected-fingerprint` | `target_check` |
| `POST targets/{name}/check` | `target inspect --expected-generation --expected-fingerprint` | `target_inspect` |
| `POST targets/{name}/inspections` | `target inspect-start --request-id --expected-generation --expected-fingerprint` | `target_inspect_start` |
| `GET targets/{name}/inspections/requests/{request_id}` | `target inspect-request` | `target_inspect_request` |
| `GET inspections/{id}` | `target inspect-get` | `target_inspect_get` |
| `GET targets/{name}/observations` | `target get` | `target_get` |
| `GET targets/{name}/environment` | `target environment` | `target_environment` |
| `POST targets/{name}/environment` | `target environment-set --profile --expected-generation --expected-fingerprint` | `target_environment_set` |
| `GET targets/{name}/monitor` | `monitor status` | `monitor_status` |
| `GET targets/{name}/monitor/events` | `monitor events --before --limit` | `monitor_events` |
| `POST targets/{name}/monitor/refresh` | `monitor refresh --expected-generation --expected-fingerprint` | `monitor_refresh` |
| `POST targets/{name}/monitor/configure` | `monitor configure --revision --expected-generation --expected-fingerprint --watch --log`<br>`monitor start`<br>`monitor stop` | `monitor_configure` |
| `POST targets/{name}/health` | `helper health --revision --expected-generation` | `helper_health` |
| `POST targets/{name}/helper/install` | `helper install --revision --expected-generation` | `helper_install` |
| `POST targets/{name}/helper/storage` | `helper storage --path --revision --expected-generation` | `helper_storage` |
| `POST targets/{name}/helper/storage/install` | `helper install-at --plan-id --generation --revision --confirm` | `helper_install_at` |
| `POST targets/{name}/helper/cleanup` | `helper cleanup --plan-id --apply` | `helper_cleanup` |

### 文件、任务与证据

| 控制台 | CLI | MCP |
|---|---|---|
| `POST files/list` | `file list`<br>`file list --remember` | `file_list`<br>`file_browse` |
| `POST files/uploads` | `file upload --request-id` | `file_upload` |
| `POST files/transfers` | `file upload --request-id`<br>`file download --request-id`<br>`file relay --request-id --revision --source-generation --source-fingerprint --target-generation --target-fingerprint` | `file_upload`<br>`file_download`<br>`file_relay` |
| `GET files/transfers` | `file history --state --query --cursor` | `file_history` |
| `GET files/requests/{id}` | `file request-get` | `file_request_get` |
| `GET files/transfers/{id}` | `file status` | `file_status` |
| `POST files/transfers/{id}/content` | `file save` | `file_save` |
| `POST files/transfers/{id}/resolve` | `file resolve` | `file_resolve` |
| `POST files/transfers/{id}/retry` | `file retry` | `file_retry` |
| `POST files/transfers/{id}/cancel` | `file cancel` | `file_cancel` |
| `POST files/cleanup` | `file cleanup` | `file_cleanup` |
| `GET tasks` | `task search --query --state --offset --limit` | `task_search` |
| `GET tasks/{id}` | `task get --offset --limit --from-step` | `task_get` |
| `POST tasks/{id}/refresh` | `task get --refresh` | `task_refresh` |
| `POST tasks/{id}/cancel` | `task cancel` | `task_cancel` |
| `POST tasks/{id}/cleanup` | `task cleanup --expected-plan --apply` | `task_cleanup` |
| `GET task-groups/active` | `task search --state` | `task_search` |
| `GET task-groups/attention` | `task search --state` | `task_search` |
| `GET activities` | `activity list --grouped` | `activity_list` |
| `GET logs` | `operation logs --stream --offset`<br>`session read --offset`<br>`job logs --stream --offset` | `operation_logs`<br>`session_read`<br>`job_logs` |

### 共享终端与专用前台

`editor-channels` 仅供已认证的本机控制台核准、拒绝和撤销指定窗口的一条人工通道。`rmg --json editor` 可以观察和发起申请。受理决定后仍需单独接管，Agent 用原会话接口观察和等候归还。

本机浏览器的 `POST sessions/{id}/live` 仅签发供当前页面使用的一次性升级凭据。双向通道与 HTTP 共用观察游标、输入控制权与回执规则。Agent 从原生接口完成相同业务，无需申请浏览器凭据。

Agent 开终端后用 `operation request-get` 查原请求。浏览器的开窗请求号属于原标签页，已知回执定位符时可用 `operation get` 只读查原记录。浏览器按键批次用 `session input-get` 查送达结果，Agent 自己的命令输入用 `session step-get` 查结果。查询不会重复输入，也不会赋予控制权。

| 控制台 | CLI | MCP |
|---|---|---|
| `GET sessions` | `session page --query --offset --limit` | `session_page` |
| `POST sessions/view` | — | — |
| `GET editor-channels` | — | — |
| `POST editor-channels` | — | — |
| `GET sessions/{id}` | `session get` | `session_get` |
| `GET sessions/{id}/observe` | `session observe --offset --after-event --wait` | `session_observe` |
| `POST sessions/{id}/live` | — | — |
| `GET sessions/{id}/live` | `session observe --offset --after-event --wait`<br>`session write --request-id`<br>`session attach` | `session_observe`<br>`session_write` |
| `POST sessions/{id}/input` | `session write --request-id`<br>`session attach` | `session_write` |
| `GET sessions/{id}/inputs/{request_id}` | `session input-get` | `session_input_get` |
| `GET sessions/open/requests/{request_id}` | `operation request-get` | `operation_request_get` |
| `GET sessions/open/receipts/{locator}` | `operation get` | `operation_get` |
| `GET sessions/{id}/commands/{request_id}` | `session exec-get` | `session_exec_get` |
| `GET sessions/{id}/steps/{request_id}` | `session step-get` | `session_step_get` |
| `GET sessions/{id}/preparations/{request_id}` | `session prepare-get` | `session_prepare_get` |
| `POST sessions/open` | `session open --request-id --profile --command`<br>`session shared --new --request-id`<br>`session shared --session` | `session_open`<br>`session_shared` |
| `POST sessions/{id}/claim` | `session claim` | `session_claim` |
| `POST sessions/{id}/heartbeat` | — | — |
| `POST sessions/{id}/release` | `session release` | `session_release` |
| `POST sessions/{id}/exec` | `session exec --request-id` | `session_exec` |
| `POST sessions/{id}/write` | `session write --request-id`<br>`session step --request-id --expect` | `session_write`<br>`session_step` |
| `POST sessions/{id}/interrupt` | `session interrupt --request-id`<br>`session interrupt-get` | `session_interrupt`<br>`session_interrupt_get` |
| `POST sessions/{id}/leave` | `session leave` | `session_leave` |
| `POST sessions/{id}/close` | `session close` | `session_close` |
| `POST sessions/{id}/resize` | `session resize` | `session_resize` |
| `POST sessions/{id}/shell-enable` | `session shell-enable --confirm-posix` | `session_shell_enable` |
| `POST sessions/{id}/prepare` | `session prepare --request-id` | `session_prepare` |
| `POST sessions/{id}/prepare-resume` | `session prepare-get`<br>`session prepare --request-id` | `session_prepare_get`<br>`session_prepare` |

### 本地 Agent 与接入

| 控制台 | CLI | MCP |
|---|---|---|
| `GET agent-integrations` | `agent status`<br>`agent instructions` | `agent_status`<br>`agent_instructions` |
| `POST agent-integrations/connect` | `agent connect --skill-dir` | `agent_connect` |
| `POST agent-integrations/disconnect` | `agent disconnect --skill-dir` | `agent_disconnect` |
| `POST agent-integrations/preview` | `agent preview` | `agent_preview` |
| `GET agent-cli` | `agent profile list` | `agent_profile_list` |
| `POST agent-cli/inspect` | `agent profile inspect` | `agent_profile_inspect` |
| `POST agent-cli/probe` | `agent profile probe --fingerprint --confirm` | `agent_profile_probe` |
| `POST agent-cli/save` | `agent profile save --fingerprint --confirm` | `agent_profile_save` |
| `POST agent-cli/default` | `agent profile default` | `agent_profile_default` |
| `POST agent-cli/remove` | `agent profile remove` | `agent_profile_remove` |
| `GET agent-runs` | `agent run list` | `agent_run_list` |
| `POST agent-runs` | `agent run start --request-id --confirm` | `agent_run_start` |
| `POST agent-runs/preview` | `agent run preview` | `agent_run_preview` |
| `POST agent-runs/lookup` | `agent run lookup` | `agent_run_lookup` |
| `GET agent-runs/{id}` | `agent run get --owner --after` | `agent_run_get` |
| `POST agent-runs/{id}/cancel` | `agent run cancel` | `agent_run_cancel` |
| `POST agent-runs/{id}/resize` | `agent run resize` | `agent_run_resize` |
| `POST agent-runs/{id}/send` | `agent run send` | `agent_run_send` |
| `POST agent-runs/{id}/input` | `agent run input --input-id --owner --confirm` | `agent_run_input` |
| `POST agent-runs/{id}/finish` | `agent run finish` | `agent_run_finish` |

### 交互测试

| 控制台 | CLI | MCP |
|---|---|---|
| `GET testing/config` | `test config get` | `test_config_get` |
| `POST testing/config` | `test config put` | `test_config_put` |
| `GET testing/catalog` | `test catalog` | `test_catalog` |
| `GET testing/runs` | `test list` | `test_list` |
| `GET testing/requests` | `test request-get` | `test_request_get` |
| `GET testing/runs/{id}` | `test get` | `test_get` |
| `GET testing/runs/{id}/logs` | `test logs --offset --limit` | `test_logs` |
| `GET testing/runs/{id}/report` | `test report` | `test_report` |
| `POST testing/runs/{id}/export` | `test export --output --include-raw` | `test_export` |
| `POST testing/preflight` | `test preflight` | `test_preflight` |
| `POST testing/run` | `test run --request-id --expected-revision` | `test_run` |
| `POST testing/replay` | `test replay` | `test_replay` |
| `POST testing/resume` | `test resume` | `test_resume` |
| `POST testing/pause` | `test pause` | `test_pause` |
| `POST testing/runs/{id}/cancel` | `test cancel --request-id --expected-state` | `test_cancel` |
| `POST testing/runs/{id}/reconcile` | `test reconcile --expected-state` | `test_reconcile` |
| `POST testing/runs/{id}/resolve` | `test resolve --confirm --expected-state` | `test_resolve` |
| `POST testing/runs/{id}/cleanup` | `test cleanup --expected-plan --apply` | `test_cleanup` |

### 工作流与工作台

| 控制台 | CLI | MCP |
|---|---|---|
| `GET workflows/authoring` | — | — |
| `POST terminal/blocks` | `terminal blocks` | `terminal_blocks` |
| `POST terminal/compare` | `terminal compare` | `terminal_compare` |
| `POST terminal/context` | `terminal context` | `terminal_context` |
| `POST terminal/guide` | `terminal guide` | `terminal_guide` |
| `POST terminal/mark` | `terminal mark` | `terminal_mark` |
| `POST terminal/output` | `terminal output` | `terminal_output` |
| `POST terminal/timeline` | `terminal timeline` | `terminal_timeline` |
| `POST workbench/draft` | `workflow draft` | `workflow_draft` |
| `POST workbench/recent` | `workflow recent` | `workflow_recent` |
| `POST workbench/report` | `workflow report` | `workflow_report` |
| `POST workflows/list` | `workflow list` | `workflow_list` |
| `POST workflows/get` | `workflow get` | `workflow_get` |
| `POST workflows/groups` | `workflow group list` | `workflow_groups` |
| `POST workflows/group-create` | `workflow group create --revision --request-id` | `workflow_group_create` |
| `POST workflows/group-rename` | `workflow group rename --revision --request-id` | `workflow_group_rename` |
| `POST workflows/group-move` | `workflow group move --revision --request-id` | `workflow_group_move` |
| `POST workflows/group-dissolve` | `workflow group dissolve --revision --request-id` | `workflow_group_dissolve` |
| `POST workflows/environments` | `workflow environment list` | `workflow_environments` |
| `POST workflows/environment-resolve` | `workflow environment resolve` | `workflow_environment_resolve` |
| `POST workflows/environment-save` | `workflow environment save --environment-revision --request-id` | `workflow_environment_save` |
| `POST workflows/environment-default` | `workflow environment default --environment-revision --request-id` | `workflow_environment_default` |
| `POST workflows/environment-delete` | `workflow environment delete --environment-revision --request-id` | `workflow_environment_delete` |
| `POST workflows/validate` | `workflow validate --file` | `workflow_validate` |
| `POST workflows/change-get` | `workflow change-get --request-id` | `workflow_change_get` |
| `POST workflows/save` | `workflow save --file --request-id` | `workflow_save` |
| `POST workflows/bind` | `workflow bind --binding --revision --expected-generation --request-id` | `workflow_bind` |
| `POST workflows/delete` | `workflow delete --revision --request-id` | `workflow_delete` |
| `POST workflows/export` | `workflow export --revision` | `workflow_export` |
| `POST workflows/import-preview` | `workflow import` | `workflow_import_preview` |
| `POST workflows/import` | `workflow import --sha256 --apply --request-id` | `workflow_import` |
| `POST workflows/run` | `workflow run --revision --request-id --review-token --environment` | `workflow_run` |
| `POST workflows/preflight` | `workflow preflight --revision --environment` | `workflow_preflight` |
| `POST workflows/run-config` | `workflow run-config --revision --environment` | `workflow_run_config` |
| `POST workflows/request-get` | `workflow request-get` | `workflow_request_get` |
| `POST workflows/runs` | `workflow runs` | `workflow_runs` |
| `POST workflows/status` | `workflow status` | `workflow_status` |
| `POST workflows/approve` | `workflow approve` | `workflow_approve` |
| `POST workflows/select-file` | `workflow select-file` | `workflow_select_file` |
| `POST workflows/resolve-conflict` | `workflow resolve-conflict` | `workflow_resolve_conflict` |
| `POST workflows/retry` | `workflow retry` | `workflow_retry` |
| `POST workflows/stop` | `workflow stop` | `workflow_stop` |

### 更新与回退

更新检查只生成方案。MCP 的启动、回退与恢复都要求 `confirm_end_sessions=true`，表示用户已明确授权结束该安装的活动会话。CLI 的更新操作也需要同样授权。按更新编号检查进度，无需向模型传递浏览器访问链接。

| 控制台 | CLI | MCP |
|---|---|---|
| `GET update` | `update status --id` | `update_status` |
| `POST update/check` | `update check --repository --tag` | `update_check` |
| `POST update/start` | `update --plan-id` | `update_start` |
| `POST update/rollback` | `update rollback --to-version` | `update_rollback` |
| `POST update/recover` | `update recover --id` | `update_recover` |
| `GET /update/api/status` | `update status --id` | `update_status` |
