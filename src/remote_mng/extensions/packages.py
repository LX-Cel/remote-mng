"""Reproducible allowlisted packages. Inspect and switch without importing add-on code."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import tempfile
import zipfile

from ..errors import RemoteError
from .contract import DIGEST, MAX_MESSAGE, document, filename, manifest, require

MAX_PACKAGE = 32 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify(data, digest):
    if not (isinstance(digest, str) and DIGEST.fullmatch(digest) and sha(data) == digest):
        raise RemoteError("extension_integrity", "Package does not match the approved SHA-256 digest")


def safe_file(root, name, limit=MAX_PACKAGE):
    path = Path(root) / filename(name)
    try:
        require(path.resolve(strict=True) == Path(root).resolve() / name and path.is_file()
                and not path.is_symlink(), "Expected a regular file inside the project")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise RemoteError("invalid_extension", f"Cannot read {name} in the project") from None
    require(len(data) <= limit, "File too large")
    return data


def atomic_bytes(dest, data, *, executable=False):
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, path = tempfile.mkstemp(dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        if executable:
            os.chmod(path, 0o700)
        os.replace(path, dest)
    finally:
        Path(path).unlink(missing_ok=True)


def archive(files):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        for name in sorted(files):
            info = zipfile.ZipInfo(filename(name))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            out.writestr(info, files[name])
    return buffer.getvalue()


def unpack(data, limit=MAX_PACKAGE, count=256):
    """Never extract an archive directly. Reject duplicates even on case-sensitive systems."""
    require(len(data) <= limit, "Package too large")
    try:
        with zipfile.ZipFile(BytesIO(data)) as package:
            entries = package.infolist()
            require(len(entries) <= count and sum(e.file_size for e in entries) <= limit)
            files, seen = {}, set()
            for entry in entries:
                name = filename(entry.orig_filename)
                require(name == entry.filename and name.lower() not in seen and
                        stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                        and entry.compress_type == zipfile.ZIP_STORED and not entry.flag_bits & 1,
                        "Expected distinct regular files in an uncompressed package")
                seen.add(name.lower())
                files[name] = package.read(entry)
            require(not any(str(p).lower() in seen for name in files for p in Path(name).parents
                            if p != Path(".")), "Conflicting paths")
            return files
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, EOFError):
        raise RemoteError("invalid_extension", "Cannot open the package") from None


@dataclass(frozen=True)
class Description:
    spec: dict
    digest: str

    @property
    def permissions(self):
        capabilities = self.spec["capabilities"]
        return sorted({p for action in capabilities for p in action["permissions"]} |
                      {"event." + event for action in capabilities for event in action["events"]})

    def describe(self):
        return {**self.spec, "sha256": self.digest, "permissions": self.permissions}


@dataclass(frozen=True)
class Package(Description):
    files: dict[str, bytes]

    @classmethod
    def read(cls, data, digest=None):
        if digest is not None:
            verify(data, digest)
        files = unpack(data)
        require("extension.yaml" in files, "Missing extension.yaml")
        return cls(manifest(files), digest or sha(data), files)

    @classmethod
    def from_path(cls, path, digest=None):
        path = Path(path).resolve()
        return cls.read(safe_file(path.parent, path.name), digest)

    def materialize(self, root):
        """Only temporary working copies are ever executed. A restart reloads the verified package."""
        runtime = self.spec["runtime"]
        for name, content in self.files.items():
            atomic_bytes(root / name, content, executable=(
                name == runtime.get("entry") and runtime.get("language") == "native"))


def build(folder, out=None):
    folder = Path(folder).resolve()
    data = safe_file(folder, "extension.yaml", MAX_MESSAGE)
    spec = document(data)
    files = {"extension.yaml": data}
    paths = spec.get("files", [])
    require(isinstance(paths, list) and len(paths) <= 256)
    paths = list(paths)
    runtime = spec.get("runtime")
    if isinstance(runtime, dict) and runtime.get("type") == "process":
        paths.append(runtime.get("entry"))
    actions = spec.get("capabilities")
    require(isinstance(actions, list) and len(actions) <= 32)
    for action in actions:
        require(isinstance(action, dict))
        paths.extend(action[name] for name in ("input", "output") if isinstance(action.get(name), str))
    left = MAX_PACKAGE - len(data)
    for path in paths:
        name = filename(path)
        if name not in files:
            files[name] = safe_file(folder, name, left)
            left -= len(files[name])
    content = archive(files)
    package = Package.read(content)
    name = f"{package.spec['id']}-{package.spec['version']}.rmgx"
    dest = (Path(out) if out else folder / "dist").resolve() / name
    require(dest not in (folder / path for path in files), "Use a separate output directory")
    atomic_bytes(dest, content)
    return {**package.describe(), "path": str(dest)}
