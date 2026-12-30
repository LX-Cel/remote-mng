"""SSH alias onboarding, explicit overrides, privacy and reviewed local handoff."""
# ruff: noqa: F811 -- pytest injects fixtures by name.
import io
from pathlib import Path

import pytest

from remote_mng import cli
from remote_mng.config import Config
from remote_mng.errors import RemoteError
from remote_mng.ssh_onboarding import preview_ssh
from remote_mng.transports import run_command
from test_console_api import headers, post, real_console, state  # noqa: F401
from test_console_usability_frontend import NODE, run_node
from test_transports import ssh_target  # noqa: F401


@pytest.fixture
def ssh_file(monkeypatch, tmp_path):
    root = tmp_path / "isolated"
    path = root / ".ssh" / "config"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("HOME", str(root))
    return path


def test_missing_local_account_keeps_explicit_ssh_username(ssh_file, monkeypatch):
    def unavailable():
        raise ModuleNotFoundError("pwd")

    monkeypatch.setattr("getpass.getuser", unavailable)
    assert preview_ssh("ops@board")["config"]["username"] == "ops"
    with pytest.raises(RemoteError) as exc:
        preview_ssh("board")
    assert exc.value.code == "invalid_ssh_connection"


def test_effective_port_for_alias_only_when_port_not_explicit(ssh_file, tmp_path):
    ssh_file.write_text("Host lab\n  Port 2222\nHost * !other\n  Port 2233\n", encoding="utf-8")
    config = Config(tmp_path / "mgr")
    assert config.put("lab", {"host": "lab"})["config"]["port"] == 2222
    assert config.put("explicit", {"host": "lab", "port": 22})["config"]["port"] == 22
    assert config.put("none", {"host": "lab", "ssh_config": []})["config"]["port"] == 22
    assert config.put("wild", {"host": "custom"})["config"]["port"] == 2233
    assert config.put("negated", {"host": "other"})["config"]["port"] == 22
    assert config.put("tn", {"host": "lab", "protocol": "telnet"})["config"]["port"] == 23
    ssh_file.write_text("Host lab\n Port 2223\n", encoding="utf-8")
    assert config.target("lab")["port"] == 2222


def test_static_paste_preserves_paths_and_resolves_one_jump(ssh_file):
    (ssh_file.parent / "conf.d").mkdir()
    (ssh_file.parent / "conf.d" / "jump.conf").write_text(
        "Host gateway\n  HostName 127.0.0.2\n  Port 222\n  User jumpuser\n", encoding="utf-8")
    ssh_file.write_text(
        "Include conf.d/*.conf\nHost board alias\n Hostname=127.0.0.1\n Port 2022\n"
        ' User developer\n IdentityFile "~/.ssh/key pair"\n ProxyJump gateway\n'
        "Host *\n  Port 22\n", encoding="utf-8")
    assert preview_ssh() == {"aliases": ["alias", "board", "gateway"], "truncated": False}
    suggested = preview_ssh("board")
    assert suggested == {
        "name": "board",
        "config": {"protocol": "ssh", "host": "127.0.0.1", "port": 2022, "username": "developer",
                   "ssh_config": [], "client_keys": ["~/.ssh/key pair"],
                   "jump": {"protocol": "ssh", "host": "127.0.0.2", "port": 222,
                            "username": "jumpuser", "ssh_config": []}},
    }
    explicit = preview_ssh('ssh -p22 -i "~/.ssh/another key" -J ops@gateway:23 root@alias')
    assert explicit["config"]["port"] == 22
    assert explicit["config"]["username"] == "root"
    assert explicit["config"]["client_keys"] == ["~/.ssh/another key"]
    assert explicit["config"]["jump"] == {**suggested["config"]["jump"], "username": "ops", "port": 23}
    assert preview_ssh("ssh alias -p 2223")["config"]["port"] == 2223
    assert preview_ssh("ssh -l user [2001:db8::1]")["config"]["host"] == "2001:db8::1"


