"""Stage a checked standalone download and its exact SHA-256 sidecar."""
import hashlib
from pathlib import Path
import stat

from release_handoff import checksum
from remote_mng import skill_install


def asset_pair(output: Path, version: str, name: str, data: bytes, *, verify: bool):
    digest = hashlib.sha256(data).hexdigest()
    output = output.absolute()
    skill_install._safe_chain(output, directory=True)
    pending = {}
    for filename, payload in ((name, data), (name + ".sha256", checksum(digest, name))):
        path = output / filename
        skill_install._safe_chain(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if verify:
                raise ValueError(f"Missing release asset: {filename}") from None
            pending[path] = payload
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != len(payload) or path.read_bytes() != payload):
            raise ValueError(f"Unexpected release asset: {filename}")
    if pending:
        output.mkdir(parents=True, exist_ok=True)
        for path, payload in pending.items():
            with path.open("xb") as handle:
                handle.write(payload)
    return {"version": version, "asset": name, "bytes": len(data), "sha256": digest}
