import json
from pathlib import Path

import pytest


def test_worker_launch_denial_requires_persisted_pre_mutation_failure(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import smoke_update
    monkeypatch.setattr(smoke_update, "foreground_mode", lambda: True)
    error = {"code": "update_worker_start_failed",
             "details": {"purpose": "worker", "spawned": False, "automatic_bypass": False,
                         "winerror": 5, "process_context": {"in_job": True}}}
    outcome = {"_smoke_exit_code": 1, "error": error}
    directory = tmp_path / "runtime/updates"
    directory.mkdir(parents=True)
    record = {"id": "id", "plan": {"action": "update"}, "state": "failed", "events": [{"state": "failed"}], "error": error}
    path = directory / "update-id.json"
    path.write_text(json.dumps(record))
    assert smoke_update.process_refusal(outcome, tmp_path, "update") == error["code"]
    assert outcome["id"] == record["id"]
    with pytest.raises(AssertionError):
        smoke_update.process_refusal(outcome, tmp_path, "rollback")
    record["events"].insert(0, {"state": "activating"})
    path.write_text(json.dumps(record))
    with pytest.raises(AssertionError):
        smoke_update.process_refusal(outcome, tmp_path, "update")
