"""Check durable credential update receipts without supplying credentials."""
from contextlib import closing
import sqlite3

import pytest

from remote_mng.errors import RemoteError
from remote_mng.password_requests import PasswordRequests


REQUEST = "credential-update-01"
NAME = "测试节点"
REVIEWED = "1" * 64
COMMITTED = "2" * 64
GENERATION = "a" * 32
REFERENCE = "vault:" + "b" * 20 + ":" + "c" * 32


def reserve(requests, endpoint="login"):
    requests.reserve(REQUEST, NAME, endpoint, REVIEWED, GENERATION, REFERENCE)


def test_recover_published_reference_after_reopening_database(tmp_path):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as first:
        reserve(PasswordRequests(first), "transfer")
    with closing(sqlite3.connect(path)) as second:
        requests = PasswordRequests(second)
        record = requests.lookup(REQUEST, NAME, "transfer")
        assert record["state"] == "pending" and record["planned_ref"] == REFERENCE
        receipt = requests.result(record, revision=COMMITTED, generation=GENERATION, password_ref=REFERENCE)
        assert receipt == {"name": NAME, "endpoint": "transfer", "request_id": REQUEST,
                           "state": "succeeded", "revision": COMMITTED, "reviewed_revision": REVIEWED,
                           "credential_storage": "persistent",
                           "password_updated": True, "remote_checked": False}
        assert requests.lookup(REQUEST, NAME)["planned_ref"] is None
        assert requests.result(requests.lookup(REQUEST, NAME)) == receipt
        assert requests.result(record, revision=REVIEWED, generation=GENERATION) == receipt


@pytest.mark.parametrize(("revision", "generation", "password_ref"), [
    (REVIEWED, GENERATION, None),
    (COMMITTED, GENERATION, None),
    (REVIEWED, "d" * 32, None),
    (COMMITTED, "d" * 32, REFERENCE),
    (COMMITTED, None, None),
])
def test_interrupted_write_never_replays(tmp_path, revision, generation, password_ref):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as first:
        reserve(PasswordRequests(first))
    with closing(sqlite3.connect(path)) as second:
        requests = PasswordRequests(second)
        receipt = requests.result(requests.lookup(REQUEST, NAME), revision=revision,
                                  generation=generation, password_ref=password_ref)
        assert receipt["state"] == "unknown" and receipt["password_updated"] is False
        assert "revision" not in receipt
        assert requests.result(requests.lookup(REQUEST, NAME), revision=COMMITTED,
                               generation=GENERATION, password_ref=REFERENCE) == receipt
        with pytest.raises(RemoteError) as conflict:
            reserve(requests)
        assert conflict.value.code == "request_conflict"


def test_observed_abort_remains_not_applied_after_restart(tmp_path):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as first:
        requests = PasswordRequests(first)
        reserve(requests)
        requests.abort(REQUEST)
    with closing(sqlite3.connect(path)) as second:
        requests = PasswordRequests(second)
        receipt = requests.result(requests.lookup(REQUEST, NAME), revision=COMMITTED, generation=GENERATION)
        assert receipt["state"] == "not_applied" and receipt["revision"] == REVIEWED
        assert requests.succeed(REQUEST, COMMITTED) == receipt


def test_request_scope_and_completed_receipt_across_connections(tmp_path):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as writer, closing(sqlite3.connect(path)) as reader:
        a, b = PasswordRequests(writer), PasswordRequests(reader)
        assert b.lookup(REQUEST, NAME, "jump") is None
        reserve(a, "jump")
        stale = b.lookup(REQUEST, NAME, "jump")
        for name, endpoint in (("same-host-other-alias", "jump"), (NAME, "login")):
            with pytest.raises(RemoteError) as exc:
                b.lookup(REQUEST, name, endpoint)
            assert exc.value.code == "request_conflict"
        with pytest.raises(RemoteError) as wrong_revision:
            b.lookup(REQUEST, NAME, "jump", revision=COMMITTED)
        assert wrong_revision.value.code == "request_conflict"
        with pytest.raises(RemoteError) as collision:
            reserve(b, "jump")
        assert collision.value.code == "request_conflict"
        original = a.succeed(REQUEST, COMMITTED)
        assert b.result(stale, revision=REVIEWED, generation=GENERATION) == original
        assert b.succeed(REQUEST, "d" * 64) == original


def test_invalid_inputs_and_protect_outer_transactions(tmp_path):
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as db:
        requests = PasswordRequests(db)
        with pytest.raises(RemoteError) as invalid:
            requests.lookup("not a stable key", NAME)
        assert invalid.value.code == "invalid_request_id"
        with pytest.raises(RemoteError) as invalid:
            requests.reserve(REQUEST, NAME, "login", REVIEWED, GENERATION, "plain-test-secret")
        assert invalid.value.code == "invalid_argument"
        assert requests.lookup(REQUEST, NAME) is None

        db.execute("CREATE TABLE unrelated (value TEXT)")
        db.execute("INSERT INTO unrelated VALUES ('unfinished')")
        with pytest.raises(RuntimeError):
            reserve(requests)
        db.rollback()
        assert db.execute("SELECT value FROM unrelated").fetchall() == []
