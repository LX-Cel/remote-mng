(() => {
  "use strict";

  // An outstanding write belongs to one device incarnation and account.
  // Never keep the submitted value, its hash, or any connection details here.
  const pending = new Map();
  const key = target => "rmg.password." + target.item.target_generation + "." + target.endpoint;

  function read(target) {
    const name = key(target);
    if (pending.has(name)) return pending.get(name);
    try {
      const record = JSON.parse(sessionStorage.getItem(name));
      if (/^[a-f0-9-]{36,48}$/.test(record?.request_id) && /^[a-f0-9]{64}$/.test(record?.reviewed_revision)) {
        pending.set(name, record);
        return record;
      }
    } catch { /* Private browsing can still use the in-memory locator. */ }
    return null;
  }

  function reserve(target, request_id) {
    const record = {request_id, reviewed_revision:target.revision};
    pending.set(key(target), record);
    try { sessionStorage.setItem(key(target), JSON.stringify(record)); } catch { /* Memory only. */ }
    return record;
  }

  function clear(target, record) {
    if (read(target)?.request_id !== record.request_id) return;
    pending.delete(key(target));
    try { sessionStorage.removeItem(key(target)); } catch { /* Memory only. */ }
  }

  function same(target, record, result) {
    return result?.name === target.name && result.request_id === record.request_id &&
      result.endpoint === target.endpoint && result.reviewed_revision === record.reviewed_revision;
  }

  function final(target, record, result) {
    return same(target,record,result) &&
      (result.state === "not_applied" || (result.state === "succeeded" && typeof result.revision === "string" && result.revision.length > 0));
  }

  function uncertain(target, record, result) {
    if (result?.state === "not_found") return result.name === target.name && result.request_id === record.request_id &&
      !result.endpoint && !result.reviewed_revision;
    return result?.state === "unknown" && same(target,record,result);
  }

  // Only a known rejection or a matching final receipt releases a pending write.
  async function submit(target, record, write, query) {
    try {
      const result = await write();
      if (final(target,record,result)) return result;
    } catch (error) {
      const result = error.details?.receipt;
      if (final(target,record,result)) {
        if (result.state === "succeeded") return result;
        clear(target,record);
        throw error;
      }
      if (!result && ["config_conflict", "target_not_found", "target_binding_changed", "invalid_argument",
          "invalid_params", "endpoint_not_configured", "invalid_credential", "credential_missing",
          "credential_store_unavailable", "credential_locked",
          "vault_locked", "vault_unavailable", "vault_corrupt"].includes(error.code)) {
        clear(target,record);
        throw error;
      }
    }
    return query();
  }

  window.rmgPasswordReceipts = {read, reserve, clear, final, uncertain, submit};
})();
