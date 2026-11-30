import copy
import json

import pytest

from remote_mng.device_package_format import export_device, make_package, parse_package
from remote_mng.errors import RemoteError
from remote_mng.transports import _transfer_target


def test_portable_ssh_keeps_routes_and_restrictions_and_omits_local_authentication():
    raw = {
        "host": "board.example", "username": "developer", "protocol": "ssh", "port": 2201,
        "password_env": "SECRET_BOARD_PASSWORD", "passphrase_env": "SECRET_KEY_PASSPHRASE",
        "client_keys": ["C:/PRIVATE/KEY"], "known_hosts": "C:/PRIVATE/HOSTKEYS", "ssh_config": ["C:/PRIVATE/CONFIG"],
        "allowed_actions": ["transfer", "session"], "encoding": "utf-8", "cols": 120,
        "jump": {"host": "gateway.example", "port": 2202, "username": "jump-user", "client_keys": [],
                 "proxy": {"type": "socks5", "host": "proxy.example", "port": 1080,
                           "username_env": "SECRET_PROXY_USERNAME", "password_env": "SECRET_PROXY_PASSWORD"}},
    }
    row = export_device("开发板-A", raw, " 发布组 ")
    wire = json.dumps(make_package([row]), ensure_ascii=False)
    assert all(marker not in wire for marker in ("SECRET_", "C:/PRIVATE/", "password_env", "known_hosts"))
    assert parse_package(json.loads(wire)) == [row]
    assert row["group"] == "发布组"
    assert row["config"]["host"] == "board.example"
    assert row["config"]["port"] == 2201
    assert row["config"]["allowed_actions"] == ["transfer", "session"]
    assert row["config"]["cols"] == 120
    assert row["config"]["ssh_config"] == []
    assert row["config"]["jump"]["ssh_config"] == []
    assert row["config"]["jump"]["client_keys"] == []
    assert row["config"]["jump"]["proxy"] == {"type": "socks5", "host": "proxy.example", "port": 1080}
    assert {(item["route"], item["kind"]) for item in row["requirements"]} == {
        ("target", "password"), ("target", "passphrase"), ("target", "private_key"),
        ("target", "host_key"), ("target", "ssh_config"), ("jump", "proxy_auth"),
    }


def test_telnet_and_independent_ssh_transfer_keep_distinct_destinations_and_drop_login_input():
    raw = {"protocol": "telnet", "host": "console.example", "port": 2300, "username": "console-user",
           "login_steps": [{"expect": "password:", "send": "SECRET_LITERAL_LOGIN"}],
           "transfer": {"host": "sftp.example", "username": "files-user", "password_env": "SECRET_SFTP_PASSWORD",
                        "jump": {"host": "file-gateway.example", "username": "jump-user",
                                 "known_hosts": "SECRET_KNOWN_HOSTS_FILE"}}}
    row = export_device("console", raw)
    wire = json.dumps(make_package([row]))
    assert all(marker not in wire for marker in ("SECRET_", "login_steps", "password:"))
    config = row["config"]
    assert (config["protocol"], config["host"], config["port"], config["shell"]) == (
        "telnet", "console.example", 2300, "unknown")
    files = _transfer_target(config)
    assert (files["protocol"], files["host"], files["port"], files["username"]) == ("ssh", "sftp.example", 22, "files-user")
    assert files["jump"]["host"] == "file-gateway.example"
    assert files["ssh_config"] == files["jump"]["ssh_config"] == []
    assert row["requirements"] == [
        {"route": "target", "kind": "login_flow"}, {"route": "transfer", "kind": "password"},
        {"route": "transfer.jump", "kind": "host_key"},
    ]


def test_dropped_ssh_menu_cannot_make_file_route_inherit_terminal_jump():
    raw = {"host": "menu.example", "port": 2201, "jump": {"host": "jump.example"},
           "login_steps": [{"expect": "menu:", "send": "SECRET_MENU_SELECT"}],
           "transfer": {"host": "files.example", "username": "file-user"}}
    row = export_device("console", raw)
    config = row["config"]
    assert config["jump"]["host"] == "jump.example"
    assert config["transfer"]["jump"] is None
    assert config["transfer"]["port"] == 22
    assert _transfer_target(config)["jump"] is None
    assert row["requirements"] == [{"route": "target", "kind": "login_flow"}]
    without_files = export_device("console", {k: v for k, v in raw.items() if k != "transfer"})
    assert {"route": "transfer", "kind": "transfer_endpoint"} in without_files["requirements"]


@pytest.mark.parametrize("location,field,value", [
    ((), "password_env", "SECRET_LOCAL_ENV"),
    (("jump",), "password_ref", "SECRET_VAULT_REF"),
    (("proxy",), "password_env", "SECRET_PROXY_LOGIN"),
    (("transfer", "jump"), "client_keys", ["SECRET_PRIVATE_KEY_PATH"]),
    (("transfer",), "ssh_config", ["SECRET_LOCAL_CONFIG_PATH"]),
    ((), "login_flow", {"start": "SECRET_REMOTE_COMMAND"}),
    ((), "generation", "SECRET_OLD_GENERATION"),
    ((), "term_type", "SECRET_CONTROL\n"),
    ((), "port", True),
])
def test_import_rejects_nonportable_or_confused_connection_fields_without_echoing_input(location, field, value):
    raw = make_package([export_device("board", {"host": "box.example"})])
    endpoint = raw["devices"][0]["config"]
    for name in location:
        endpoint = endpoint.setdefault(name, {"host": "box.example"})
    endpoint[field] = value
    with pytest.raises(RemoteError, match="device|proxy") as rejected:
        parse_package(raw)
    assert rejected.value.code == "invalid_device_package"
    assert "SECRET_" not in json.dumps(rejected.value.as_dict())


def test_package_requires_a_version_distinct_names_and_unambiguous_requirements():
    row = export_device("board", {"host": "box.example"})
    with pytest.raises(RemoteError, match="duplicate device names"):
        make_package([row, row])
    with pytest.raises(RemoteError, match="between 1 and 1000"):
        make_package([])
    with pytest.raises(RemoteError, match="supported remote-mng"):
        parse_package({**make_package([row]), "version": True})
    malformed = copy.deepcopy(row)
    malformed["requirements"] = [{"route": "target", "kind": "password"}] * 2
    with pytest.raises(RemoteError, match="duplicate local setup requirement"):
        make_package([malformed])


def test_import_returns_independent_rows_and_disables_implicit_receiver_ssh_configuration():
    package = {"format": "remote-mng.devices", "version": 1,
               "devices": [{"name": "board", "config": {"host": "box.example", "jump": {"host": "gateway.example"}},
                            "requirements": []}]}
    row = parse_package(package)[0]
    assert row["config"]["port"] == 22
    assert row["config"]["ssh_config"] == row["config"]["jump"]["ssh_config"] == []
    row["config"]["jump"]["host"] = "different.example"
    assert package["devices"][0]["config"]["jump"] == {"host": "gateway.example"}


def test_import_rejects_an_implicit_ssh_transfer_host_for_telnet():
    package = {"format": "remote-mng.devices", "version": 1,
               "devices": [{"name": "terminal", "config": {"protocol": "telnet", "host": "console.example",
                                                           "transfer": {"username": "files"}}, "requirements": []}]}
    with pytest.raises(RemoteError, match="explicit SSH host"):
        parse_package(package)
