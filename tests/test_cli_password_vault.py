"""Local CLI credential entry, review, receipt and recovery behavior."""

import getpass
import io
import json
from pathlib import Path
import warnings

import pytest

from remote_mng import cli
from remote_mng.errors import RemoteError


@pytest.fixture
def rpc(monkeypatch):
    class LocalClient:
        calls = []
        responses = {}

        def __init__(self, home=None, autostart=True):
            self.caller = None
            self.home = Path(home or "state").resolve()

        async def call(self, method, params):
            self.calls.append((method, params))
            value = self.responses[method]
            if isinstance(value, Exception):
                raise value
            return value

    monkeypatch.setattr(cli, "Client", LocalClient)
    return LocalClient


def _vault(state="ready", protection="dpapi"):
    return {"state": state, "configured": state != "unconfigured", "backend": protection,
            "automatic_unlock": protection != "passphrase", "requires_passphrase": protection == "passphrase"}


def _review(vault=None):
    return {"name": "lab", "endpoint": "transfer", "host": "lab.invalid", "port": 22, "protocol": "ssh",
            "revision": "reviewed", "target_generation": "generation", "target_config_fingerprint": "fingerprint",
            "vault": vault or _vault()}


def _stdin(monkeypatch, value):
    stream = io.TextIOWrapper(io.BytesIO(value), encoding="ascii")
    monkeypatch.setattr(cli.sys, "stdin", stream)


