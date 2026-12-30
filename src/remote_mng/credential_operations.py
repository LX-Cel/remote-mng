"""Local CLI credential operations using the console's vault and save transaction."""
from .administration import _name
from .errors import RemoteError
from .password_requests import PasswordRequests, password_config, require_temporary_login
from .transports import _transfer_target


def _endpoint(config, endpoint):
    selected = password_config(config, endpoint)
    if not selected:
        raise RemoteError("endpoint_not_configured", f"Configure the {endpoint} endpoint first")
    return selected


class CredentialOperations:
    def __init__(self, administration):
        self.administration = administration
        self.manager = administration.manager
        self.config = administration.config
        self.vault = administration.vault
        self.requests = PasswordRequests(self.manager.store.db)

    async def setup_vault(self, passphrase=None):
        return await self.administration.call("vault.setup", {"passphrase": passphrase})

    async def unlock_vault(self, passphrase=None):
        return await self.administration.call("vault.unlock", {"passphrase": passphrase})

    def prepare(self, name, endpoint):
        name = _name(name)
        with self.config.lock:
            snapshot = self.config.snapshot(name)
            binding = self.manager.target_check_binding(name)
            config = snapshot["config"]
            selected = _endpoint(config, endpoint)
            if endpoint == "transfer":
                selected = _transfer_target(config)
            protocol = selected.get("protocol", "ssh")
            return {"name": name, "endpoint": endpoint, "revision": snapshot["revision"], **binding,
                    "protocol": protocol, "host": selected["host"],
                    "port": selected.get("port") or (23 if protocol == "telnet" else 22),
                    "vault": self.vault.status()}

    def _receipt(self, record):
        if record["state"] != "pending":
            return self.requests.result(record)
        try:
            snapshot = self.config.snapshot(record["name"])
            generation = self.manager.lifecycle.current(record["name"], reconcile=False)
            selected = _endpoint(snapshot["config"], record["endpoint"])
        except RemoteError as error:
            if error.code not in {"target_not_found", "target_deleting", "target_binding_changed",
                                  "endpoint_not_configured"}:
                raise
            return self.requests.result(record)
        return self.requests.result(record, revision=snapshot["revision"], generation=generation,
                                    password_ref=selected.get("password_ref"))

    def status(self, name, request_id):
        name = _name(name)
        with self.config.lock:
            record = self.requests.lookup(request_id, name)
            return self._receipt(record) if record else {
                "name": name, "request_id": request_id, "state": "not_found", "remote_checked": False,
            }

    async def set(self, name, endpoint, expected_revision, expected_generation, expected_fingerprint,
                  request_id, password):
        fields = {"password": password} if endpoint == "login" else {"connection_passwords": {endpoint: password}}
        return await self._persist(name, endpoint, expected_revision, expected_generation, expected_fingerprint,
                                   request_id, fields)

    async def remember(self, name, expected_revision, expected_target_generation, expected_target_config_fingerprint,
                       request_id, remember_password, dry_run=True, expected_credential_revision=None):
        """The no-input operation cannot replace an arbitrary account or accept raw credentials."""
        if remember_password is not True or dry_run is not False:
            raise RemoteError("invalid_params", "Use a request ID only when applying a reviewed login save")
        return await self._persist(name, "login", expected_revision, expected_target_generation,
                                   expected_target_config_fingerprint, request_id, {},
                                   expected_credential_revision=expected_credential_revision)

    async def _persist(self, name, endpoint, expected_revision, expected_generation, expected_fingerprint,
                       request_id, fields, *, expected_credential_revision=None):
        name = _name(name)
        if not all(isinstance(value, str) and value for value in
                   (expected_revision, expected_generation, expected_fingerprint)):
            raise RemoteError("invalid_argument", "Review the device revision and identity before saving a password")

        with self.config.lock:
            record = self.requests.lookup(request_id, name, endpoint, revision=expected_revision)
            if record:
                return self._receipt(record)
            snapshot = self.config.snapshot(name)
            if snapshot["revision"] != expected_revision:
                raise RemoteError("config_conflict", "Configuration changed; review the device again",
                                  {"revision": snapshot["revision"]})
            self.manager.target_check_binding(name, expected_generation, expected_fingerprint)
            _endpoint(snapshot["config"], endpoint)
            if not fields:
                require_temporary_login(snapshot["config"])

        reserved = False
        receipt = None

        def reserve(reference):
            nonlocal reserved
            self.manager.target_check_binding(name, expected_generation, expected_fingerprint)
            self.requests.reserve(request_id, name, endpoint, expected_revision, expected_generation, reference)
            reserved = True

        def committed(revision):
            nonlocal receipt
            receipt = self.requests.succeed(request_id, revision)

        def aborted():
            self.requests.abort(request_id)

        options = {"name": name, "mode": "replace", "config": snapshot["config"],
                   "expected_revision": expected_revision, "expected_target_generation": expected_generation,
                   "expected_target_config_fingerprint": expected_fingerprint, "dry_run": False, "remember_password": True,
                   "expected_credential_revision": expected_credential_revision, **fields}
        try:
            await self.administration.save_target(
                options, credential_endpoints={"target" if endpoint == "login" else endpoint},
                before_credentials=reserve, credentials_committed=committed, credentials_aborted=aborted,
            )
        except Exception as error:
            with self.config.lock:
                record = self.requests.lookup(request_id, name, endpoint, revision=expected_revision)
                if not record:
                    raise
                receipt = self._receipt(record)
            if not reserved or receipt["state"] == "succeeded":
                return receipt
            if isinstance(error, RemoteError):
                raise RemoteError(error.code, error.message, {**error.details, "receipt": receipt}) from error
            raise RemoteError("credential_save_failed", "Unable to finish saving the device password",
                              {"receipt": receipt}) from error
        return receipt
