class RemoteError(Exception):
    """An actionable error, distinct from a remote command's exit status."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


_DEFINITE_REJECTIONS = frozenset({
    "action_denied", "control_required", "unknown_method", "unsupported", "session_disconnected",
    "session_busy", "profile_exit_missing", "task_target_mismatch", "session_limit",
    "job_id_conflict", "request_conflict", "helper_not_installed", "credential_missing",
    "host_key_untrusted", "authentication_failed", "target_not_found", "profile_not_found",
    "shell_confirmation_required", "shell_not_ready", "shell_command_pending", "insufficient_space",
    "helper_upgrade_required", "target_binding_changed", "target_deleting", "target_registry_unavailable",
    "developer_control", "developer_control_required", "control_expired",
})


def business_input_not_sent(error):
    details = error.get("details", {})
    # The outer request can prove that only its probe ran, even if the
    # transport lost the acknowledgement for the probe itself.
    return details.get("business_input", details.get("diagnostic", {}).get("business_input")) == "not_sent"


def definite_rejection(error):
    """Classify the attempted request, independently of earlier work with its ID."""
    code = error.get("code")
    return (business_input_not_sent(error)
            or isinstance(code, str) and (code.startswith("invalid_") or code in _DEFINITE_REJECTIONS))