@pytest.mark.parametrize("connection", [
    "ssh -p 0 lab", "ssh -p 65536 lab", "ssh -p22 -p33 lab", "ssh user:secret@board",
    "ssh lab uname", "ssh -o ProxyCommand=secret lab", "ssh -J hop1,hop2 lab", "ssh lab\nsecret",
    "ssh lab; secret", "ssh $(secret)@lab", "ssh 'lab", "ssh -i relative-key lab", "ssh -F secret lab",
])
def test_invalid_input_not_executed_or_echoed(ssh_file, connection):
    with pytest.raises(RemoteError) as exc:
        preview_ssh(connection)
    assert exc.value.code == "invalid_ssh_connection"
    assert "secret" not in str(exc.value.as_dict())


@pytest.mark.parametrize("option", ["Match exec secret", "ProxyCommand secret", "RemoteCommand secret",
                                     "HostKeyAlias secret", "Include ../secret", "Include secret"])
def test_dynamic_config_cannot_execute_or_redirect(monkeypatch, ssh_file, option):
    monkeypatch.setattr("asyncssh.config._exec", lambda arg: pytest.fail("Match exec ran"))
    ssh_file.write_text("Host board\n " + option, encoding="utf-8")
    with pytest.raises(RemoteError) as exc:
        preview_ssh("board")
    assert "secret" not in str(exc.value.as_dict())


def test_top_level_include_cannot_escape_local_directory(ssh_file):
    ssh_file.write_text("Include ../secret\nHost board\n HostName 127.0.0.1\n", encoding="utf-8")
    with pytest.raises(RemoteError) as error:
        preview_ssh("board")
    assert error.value.code == "invalid_ssh_connection"


async def test_cli_preview_reads_no_credentials_or_connections(monkeypatch, ssh_file):
    ssh_file.write_text("Host lab\n HostName 127.0.0.1\n User tester\n Port 2345\n"
                        " IdentityFile ~/.ssh/unavailable\n", encoding="utf-8")
    monkeypatch.setattr("asyncssh.connect", lambda *args, **kwargs: pytest.fail("Preview attempted a connection"))
    parser = cli.build_parser()
    prefix = ["--json", "target", "ssh-preview"]
    assert await cli.dispatch(parser.parse_args(prefix)) == {"aliases": ["lab"], "truncated": False}
    assert await cli.dispatch(parser.parse_args([*prefix, "ssh lab"])) == preview_ssh("lab")


@pytest.mark.parametrize("input_flag", ["--stdin", "-"])
async def test_connection_from_pipe_and_windows_bom_is_one_local_address(input_flag, monkeypatch):
    from remote_mng import admin_cli

    parser = cli.build_parser()
    line = "telnet 127.0.0.87 12745"

    class LocalClient:
        async def call(self, method, params):
            assert method == "console.call" and params["action"] == "target.enroll"
            return params["params"]["connection"]

    def pipe():
        wrapper = io.TextIOWrapper(io.BytesIO((line + "\r\n").encode("utf-8-sig")))
        monkeypatch.setattr("sys.stdin", wrapper)

    pipe()
    preview = await cli.dispatch(parser.parse_args(["target", "ssh-preview", input_flag]))
    assert preview["config"]["port"] == 12745
    pipe()
    args = parser.parse_args(["target", "enroll", input_flag])
    assert await admin_cli.dispatch(LocalClient(), args, cli._read_json, cli._read_secret) == line
    with pytest.raises(RemoteError) as error:
        parser.parse_args(["target", "enroll", "other", "--stdin"])
    assert error.value.code == "invalid_arguments"


