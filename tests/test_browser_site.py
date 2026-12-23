"""The browser must be able to open the port returned by every local UI."""
import socket

from aiohttp import web
import pytest

from remote_mng import browser_site


@pytest.mark.asyncio
async def test_browser_server_retries_restricted_ports_before_listening(monkeypatch):
    # Some Windows ephemeral ranges begin at 1024. Simulate two reserved
    # choices without binding those ports on the machine running the test.
    class Reserved(socket.socket):
        def __init__(self, port):
            super().__init__()
            self.port = port

        def getsockname(self):
            return "127.0.0.1", self.port

        def listen(self, *args):
            pytest.fail("A browser-restricted port must never enter listen()")

    blocked = [Reserved(6000), Reserved(10080)]
    options = iter(blocked)

    def candidate():
        if sock := next(options, None):
            return sock
        assert all(item.fileno() >= 0 for item in blocked)
        return socket.socket()

    monkeypatch.setattr(browser_site, "socket", candidate)
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        await browser_site.start_browser_site(runner)
        assert all(sock.fileno() == -1 for sock in blocked)
        (address,) = runner.addresses
        assert address[0] == "127.0.0.1"
        assert address[1] not in browser_site.RESTRICTED_PORTS
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_browser_server_releases_socket_on_start_failure(monkeypatch):
    created = []

    def candidate():
        created.append(socket.socket())
        return created[-1]

    async def fail(self):
        raise OSError("listen failed")

    monkeypatch.setattr(browser_site, "socket", candidate)
    monkeypatch.setattr(web.SockSite, "start", fail)
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        with pytest.raises(OSError, match="listen failed"):
            await browser_site.start_browser_site(runner)
        assert created and all(sock.fileno() == -1 for sock in created)
    finally:
        await runner.cleanup()
