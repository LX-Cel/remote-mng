# 在 Agent 中传递构建产物和取回证据

从构建机将包交给板卡时，两个设备别名分别使用已配置的 SSH 文件通道。管理器在本机暂存单个文件，上限 512 MiB。它在接收和写入时分别检查 SHA-256，并将两端的配置和设备代次固定到同一条回执中。终端使用 Telnet 时仍需独立的文件账号。

```sh
rmg --json file relay build /out/fw.bin board /tmp/ --request-id build-27-transfer --wait
rmg --json file request-get build-27-transfer
rmg --json file history --query board --limit 20
```

从目录或设备预览开始的直接上传与下载，保留同次读取的 `--expected-generation` 和 `--expected-fingerprint`，提交给 `file upload` 或 `file download`。用 `file list TARGET /完整路径 --inspect-file` 仅读取该文件并返回是否存在、大小与 SHA-256，可同时传入两项设备绑定。单文件 SFTP 上传或下载可用 `--source-sha256` 固定原输入包。明确批准覆盖后，配合 `--overwrite` 和 `--destination-sha256` 复核旧文件。MCP 对应 `expected_target_generation`、`expected_target_config_fingerprint`、`expected_source_sha256` 和 `expected_destination_sha256`。不匹配就重新预览，不能放弃核对参数重试。

目的路径可以是完整的同名文件路径，也可以是以斜杠结尾的目录。CLI 省略请求编号时会在本地预先登记，可用 `operation requests --kind transfer` 找回。

默认在提交时自动绑定两端身份。如果传输基于已核对的目录或设备，保留构建机和板卡各自的 `file list` 回执。分别将其中的 `target_generation`、`target_config_fingerprint` 作为前后两组参数传入。四个字段必须一起提供。两端 `config_revision` 相同时还可加上 `--revision REV`。单独使用配置摘要无法识别同名同配置重建的设备。

```sh
rmg --json file relay build /out/fw.bin board /tmp/ --request-id build-28-transfer --wait \
  --source-generation SG --source-fingerprint SF --target-generation TG --target-fingerprint TF
```

收到 `target_binding_changed` 时先重新核对被替换的设备。管理器不会在旧授权下自动改用新设备。

| 当前意图 | CLI | 完整 MCP |
|---|---|---|
| 核对通道、浏览目录 | `file endpoint`、`file list` | `file_endpoint`、`file_list` |
| 本机和设备互传 | `file upload`、`file download` | `file_upload`、`file_download` |
| 设备间传送 | `file relay` | `file_relay` |
| 查询进度、按请求编号恢复 | `file status OP`、`file request-get RID` | `file_status`、`file_request_get` |
| 按设备、文件、日期或状态检索 | `file history --query board --state succeeded` | `file_history` |
| 保留两份或明确授权覆盖 | `file resolve OP keep --conflict-id ID` 或将 keep 改为 overwrite | `file_resolve` |
| 恢复明确未写入的中转 | `file retry OP --attempt N` | `file_retry` |
| 停止中转 | `file cancel OP` | `file_cancel` |
| 另存已有下载 | `file save OP ./evidence.log` | `file_save` |
| 清理空闲暂存 | `file cleanup` | `file_cleanup` |

`OP` 是原传输的 `operation_id`，`RID` 是派发前确定的 `request_id`。同一记录在 CLI、MCP 和控制台中可见。历史分页继续传 `--cursor` 和上页的 `next_cursor`。本机目录或较大文件继续用直接上传和下载。管理器为浏览器收取字节的临时上传接口不需要 Agent 调用。MCP 本机路径使用绝对路径。

中转遇到同名同内容文件会跳过。不同内容时 `--wait` 会结束并返回退出码 2，状态为 `waiting`。可从 `conflict` 读取 `source_bytes`、`source_sha256` 与 `destination_bytes`、`destination_sha256`，未返回的大小或摘要保持未知。`copy_candidate` 是保留两份时首先尝试的路径，已被占用会顺延，以最终回执的 `remote_path` 为准。核对路径和摘要后带上这次 `conflict.id` 作决定。覆盖前会复核目的内容，状态变化后旧决定失效。只在回执明确给出 `retryable.attempt` 时才可恢复发送。开始写入后停止或丢失响应，先查看原回执并核对目标内容，保留未知结果，禁止自动重传。文件传输成功后仍需另外确认部署和业务判据。

仅 `can_download=true` 的已完成下载可以另存。系统拒绝覆盖已有本机文件，SFTP 下载会与原摘要复核。遗留 SCP 的本机摘要无法证明端到端一致。清理暂存先运行 `file cleanup --expired-only` 查看过期范围，去掉筛选会包含可另存的下载和可重试的暂存。取得用户确认后，保持范围不变，追加 `--apply --expected-plan PLAN_ID`。清理不删除传输记录和设备上的文件。
