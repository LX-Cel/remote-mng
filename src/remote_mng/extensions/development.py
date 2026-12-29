"""Exercise a local project as packaged without installing it or opening manager connections."""
import asyncio
from pathlib import Path
import secrets
import socket

from ..errors import RemoteError
from .access import Access, execute, valid_context
from .contract import MAX_MESSAGE, arguments, decode, keys, require
from .packages import Package, build, safe_file
from .worker import Workers


class FixtureAccess(Access):
    def __init__(self, action, scope, settings, fixtures):
        super().__init__(None, action, scope, settings)
        require(isinstance(fixtures, dict))
        self.fixtures = fixtures

    async def _read(self, permission):
        if permission in self.fixtures:
            return self.fixtures[permission]
        return await super()._read(permission)


async def test_route(package, cap):
    """Test the packaged route in both directions without a device or external endpoint."""
    from .transport import _connect
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.setblocking(False)
        target = {"host": "127.0.0.1", "port": listener.getsockname()[1]}
        stream, worker = await _connect(package, cap, target)
        try:
            with stream:
                async with asyncio.timeout(5):
                    peer, _ = await loop.sock_accept(listener)
                    with peer:
                        for sender, receiver in [(peer, stream), (stream, peer)]:
                            data = secrets.token_bytes(32)
                            await loop.sock_sendall(sender, data)
                            received = bytearray()
                            while len(received) < len(data):
                                part = await loop.sock_recv(receiver, len(data) - len(received))
                                require(part, "Transport closed during the loopback test")
                                received.extend(part)
                            require(received == data, "Transport corrupted loopback traffic")
        except (OSError, TimeoutError):
            raise RemoteError("extension_route_failed", "Transport loopback failed") from None
        finally:
            await worker.close()
    return {"connected": True}


async def develop(folder, *, test=False, action=None, data=None, context=None, fixture=None):
    path = Path(folder).resolve()
    meta = build(path)
    package = Package.from_path(meta["path"], meta["sha256"])
    cases = [{"action": action, "input": data or {}, "context": context or {}, "fixtures": fixture or {}}]
    if test and (path / "extension-tests.json").exists():
        cases = decode(safe_file(path, "extension-tests.json", MAX_MESSAGE))
        require(isinstance(cases, list) and 0 < len(cases) <= 100, "Use 1 to 100 test cases")
    workers = Workers()
    passed = 0
    failures = []
    try:
        for index, case in enumerate(cases):
            keys(case, {"action", "input", "context", "fixtures", "settings", "expected"})
            choices = package.spec["capabilities"]
            name = case.get("action") or choices[0]["id"]
            cap = next((item for item in choices if item["id"] == name), None)
            require(cap is not None, "Choose a declared capability")
            access = FixtureAccess(cap, valid_context(case.get("context", {})),
                                   arguments(case.get("settings", {}), package.spec.get("settings", {"type": "object"})),
                                   case.get("fixtures", {}))
            try:
                if "transport.routes" in cap["contributions"]:
                    require(not case.get("input"), "The loopback test does not accept a custom target")
                    result = await test_route(package, cap)
                else:
                    result = await execute(workers, package, cap, case.get("input", {}), access, lambda *_: None)
            except RemoteError as exc:
                if not test:
                    raise
                failures.append({"case": index + 1, "code": exc.code})
                continue
            if not test:
                return {"state": "succeeded", "output": result, "reads": sorted(access.reads)}
            if "expected" in case and result != case["expected"]:
                failures.append({"case": index + 1, "code": "output_mismatch"})
            else:
                passed += 1
        return {"state": "failed" if failures else "succeeded", "passed": passed, "failures": failures,
                "sha256": package.digest}
    finally:
        await workers.close()
