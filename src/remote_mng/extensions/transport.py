"""One approved byte transport per connection. SSH keys and authentication stay in the host."""
import asyncio
import secrets
import socket

from ..errors import RemoteError
from .contract import require, validate
from .host import resolve
from .registry import Registry
from .worker import Worker


def resolve_route(registry, binding, *, metadata_only=False):
    return resolve(registry, binding["action"], binding["sha256"],
                   contribution="transport.routes", metadata_only=metadata_only)


async def open_route(home, target):
    if not home:
        raise RemoteError("extension_context", "An extension route requires the owning manager")
    package, action, _ = await asyncio.to_thread(resolve_route, Registry(home), target["transport"])
    return await _connect(package, action, target)


async def _connect(package, action, target):
    worker = Worker(package)
    worker.busy = True
    stream = None
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(package.spec["runtime"].get("timeout", 15)):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                listener.setblocking(False)
                route = {"host": target["host"], "port": target.get("port", 22),
                         "ticket": secrets.token_hex(32), "callback": listener.getsockname()[1]}
                payload = {"action": action["id"], "input": {}, "context": {"route": route}}

                async def deny(_):
                    raise RemoteError("extension_permission", "Transport workers cannot read manager data")

                response = await worker.invoke(payload, deny, lambda *_: None)
                validate(response, action["output"], "output")
                require(response == {"connected": True}, "Transport did not confirm the channel")
                stream, _ = await loop.sock_accept(listener)
                expected = route["ticket"].encode("ascii")
                ticket = bytearray()
                while len(ticket) < len(expected):
                    data = await loop.sock_recv(stream, len(expected) - len(ticket))
                    if not data:
                        break
                    ticket.extend(data)
                if not secrets.compare_digest(ticket, expected):
                    raise RemoteError("extension_route_rejected", "Transport callback could not be verified")
                return stream, worker
    except BaseException as error:
        if stream is not None:
            stream.close()
        await worker.close()
        if isinstance(error, (TimeoutError, OSError)):
            raise RemoteError("extension_route_failed", "Transport could not establish the connection") from None
        raise
