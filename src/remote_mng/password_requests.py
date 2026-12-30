"""Recover local credential updates using their published immutable reference.

The journal never receives a password, a digest of a password, or a config
document. The vault writes its encrypted value before config publishes the
reference, so finding that exact reference also proves the config write.
"""
from __future__ import annotations

import re

from .errors import RemoteError


_REQUEST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_REFERENCE = re.compile(r"vault:[0-9a-f]{20}:[0-9a-f]{32}\Z")
_NAME = re.compile(r"[\w.-]{1,80}\Z")
_REVISION = re.compile(r"[0-9a-f]{64}\Z")
_GENERATION = re.compile(r"[0-9a-f]{32}\Z")
CONNECTION_ENDPOINTS = ("jump", "transfer", "transfer.jump")
PASSWORD_ENDPOINTS = ("login", *CONNECTION_ENDPOINTS)
_COLUMNS = ("request_id", "name", "endpoint", "reviewed_revision", "target_generation",
            "planned_ref", "state", "revision")


def password_config(config, endpoint):
    """Return only an explicit, writable route. Never materialize an inherited jump."""
    if endpoint not in PASSWORD_ENDPOINTS:
        raise RemoteError("invalid_endpoint", "Choose login, jump, transfer or transfer.jump")
    selected = config
    if endpoint != "login":
        for field in endpoint.split("."):
            selected = selected.get(field)
            if not isinstance(selected, dict) or not selected:
                return None
    return selected


def password_endpoints(config, file_config):
    """Offer shortcuts for password accounts without replacing a key or environment source."""
    file_only = config.get("allowed_actions") == ["transfer"]
    accounts = []
    for endpoint in PASSWORD_ENDPOINTS:
        route = password_config(config, endpoint)
        if not route:
            continue
        if endpoint.startswith("transfer"):
            if not file_config:
                continue
            if endpoint == "transfer":
                route = file_config
        elif file_only and config.get("transfer"):
            # Only an actually inherited hop uses the terminal's jump password.
            # A menu login, jump: null or an explicit file jump all break inheritance.
            if endpoint == "login" or not (file_config or {}).get("jump") or "jump" in config["transfer"]:
                continue
        if route.get("protocol") == "telnet":
            # A direct shell does not consume a password. In a custom login,
            # only steps explicitly bound to this account will be rewritten.
            ref = route.get("password_ref")
            steps = (route.get("login_flow") or {}).get("steps") or route.get("login_steps") or []
            if not ref or not any(step.get("send_ref") == ref for step in steps):
                continue
        if not route.get("password_ref") and any(route.get(key) for key in (
                "client_keys", "password_env", "passphrase_env", "passphrase_ref")):
            continue
        accounts.append(endpoint)
    return accounts


def require_temporary_login(config):
    """Only the caller-approved primary memory reference may be persisted without input."""
    from .credentials import reference_readiness
    ref = config.get("password_ref")
    if not isinstance(ref, str) or not ref.startswith("memory:"):
        raise RemoteError("invalid_credential", "There is no temporary login password to remember")
    if not reference_readiness(ref)["available"]:
        raise RemoteError("credential_missing", "The temporary password has expired; enter the device password once to remember it")


def _valid_text(policy, value):
    return isinstance(value, str) and policy.fullmatch(value) is not None


def _validate_request_id(request_id):
    if not _valid_text(_REQUEST, request_id):
        raise RemoteError("invalid_request_id", "Use 1 to 128 ASCII characters for the password update request ID")


