"""The local console and RPC share configuration, safety rules and task evidence."""
from .administration import Administration
from .credential_operations import CredentialOperations
from .local_storage import LocalStorage
from .operation_templates import OperationTemplates, validate_templates
from .session_identity import REQUEST_SOURCE


class ConsoleManagement:
    def __init__(self, manager):
        self.administration = Administration(manager)
        self.credentials = CredentialOperations(self.administration)
        self.local_storage = LocalStorage(manager.store)
        self.templates = OperationTemplates(manager)
        manager.config.extra_validators["operation_templates"] = validate_templates
        def audit(action, name, before, after, revision):
            import uuid
            manager.store.put({"id": uuid.uuid4().hex, "kind": "console_audit", "action": action,
                               "name": name, "state": "recorded", "source": REQUEST_SOURCE.get(),
                               "revision": revision, "fields": [key for key in sorted(set(before or {}) | set(after or {}))
                                                                  if (before or {}).get(key) != (after or {}).get(key)]})
        manager.config.mutation_audit = audit

    async def call(self, action, params=None):
        from .errors import RemoteError
        if not isinstance(action, str) or (params is not None and not isinstance(params, dict)):
            raise RemoteError("invalid_params", "An action and parameter object are required")
        if (action == "target.save" and params and params.get("mode") == "replace"
                and params.get("dry_run", True) is False):
            for field in ("expected_target_generation", "expected_target_config_fingerprint"):
                if not isinstance(params.get(field), str) or not params[field]:
                    raise RemoteError("invalid_params", "Use both device identifiers from the replacement preview")
        if action.startswith("template."):
            return await self.templates.call(action, params or {})
        if action.startswith("target.password."):
            from .rpc_dispatch import call_handler
            methods = {"target.password.set": self.credentials.set, "target.password.status": self.credentials.status}
            if "request_id" in (params or {}):
                methods["target.password.save"] = self.credentials.remember
            if action in methods:
                return await call_handler(action, methods[action], params or {})
        if action == "storage.cleanup":
            from .rpc_dispatch import call_handler
            return await call_handler(action, self.local_storage.cleanup, params or {})
        if action.startswith("device_package."):
            return self.administration.device_packages.call(action.removeprefix("device_package."), params or {})
        result = await self.administration.call(action, params or {})
        if action == "state":
            result["operation_templates"] = self.templates.list()
        return result

    def close(self):
        close = getattr(self.administration, "close", None)
        if close:
            close()
