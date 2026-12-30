"""Translate transport failures into credential-free diagnostics."""
from __future__ import annotations

import socket

import asyncssh

from .connection_routes import diagnostic
from .errors import RemoteError


def transport_error(exc: Exception, operation: str, *, unknown: bool = False, stage=None, route="target", trace=None) -> RemoteError:
    stage = stage or ("command" if operation == "Command" else "file_transfer" if operation == "File transfer" else "terminal")
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        stage = "host_key"
    elif isinstance(exc, asyncssh.PermissionDenied):
        stage = "authentication"
    elif isinstance(exc, socket.gaierror):
        stage = "dns"
    actions = ["query_original_resource"] if unknown else {
        "host_key": ["verify_host_key_out_of_band", "update_verified_known_hosts"],
        "authentication": ["inspect_credential_reference", "do_not_retry_same_credentials"],
        "dns": ["inspect_target_address"], "tcp": ["inspect_network_route"],
        "sftp": ["inspect_transfer_endpoint", "configure_separate_transfer_endpoint"],
    }.get(stage, ["inspect_configuration"])
    details = {"diagnostic": diagnostic(stage, route=route, business_input="unknown" if unknown else "not_sent", actions=actions, trace=trace)}
    details.update(error_type=type(exc).__name__, errno=getattr(exc, "errno", None))
    if unknown:
        details["outcome"] = "unknown"
    if not unknown and stage == "sftp" and isinstance(exc, (asyncssh.ChannelOpenError, asyncssh.SFTPOpUnsupported)):
        return RemoteError("unsupported", "设备未接受 SFTP 请求，可在设备设置中指定独立文件通道。", details)
    if isinstance(exc, (TimeoutError, asyncssh.TimeoutError)):
        return RemoteError("timeout", f"{operation} timed out", details)
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return RemoteError("host_key_untrusted", "SSH host key is unknown or changed; verify known_hosts", details)
    if isinstance(exc, asyncssh.PermissionDenied):
        return RemoteError("authentication_failed", "SSH authentication failed", details)
    if isinstance(exc, socket.gaierror):
        return RemoteError("dns_failed", "Target name resolution failed", details)
    if isinstance(exc, ConnectionRefusedError):
        return RemoteError("connection_refused", "TCP connection was refused", details)
    # Do not expose raw library messages: they may contain credentials or commands.
    return RemoteError("transport_error", f"{operation} failed ({type(exc).__name__})", details)
