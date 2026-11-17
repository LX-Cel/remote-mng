"""The copied Agent request must locate the same manager without carrying its token."""
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.dashboard import install_dashboard
from remote_mng.runtime import command_prefix


@pytest.mark.parametrize(("system", "distro", "expected"), [
    ("Linux", "Ubuntu", "WSL Ubuntu"), ("Linux", "", "Linux"), ("Windows", "", "Windows PowerShell"),
])
async def test_workflow_authoring_context(tmp_path, monkeypatch, system, distro, expected):
    home = tmp_path / "user's isolated manager"
    manager = SimpleNamespace(config=SimpleNamespace(home=home), store=None)
    token = "console-access" * 4
    monkeypatch.setattr("remote_mng.dashboard.platform.system", lambda: system)
    monkeypatch.setenv("WSL_DISTRO_NAME", distro)
    app = web.Application()
    install_dashboard(app, manager, token, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        url = "/ui/api/workflows/authoring"
        assert (await client.get(url)).status == 401
        response = await client.get(url, headers={"Authorization": "Bearer " + token})
        assert response.status == 200 and token not in await response.text()
        context = (await response.json())["result"]
        assert set(context) == {"argv", "guide", "home", "system"}
        assert (context["home"], context["system"], context["argv"]) == (str(home), expected, command_prefix())
        assert Path(context["guide"]).is_file()
        assert "workflow save" in Path(context["guide"]).read_text(encoding="utf-8")
        assert not home.exists()
