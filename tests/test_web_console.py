"""The forwarded console has its own listener, origin and browser credentials."""
from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest

from remote_mng import web_console
from remote_mng.client import Client
from remote_mng.daemon import run
from remote_mng.errors import RemoteError


def test_canonical_web_origin_accepts_only_a_dedicated_https_origin():
    for supplied, canonical in [
        ("https://Lab-123.Example.Test:443/", "https://lab-123.example.test"),
        ("https://lab-123.example.test:8443", "https://lab-123.example.test:8443"),
    ]:
        assert web_console.canonical_web_origin(supplied) == canonical

    for invalid in [
        None,
        "http://lab.example.test",
        "https://localhost",
        "https://127.0.0.1",
        "https://[::1]",
        "https://lab.example.test/proxy/123",
        "https://lab.example.test?next=/",
        "https://lab.example.test#open",
        "https://user@lab.example.test",
        "https://lab.example.test:/",
        "https://lab.example.test:0",
        "https://lab.example.test:65536",
        "https://lab.example.test/\n",
        "https://lab.example.test\\",
    ]:
        with pytest.raises(RemoteError) as rejected:
            web_console.canonical_web_origin(invalid)
        assert rejected.value.code == "invalid_web_ide_origin"


async def test_web_console_rpc_launch_origin_and_session_boundaries(tmp_path, monkeypatch):
    now = 1000
    monkeypatch.setattr(web_console, "monotonic", lambda: now)
    client = Client(home=tmp_path, autostart=False)
    daemon = asyncio.create_task(run(tmp_path))
    old_origin = "https://first.lab.example.test"
    new_origin = "https://second.lab.example.test"
    try:
        async with asyncio.timeout(10):
            while not client.info():
                await asyncio.sleep(0.01)
        local = urlsplit((await client.call("server.ui"))["url"])
        local_url = f"http://{local.netloc}"
        local_auth = {"Authorization": "Bearer " + parse_qs(local.fragment)["token"][0]}

        async with aiohttp.ClientSession(trust_env=False) as browser:
            async def request(method, base, path, *, status, headers=None, body=None):
                async with browser.request(method, base + path, headers=headers, json=body) as response:
                    assert response.status == status
                    return response.headers, await response.text()

            _, html = await request("GET", local_url, "/ui/", status=200)
            assert "rmg-console-scope" not in html
            await request("POST", local_url, "/rpc", status=403, headers=local_auth,
                          body={"method": "server.ui.web.prepare", "params": {}})

            prepared = await client.call("server.ui.web.prepare")
            port = prepared["port"]
            assert port != int(local.netloc.split(":")[1])
            assert await client.call("server.ui.web.prepare") == prepared
            web_url = f"http://127.0.0.1:{port}"
            await request("GET", web_url, "/ui/", status=403)
            await request("POST", web_url, "/rpc", status=404,
                          headers={"Authorization": "Bearer " + client.info()["token"]},
                          body={"method": "server.status", "params": {}})

            async def issue(origin):
                opened = await client.call("server.ui.web.open", {"port": port, "origin": origin})
                location = urlsplit(opened["url"])
                assert opened["scope"] == "web_ide_console"
                assert f"{location.scheme}://{location.netloc}" == origin
                assert location.path == "/ui/" and not location.query
                return parse_qs(location.fragment)["launch"][0]

            async def redeem(origin, launch):
                async with browser.post(web_url + "/ui/api/launch", headers={"Origin": origin},
                                        json={"launch": launch}) as response:
                    assert response.status == 200
                    assert response.headers["Cache-Control"] == "no-store"
                    return {"Authorization": "Bearer " + (await response.json())["result"]["token"]}

            with pytest.raises(RemoteError) as rejected:
                await client.call("server.ui.web.open", {"port": local.port, "origin": old_origin})
            assert rejected.value.code == "web_ide_port_changed"

            launch = await issue(old_origin)
            headers, html = await request("GET", web_url, "/ui/", status=200, headers={"Host": urlsplit(old_origin).netloc})
            assert headers["X-Frame-Options"] == "DENY"
            assert 'name="rmg-console-scope" content="web_ide_console"' in html
            await request("GET", web_url, "/ui/", status=403, headers={
                "Host": "unknown.example.test", "X-Forwarded-Host": urlsplit(old_origin).netloc,
            })
            await request("GET", web_url, "/ui/api/overview", status=401, headers=local_auth)
            launch_route = "/ui/api/launch"
            await request("POST", web_url, launch_route, status=403, body={"launch": launch})
            await request("POST", web_url, launch_route, status=403, headers={"Origin": "https://other.example.test"},
                          body={"launch": launch})
            web_auth = await redeem(old_origin, launch)
            await request("POST", web_url, launch_route, status=401, headers={"Origin": old_origin},
                          body={"launch": launch})

            overview = "/ui/api/overview"
            await request("GET", web_url, overview, status=200, headers=web_auth)
            await request("GET", web_url, overview, status=401,
                          headers=[*web_auth.items(), ("Authorization", "Bearer invalid")])
            await request("GET", local_url, overview, status=401, headers=web_auth)
            await request("GET", web_url, "/ui/api/update", status=403, headers=web_auth)
            await request("POST", web_url, "/ui/api/admin/device_group.list", status=200,
                          headers={**web_auth, "Origin": old_origin}, body={})

            expired = await issue(old_origin)
            now += 121
            await request("POST", web_url, launch_route, status=401, headers={"Origin": old_origin},
                          body={"launch": expired})
            old_unused = await issue(old_origin)
            await request("GET", web_url, overview, status=200, headers=web_auth)

            new_launch = await issue(new_origin)
            await request("GET", web_url, overview, status=403, headers={**web_auth, "Origin": old_origin})
            await request("GET", web_url, overview, status=401, headers=web_auth)
            await request("POST", web_url, launch_route, status=401, headers={"Origin": new_origin},
                          body={"launch": old_unused})
            new_auth = await redeem(new_origin, new_launch)
            await request("GET", web_url, overview, status=200, headers=new_auth)
            await request("GET", local_url, overview, status=200, headers=local_auth)
            now += 8 * 60 * 60 + 1
            await request("GET", web_url, overview, status=401, headers=new_auth)

            assert (await client.call("server.stop"))["stopping"]
            await asyncio.wait_for(daemon, timeout=10)
            with pytest.raises(aiohttp.ClientConnectionError):
                await request("GET", web_url, "/ui/", status=200)
    finally:
        if not daemon.done():
            daemon.cancel()
        await asyncio.gather(daemon, return_exceptions=True)
