"""Loopback listeners for the console, Web IDE and independent update page."""
from contextlib import ExitStack
from socket import socket

from aiohttp import web


# https://fetch.spec.whatwg.org/#port-blocking
# A system-assigned ephemeral port can still be blocked by browsers.
RESTRICTED_PORTS = frozenset({
    0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
    101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179,
    389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601,
    636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
    6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080,
})


async def start_browser_site(runner):
    # Keep rejected ports bound (never listening) while the OS selects again.
    # Hand the accepted socket directly to aiohttp without a close/rebind race.
    with ExitStack() as rejected:
        for _ in range(len(RESTRICTED_PORTS) + 1):
            sock = socket()
            try:
                sock.bind(("127.0.0.1", 0))
                if sock.getsockname()[1] in RESTRICTED_PORTS:
                    rejected.enter_context(sock)
                    continue
                await web.SockSite(runner, sock).start()
                return
            except BaseException:
                sock.close()
                raise
    raise OSError("No browser-compatible loopback port available")