class PasswordRequests:
    """Serialize request transitions under the caller's configuration lock."""

    def __init__(self, db):
        self.db = db
        self.db.execute("""CREATE TABLE IF NOT EXISTS target_password_requests (
            request_id TEXT PRIMARY KEY, name TEXT NOT NULL, endpoint TEXT NOT NULL,
            reviewed_revision TEXT NOT NULL, target_generation TEXT NOT NULL,
            planned_ref TEXT, state TEXT NOT NULL, revision TEXT)""")

    def _record(self, request_id):
        _validate_request_id(request_id)
        row = self.db.execute("""SELECT request_id,name,endpoint,reviewed_revision,target_generation,
                                        planned_ref,state,revision
                                 FROM target_password_requests WHERE request_id=?""", (request_id,)).fetchone()
        return dict(zip(_COLUMNS, row, strict=True)) if row else None

    def lookup(self, request_id, name, endpoint=None, *, revision=None):
        """Check request ownership before preparing a credential value."""
        record = self._record(request_id)
        if record and (name != record["name"] or endpoint is not None and endpoint != record["endpoint"]):
            raise RemoteError("request_conflict", "This request ID already identifies a different device or endpoint")
        if record and revision is not None and revision != record["reviewed_revision"]:
            raise RemoteError("request_conflict", "This request ID already identifies a different configuration revision")
        return record

    def reserve(self, request_id, name, endpoint, revision, generation, planned_ref):
        """Reserve the request immediately before the existing vault/config write."""
        _validate_request_id(request_id)
        if (not _valid_text(_NAME, name) or not isinstance(endpoint, str) or endpoint not in PASSWORD_ENDPOINTS
                or not _valid_text(_REVISION, revision) or not _valid_text(_GENERATION, generation)
                or not _valid_text(_REFERENCE, planned_ref)):
            raise RemoteError("invalid_argument", "A reviewed device, endpoint, revision, generation and vault reference are required")
        inserted = self._write("""INSERT INTO target_password_requests VALUES (?,?,?,?,?,?,'pending',NULL)
                                ON CONFLICT(request_id) DO NOTHING""",
                               (request_id, name, endpoint, revision, generation, planned_ref))
        if not inserted:
            raise RemoteError("request_conflict", "This request ID already identifies a password update")

    def _write(self, statement, values):
        # A journal write has to survive independently of the caller's next
        # vault/config write. Never commit other pending database changes here.
        if self.db.in_transaction:
            raise RuntimeError("Password request transitions require their own database transaction")
        with self.db:
            return self.db.execute(statement, values).rowcount

    def _settle(self, record, state, revision):
        self._write("""UPDATE target_password_requests SET state=?,revision=?,planned_ref=NULL
                       WHERE request_id=? AND state='pending'""", (state, revision, record["request_id"]))
        return self._record(record["request_id"])

    def succeed(self, request_id, revision):
        """Finish after the vault and configuration have been committed."""
        if not _valid_text(_REVISION, revision):
            raise RemoteError("invalid_argument", "A committed configuration revision is required")
        record = self._record(request_id)
        if record is None:
            raise RemoteError("not_found", "No password update has this request ID")
        if record["state"] == "pending":
            record = self._settle(record, "succeeded", revision)
        return self._receipt(record)

    def abort(self, request_id):
        """Record an observed failure before config publication or after its rollback."""
        record = self._record(request_id)
        if record is None:
            raise RemoteError("not_found", "No password update has this request ID")
        if record["state"] == "pending":
            self._settle(record, "not_applied", record["reviewed_revision"])

    def result(self, record, *, revision=None, generation=None, password_ref=None):
        """Use a locked local configuration snapshot to recover an interrupted write."""
        if record["state"] == "pending":
            record = self._record(record["request_id"])
            if record["state"] == "pending":
                same_device = generation == record["target_generation"]
                if same_device and _valid_text(_REVISION, revision) and password_ref == record["planned_ref"]:
                    record = self._settle(record, "succeeded", revision)
                else:
                    # A restored backup can have the exact original revision
                    # after the credential update was previously published.
                    record = self._settle(record, "unknown", None)
        return self._receipt(record)

    @staticmethod
    def _receipt(record):
        return {"request_id": record["request_id"], "name": record["name"], "endpoint": record["endpoint"],
                "state": record["state"], **({"revision": record["revision"]} if record["revision"] is not None else {}),
                "reviewed_revision": record["reviewed_revision"],
                "password_updated": record["state"] == "succeeded", "remote_checked": False,
                "credential_storage": "persistent"}
