"""Protect observed records and redact known secrets even across terminal packets."""

import re


_PRIVATE_KEYS = {
    "token", "ui_token", "control_token", "password", "password_env", "secret", "secrets",
    "private_key", "client_keys", "passphrase", "passphrase_env", "authorization", "data_base64",
    "env", "environment", "credential", "credentials",
}
_PRIVATE_KEY = re.compile(r"token|password|passphrase|secret|authorization|api[_-]?key|private[_-]?key", re.I)


def public_record(value):
    """Remove private fields from records exposed to observers."""
    if isinstance(value, dict):
        return {key: public_record(item) for key, item in value.items()
                if key.lower() not in _PRIVATE_KEYS and not _PRIVATE_KEY.search(key)}
    if isinstance(value, (list, tuple)):
        return [public_record(item) for item in value]
    return value


def public_update(value):
    """The local monitor URL is a bearer capability, including in worker history."""
    def scrub(item):
        if isinstance(item, dict):
            return {key: scrub(v) for key, v in item.items() if key not in {"monitor_url", "console_url"}}
        if isinstance(item, list):
            return [scrub(v) for v in item]
        if isinstance(item, str) and "#token=" in item:
            return "[redacted]"
        return item
    return scrub(public_record(value))


def target_secrets(target):
    values = []
    from .credentials import resolve
    from .errors import RemoteError
    for key in ("password_env", "passphrase_env", "username_env"):
        try:
            value = resolve(target, key)
            if value:
                values.append(value)
        except RemoteError:
            pass  # Readiness is reported separately; redaction never opens a connection.
    for step in target.get("login_steps", []) + (target.get("login_flow") or {}).get("steps", []):
        try:
            value = resolve(step, "send_env")
            if value:
                values.append(value)
        except RemoteError:
            pass
    for key in ("transfer", "jump", "proxy"):
        if isinstance(target.get(key), dict):
            values.extend(target_secrets(target[key]))
    return values


class Redactor:
    def __init__(self, secrets=()):
        self.secrets = set(filter(None, secrets))
        self.pending = ""

    def add(self, secret):
        if secret:
            self.secrets.add(secret)

    def clean(self, text):
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        return text

    def structured(self, value):
        """Redact strings before JSON encoding, including quotes and backslashes."""
        if isinstance(value, str):
            return self.clean(value)
        if isinstance(value, dict):
            return {self.clean(key) if isinstance(key, str) else key: self.structured(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.structured(item) for item in value]
        return value

    def feed(self, text, final=False):
        text = self.clean(self.pending + text)
        keep = 0
        if not final:
            for secret in self.secrets:
                for n in range(1, min(len(secret), len(text) + 1)):
                    if text.endswith(secret[:n]):
                        keep = max(keep, n)
        self.pending = text[-keep:] if keep else ""
        return text[:-keep] if keep else text


class TransferReceiptRedactor(Redactor):
    """Keep locally computed file proofs usable when their hex happens to contain a short password."""

    _fields = {"code", "message", "details", "error", "manifest", "state", "outcome", "diagnostic", "business_input",
               "sha256", "bytes", "destination_sha256", "destination_bytes", "verification"}
    _values = {"code": {"content_conflict", "destination_changed", "source_changed", "timeout", "connection_lost",
                        "connection_error"}, "state": {"failed", "unknown"}, "outcome": {"unknown"},
               "business_input": {"sent", "not_sent", "unknown"}, "verification": {"sha256", "not_performed"}}

    def structured(self, value):
        if not isinstance(value, dict):
            return super().structured(value)
        result = {}
        for key, item in value.items():
            field = key if key in self._fields or not isinstance(key, str) else self.clean(key)
            if isinstance(item, str) and (item in self._values.get(key, ()) or
                    (key in {"sha256", "destination_sha256"} and re.fullmatch(r"[a-f0-9]{64}", item))):
                result[field] = item
            else:
                result[field] = self.structured(item)
        return result
