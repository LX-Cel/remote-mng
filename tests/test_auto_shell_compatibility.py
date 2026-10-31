import json

import pytest

from remote_mng.config import ensure_config_compatible
from remote_mng.errors import RemoteError


@pytest.mark.parametrize("target", [
    {"protocol": "telnet", "shell": "auto"},
    {"protocol": "telnet", "shell": "unknown", "transfer": {"shell": "auto"}},
])
def test_downgrade_preserves_auto_settings_instead_of_starting_incompatible_version(tmp_path, target):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"targets": {"lab": target}}))
    before = path.read_bytes()
    with pytest.raises(RemoteError) as error:
        ensure_config_compatible(tmp_path, "0.11.0")
    assert error.value.code == "config_version_incompatible"
    assert error.value.details["minimum_version"] == "0.11.1"
    assert path.read_bytes() == before
    ensure_config_compatible(tmp_path, "0.11.1")


def test_legacy_shell_settings_allow_compatible_rollback(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"targets": {"lab": {"shell": "posix"}}}))
    ensure_config_compatible(tmp_path, "0.11.0")