async def test_one_line_enrolment_equivalent_routes_are_idempotent(real_console, ssh_file, monkeypatch):
    client, manager, _ = real_console
    ssh_file.write_text("Host studio\n HostName 127.0.0.1\n Port 2322\n User tester\n", encoding="utf-8")
    monkeypatch.setattr("asyncssh.connect", lambda *a, **k: pytest.fail("Adding is local only"))
    async def enroll(connection):
        response = await post((client, manager), "admin/target.enroll", {"connection": connection})
        assert response.status == 200
        return (await response.json())["result"]

    first = await enroll("studio")
    assert first["name"] == "studio" and first["created"]
    before = manager.config.read()
    for connection in ("ssh -p 2322 tester@127.0.0.1", "tester@127.0.0.1:2322", "ssh studio"):
        saved = await manager.dispatch("console.call", {"action": "target.enroll", "params": {"connection": connection}})
        assert not saved["created"] and saved["target_generation"] == first["target_generation"]
        assert manager.config.read() == before
    for address in ("ssh tester@[::1]", "telnet [::1] 2324"):
        ipv6 = await enroll(address)
        assert ipv6["created"] and not ipv6["name"].startswith("-")
        assert manager.config.target(ipv6["name"])["host"] == "::1"
        assert (await enroll(address))["created"] is False
    other = await enroll("ssh -p 2323 tester@studio")
    assert other["name"] != "studio" and other["target_generation"] != first["target_generation"]
    telnet = await enroll("telnet 127.0.0.1 2324")
    config = manager.config.target(telnet["name"])
    assert config["protocol"] == "telnet" and config["port"] == 2324 and not config["login_steps"]
    for value in ("telnet host 23 secret", "ssh user:secret@host", "ssh host\nsecret", "telnet://secret@host"):
        with pytest.raises(RemoteError) as invalid:
            await manager.dispatch("console.call", {"action": "target.enroll", "params": {"connection": value}})
        assert "secret" not in str(invalid.value)


async def test_enroll_resolves_the_original_alias_after_local_pinning(real_console, ssh_file, tmp_path):
    _, manager, target = real_console
    admin = manager.console.administration

    def alias(filename):
        ssh_file.write_text(f'Host lab\n HostName 127.0.0.1\n Port {target["port"]}\n User tester\n'
                            f' UserKnownHostsFile "{(tmp_path / filename).as_posix()}"\n', encoding="utf-8")

    alias("empty_hosts")
    first = await admin.call("target.enroll", {"connection": "lab"})
    probe = await admin.call("hostkey.probe", {"name": "lab"})
    assert not probe["trusted"]
    await admin.call("hostkey.trust", {"probe_id": probe["probe_id"], "fingerprint": probe["fingerprint"],
                                     "expected_revision": probe["revision"], "confirmed": True, "dry_run": False})
    restored = await admin.call("target.enroll", {"connection": "ssh lab"})
    assert restored["name"] == "lab" and not restored["created"]
    assert restored["target_generation"] == first["target_generation"]
    assert (await admin.call("hostkey.probe", {"name": "lab"}))["trusted"]
    alias("other_hosts")
    distinct = await admin.call("target.enroll", {"connection": "lab"})
    assert distinct["created"] and distinct["name"] != "lab"
    assert not (await admin.call("hostkey.probe", {"name": distinct["name"]}))["trusted"]