def _tty(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(cli.sys, "stdin", Tty())


@pytest.mark.parametrize("flag", ["--expected-generation", "--expected-fingerprint"])
def test_password_stdin_rejects_replacement_before_reading_secret(rpc, monkeypatch, capsys, flag):
    rpc.responses["target.password.prepare"] = _review()
    monkeypatch.setattr(cli, "_read_secret", lambda *a, **k: pytest.fail("secret requested for a replaced target"))
    assert cli.main(["--json", "target", "password", "set", "lab", "--endpoint", "transfer",
                     "--revision", "reviewed", flag, "previous", "--stdin"]) != 0
    assert rpc.calls == [("target.password.prepare", {"name":"lab", "endpoint":"transfer"})]
    assert "target_binding_changed" in capsys.readouterr().out


def test_password_stdin_uses_exact_reviewed_binding_and_keeps_output_secret_free(rpc, monkeypatch, capsys):
    value = " leading 密码 trailing "
    _stdin(monkeypatch, (value + "\r\n").encode())
    rpc.responses.update({"target.password.status": {"state": "not_found"},
                          "target.password.prepare": _review(),
                          "target.password.set": {"state": "succeeded", "request_id": "run-1"}})
    assert cli.main(["--json", "target", "password", "set", "lab", "--endpoint", "transfer",
                     "--revision", "reviewed", "--request-id", "run-1", "--stdin"]) == 0
    assert rpc.calls == [
        ("target.password.status", {"name": "lab", "request_id": "run-1"}),
        ("target.password.prepare", {"name": "lab", "endpoint": "transfer"}),
        ("target.password.set", {"name": "lab", "endpoint": "transfer", "request_id": "run-1",
                                 "expected_revision": "reviewed", "expected_generation": "generation",
                                 "expected_fingerprint": "fingerprint", "password": value}),
    ]
    output = capsys.readouterr()
    assert json.loads(output.out)["state"] == "succeeded"
    assert value not in output.out + output.err


@pytest.mark.parametrize("state", ["succeeded", "not_applied", "unknown"])
def test_existing_password_request_is_read_before_any_input(rpc, monkeypatch, capsys, state):
    rpc.responses["target.password.status"] = {"state": state, "request_id": "existing", "endpoint": "login"}
    monkeypatch.setattr(cli, "_read_secret", lambda *a, **k: pytest.fail("Known requests do not read a new password"))
    assert cli.main(["--json", "target", "password", "set", "lab", "--request-id", "existing"]) == {
        "succeeded": 0, "not_applied": 1, "unknown": 2,
    }[state]
    assert rpc.calls == [("target.password.status", {"name": "lab", "request_id": "existing"})]
    assert json.loads(capsys.readouterr().out)["state"] == state


def test_existing_password_request_refuses_different_endpoint(rpc, monkeypatch, capsys):
    rpc.responses["target.password.status"] = {"state": "succeeded", "request_id": "existing", "endpoint": "transfer"}
    monkeypatch.setattr(cli, "_read_secret", lambda *a, **k: pytest.fail("A conflict does not read a new password"))
    assert cli.main(["--json", "target", "password", "set", "lab", "--request-id", "existing"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "request_conflict"
    assert rpc.calls == [("target.password.status", {"name": "lab", "request_id": "existing"})]


@pytest.mark.parametrize(("vault", "revision", "error"), [
    (_vault(), "stale", "config_conflict"),
    (_vault("unconfigured", "passphrase"), "reviewed", "credential_setup_required"),
    (_vault("locked", "passphrase"), "reviewed", "credential_locked"),
])
def test_password_preflight_errors_before_reading_input(rpc, monkeypatch, capsys, vault, revision, error):
    rpc.responses["target.password.prepare"] = _review(vault)
    monkeypatch.setattr(cli, "_read_secret", lambda *a, **k: pytest.fail("Unavailable requests do not read a password"))
    assert cli.main(["--json", "target", "password", "set", "lab", "--revision", revision]) == 1
    assert rpc.calls == [("target.password.prepare", {"name": "lab", "endpoint": "login"})]
    assert json.loads(capsys.readouterr().out)["error"]["code"] == error


@pytest.mark.parametrize("raw", [b"", b"sample\nother", b"x\0y", b"\xff", b"x" * (65536 + 1)],
                         ids=["empty", "multiline", "nul", "invalid-utf8", "too-long"])
def test_invalid_stdin_password_never_reaches_write_rpc(rpc, monkeypatch, capsys, raw):
    _stdin(monkeypatch, raw)
    rpc.responses["target.password.prepare"] = _review()
    assert cli.main(["--json", "target", "password", "set", "lab", "--stdin"]) == 1
    assert [method for method, _ in rpc.calls] == ["target.password.prepare"]
    result = capsys.readouterr()
    assert json.loads(result.out)["error"]["code"] == "invalid_credential"
    assert "sample" not in result.out + result.err


def test_hidden_prompt_refuses_getpass_echo_fallback(rpc, monkeypatch, capsys):
    _tty(monkeypatch)
    rpc.responses["target.password.prepare"] = _review()

    def would_echo(*args, **kwargs):
        warnings.warn("Synthetic warning", getpass.GetPassWarning)
        pytest.fail("The getpass warning must abort the echoed fallback")

    monkeypatch.setattr(cli.getpass, "getpass", would_echo)
    assert cli.main(["--json", "target", "password", "set", "lab"]) == 1
    assert [method for method, _ in rpc.calls] == ["target.password.prepare"]
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "credential_input_required"


def remember_args(home):
    return ["--json", "--home", str(home), "target", "password", "remember", "lab", "--apply",
            "--revision", "reviewed", "--credential-revision", "checked", "--expected-generation", "g",
            "--expected-fingerprint", "f", "--request-id", "existing"]


@pytest.mark.parametrize(("state", "code"), [("succeeded", 0), ("not_applied", 1), ("unknown", 2)])
def test_remember_login_receipt_matches_set_exit_status(rpc, capsys, tmp_path, state, code):
    result = {"request_id": "existing", "name": "lab", "state": state}
    rpc.responses["console.call"] = result
    assert cli.main(remember_args(tmp_path)) == code
    assert json.loads(capsys.readouterr().out) == result
    assert rpc.calls[0][1]["params"]["expected_credential_revision"] == "checked"
    rpc.responses["target.password.status"] = result
    assert cli.main(["--json", "target", "password", "status", "lab", "--request-id", "existing"]) == (
        2 if state == "unknown" else 0)


def test_unknown_remember_response_preserves_original_home_and_status_command(rpc, capsys, tmp_path):
    rpc.responses["console.call"] = RemoteError("daemon_unreachable", "Disconnected", {"outcome": "unknown"})
    home = tmp_path / "state directory"
    assert cli.main(remember_args(home)) == 2
    details = json.loads(capsys.readouterr().out)["error"]["details"]
    assert details["request_id"] == "existing"
    assert details["status_command"] == [
        "rmg", "--home", str(home), "target", "password", "status", "lab", "--request-id", "existing"]
    assert len(rpc.calls) == 1


def test_unknown_write_receipt_keeps_request_id_and_original_home(rpc, monkeypatch, capsys, tmp_path):
    _stdin(monkeypatch, b"synthetic-value")
    rpc.responses.update({"target.password.prepare": _review(),
                          "target.password.set": RemoteError("daemon_unreachable", "Disconnected", {"outcome": "unknown"})})
    home = str(tmp_path / "state directory")
    assert cli.main(["--json", "--home", home, "target", "password", "set", "lab", "--stdin"]) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    request_id = rpc.calls[-1][1]["request_id"]
    assert error["details"]["status_command"] == [
        "rmg", "--home", home, "target", "password", "status", "lab", "--request-id", request_id,
    ]
    assert error["details"]["request_id"] == request_id


def test_vault_system_setup_sends_no_secret(rpc, monkeypatch, capsys):
    rpc.responses.update({"vault.status": _vault("unconfigured"), "vault.setup": _vault()})
    monkeypatch.setattr(cli, "_read_secret", lambda *a, **k: pytest.fail("System protection needs no passphrase"))
    assert cli.main(["--json", "vault", "setup"]) == 0
    assert rpc.calls == [("vault.status", {}), ("vault.setup", {})]
    assert json.loads(capsys.readouterr().out)["state"] == "ready"


def test_vault_tty_setup_requires_matching_confirmation(rpc, monkeypatch, capsys):
    _tty(monkeypatch)
    rpc.responses["vault.status"] = _vault("unconfigured", "passphrase")
    values = iter(("synthetic-passphrase", "different-passphrase"))
    monkeypatch.setattr(cli.getpass, "getpass", lambda *a, **k: next(values))
    assert cli.main(["--json", "vault", "setup"]) == 1
    assert rpc.calls == [("vault.status", {})]
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "credential_confirmation_mismatch"


def test_vault_passphrase_unlock_reads_redirected_stdin(rpc, monkeypatch, capsys):
    _stdin(monkeypatch, "测试-passphrase\n".encode())
    rpc.responses.update({"vault.status": _vault("locked", "passphrase"),
                          "vault.unlock": _vault(protection="passphrase")})
    assert cli.main(["--json", "vault", "unlock", "--stdin"]) == 0
    assert rpc.calls == [("vault.status", {}), ("vault.unlock", {"passphrase": "测试-passphrase"})]
    result = capsys.readouterr()
    assert json.loads(result.out)["state"] == "ready"
    assert "测试-passphrase" not in result.out + result.err


def test_raw_password_flag_is_rejected_without_breaking_password_env(rpc, capsys):
    assert cli.main(["--json", "target", "add", "lab", "--host", "lab.invalid", "--password", "synthetic"]) == 2
    assert not rpc.calls
    assert "synthetic" not in capsys.readouterr().out
    parsed = cli.build_parser().parse_args(["target", "add", "lab", "--password-env", "DEVICE_PASSWORD"])
    assert parsed.password_env == "DEVICE_PASSWORD"
