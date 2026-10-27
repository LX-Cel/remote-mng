"""Older releases must not silently ignore interactive task holds."""
import sqlite3

import pytest

from remote_mng.config import atomic_json, ensure_config_compatible
from remote_mng.errors import RemoteError


def test_test_configuration_prevents_unsafe_downgrade(tmp_path):
    config = {"targets": {}, "testing": {"devices": {"board": {"enabled": True}}}}
    atomic_json(tmp_path / "config.json", config)
    original = (tmp_path / "config.json").read_bytes()
    with pytest.raises(RemoteError) as error:
        ensure_config_compatible(tmp_path, "0.8.0")
    assert error.value.code == "config_version_incompatible"
    assert error.value.details["minimum_version"] == "0.9.0"
    assert (tmp_path / "config.json").read_bytes() == original
    ensure_config_compatible(tmp_path, "0.9.0")


def test_removing_configuration_does_not_hide_persistent_test_history(tmp_path):
    database = tmp_path / "state.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE testing_runs(id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO testing_runs VALUES('held-history')")
    connection.commit()
    connection.close()
    with pytest.raises(RemoteError):
        ensure_config_compatible(tmp_path, "0.8.1")
    # The read-only check must not leave a file handle behind on Windows.
    database.rename(tmp_path / "archived.sqlite3")


def test_unused_testing_schema_does_not_forbid_existing_rollbacks(tmp_path):
    connection = sqlite3.connect(tmp_path / "state.sqlite3")
    connection.execute("CREATE TABLE testing_runs(id TEXT PRIMARY KEY)")
    connection.close()
    ensure_config_compatible(tmp_path, "0.8.0")