async def test_alias_preview_http_review_and_verified_ssh(real_console, ssh_file, monkeypatch):
    client, manager, target = real_console
    path = "admin/target.ssh-preview"
    endpoint = "/ui/api/" + path
    ssh_file.write_text(f'Host lab\n HostName 127.0.0.1\n Port {target["port"]}\n User tester\n'
                        f' UserKnownHostsFile "{Path(target["known_hosts"]).as_posix()}"\n', encoding="utf-8")
    assert (await client.post(endpoint, headers=headers(client, origin=False), json={})).status == 403
    assert (await post((client, manager), path, {"file": "not-allowed"})).status == 400
    assert (await (await post((client, manager), path)).json())["result"]["aliases"] == ["lab"]
    unsafe = await post((client, manager), path, {"connection": "ssh lab secret"})
    assert unsafe.status == 400 and "secret" not in await unsafe.text()
    assert "secret" not in str(manager.store.list("console_audit"))
    draft = (await (await post((client, manager), path, {"connection": "ssh lab"})).json())["result"]
    before = await state(real_console)
    assert not before["targets"] and not manager.sessions
    assert draft["config"]["port"] == target["port"]
    params = {**draft, "mode": "create", "expected_revision": before["revision"]}
    preview = await post((client, manager), "admin/target.save", {**params, "dry_run": True})
    assert preview.status == 200 and not manager.config.read()["targets"]
    monkeypatch.setattr("asyncssh.config._exec", lambda arg: pytest.fail("Match exec ran after preview"))
    ssh_file.write_text("Host *\n Hostname changed.invalid\n Port 22\nMatch exec secret\n", encoding="utf-8")
    applied = await post((client, manager), "admin/target.save", {**params, "dry_run": False})
    assert applied.status == 200
    saved = manager.config.target("lab")
    assert saved["port"] == target["port"] and saved["host"] == "127.0.0.1"
    assert (await run_command(saved, "check-result"))["exit_code"] == 7


async def test_manual_file_port_applies_during_review_and_connect(real_console, ssh_file):
    client, manager, target = real_console
    ssh_file.write_text(f'Host fixture\n HostName 127.0.0.1\n Port {target["port"]}\n', encoding="utf-8")
    cfg = {**target, "host": "fixture", "ssh_config": [str(ssh_file)]}
    del cfg["port"]
    params = {"name": "board", "mode": "create", "config": cfg, "expected_revision": (await state(real_console))["revision"]}
    preview = await post((client, manager), "admin/target.save", {**params, "dry_run": True})
    assert (await preview.json())["result"]["config"]["port"] == target["port"]
    saved = manager.config.put("board", cfg)["config"]
    assert (await run_command(saved, "check-result"))["exit_code"] == 7


@pytest.mark.skipif(not NODE, reason="Node is required to exercise the console UI")
def test_quick_preview_preserves_newer_drafts_and_submits_only_on_save():
    run_node(r"""
(async()=>{
  const item={name:'board',config:{protocol:'ssh',host:'host.test',port:2222,username:'tester',ssh_config:[],
    jump:{host:'hop.test',port:222,username:'ops',ssh_config:[]}}};
  let done;
  customApi=(path,method,params)=>{
    if(path==='admin/target.ssh-preview')return params.connection==='slow'?new Promise(r=>{done=r}):
      params.connection?structuredClone(item):{aliases:['board','slow']};
  };
  load();await flush();await $('add-device').click();await $('device-options-toggle').click();
  const input=$('device-host');
  await input.fire('focus');assert.equal($('device-ssh-aliases').children[0].value,'board');
  input.value='slow';await input.fire('input');const delayed=input.fire('change');await flush();
  input.value='board';await input.fire('input');done({...item,name:'other'});await delayed;
  assert(!$('change-dialog').open);assert.equal($('device-name').value,'board');
  await input.fire('change');
  assert.equal(input.value,'host.test');assert(!$('change-dialog').open);
  await submit();
  assert.equal($('device-username').value,'tester');assert.equal($('device-port').value,'2222');
  assert(!$('change-dialog').open);
  const requests=calls.filter(c=>c.path==='admin/target.save');
  assert.deepEqual(requests.map(c=>c.params.dry_run),[true,false]);
  assert.equal(requests[1].params.config.host,'host.test');
  assert.equal(requests[1].params.config.jump.host,'hop.test');
  assert.equal(requests[1].params.config.jump.username,'ops');
  assert.equal(requests[1].params.config.jump.port,222);
  assert.equal(requests[0].params.config.ssh_config.length,0);
  assert(!calls.some(c=>c.path.startsWith('sessions/')||c.path.endsWith('/connection-test')));
  assert.equal(configState.targets[0].name,'board');assert.equal(configState.targets.length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")
