"""Publish verified SFTP files and transfer legacy SCP files on an owned connection."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
from pathlib import Path
import posixpath
import re
import shlex
import stat
import threading
from typing import Any
import uuid
import weakref

import asyncssh

from .connection_routes import enrich
from .errors import RemoteError
from .transport_errors import transport_error


# Coordinate final publication by this manager. A third-party writer on the
# device is outside the lock, so re-read the selected file immediately before rename.
_REMOTE_PUBLICATIONS = weakref.WeakValueDictionary()
_LOCAL_PUBLICATIONS = tuple(threading.Lock() for _ in range(64))
# AsyncSSH splits a large operation into parallel requests within the peer's
# negotiated limits. Bound the buffer per worker and still read through EOF.
_SFTP_WINDOW = 1024 * 1024


def _check_download_size(size: int | None, max_bytes: int | None) -> None:
    if max_bytes is not None and size is not None and size > max_bytes:
        raise RemoteError("file_too_large", "File exceeds the allowed download size",
                          {"limit_bytes": max_bytes})


def _hash_local(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(131072), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def hash_sftp_file(sftp: Any, path: str, max_bytes: int | None = None) -> str:
    digest, _ = await _remote_digest_size(sftp, path, max_bytes)
    return digest


def _read_window(offset, expected_size):
    if expected_size is None or offset >= expected_size:
        return 131072
    return min(_SFTP_WINDOW, expected_size - offset)


async def _remote_digest_size(sftp, path, max_bytes=None, *, expected_size=None):
    digest = hashlib.sha256()
    size = 0
    async with _open_sftp_file(sftp, path, "rb") as stream:
        while chunk := await stream.read(_read_window(size, expected_size)):
            size += len(chunk)
            _check_download_size(size, max_bytes)
            digest.update(chunk)
    return digest.hexdigest(), size


@contextlib.asynccontextmanager
async def _open_sftp_file(sftp: Any, path: str, mode: str):
    stream = await sftp.open(path, mode)
    try:
        yield stream
    finally:
        # SFTPClientFile.__aexit__ waits for the peer's CLOSE reply without a
        # timeout. A stalled server must not defeat task cancellation. Closing
        # the owned SSH connection releases remaining remote handles instead.
        if not asyncio.current_task().cancelling():
            await asyncio.wait_for(stream.close(), 3)


def local_transfer_path(value) -> Path:
    """Keep the caller's selected path intact and reject link traversal at any level."""
    path = Path(value) if isinstance(value, (str, Path)) else None
    if path is None or not path.is_absolute() or "\x00" in str(path):
        raise RemoteError("invalid_path", "Specify an absolute local transfer path", {"business_input": "not_sent"})
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RemoteError("invalid_path", "The selected local transfer path cannot be inspected",
                              {"business_input": "not_sent"}) from exc
        if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT):
            raise RemoteError("unsafe_path", "Select a local transfer path without symbolic links or junctions",
                              {"business_input": "not_sent"})
    return path


def _destination_changed(**observed):
    return RemoteError("destination_changed", "接收文件在确认后已变化，请重新核对。", observed)


def publish_local(temporary: Path, destination: Path, overwrite: bool, *, expected_destination_sha256=None) -> None:
    local_transfer_path(destination)
    if overwrite:
        with _LOCAL_PUBLICATIONS[hash(destination) % len(_LOCAL_PUBLICATIONS)]:
            if expected_destination_sha256 is not None:
                from .workflow_package import open_project_file
                if not destination.is_file() or destination.is_symlink():
                    raise _destination_changed()
                with open_project_file(destination, portable=False) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != expected_destination_sha256:
                    raise _destination_changed(destination_sha256=digest, destination_bytes=size)
            if destination.is_symlink() or destination.is_dir():
                raise RemoteError("unsafe_path", "Refusing to replace a symlink or directory")
            os.replace(temporary, destination)
    else:
        try:
            os.link(temporary, destination)
        except FileExistsError:
            raise RemoteError("already_exists", "Download destination already exists") from None
        temporary.unlink()


def safe_local_name(name: str) -> bool:
    """Refuse path traversal and Windows device aliases in server-supplied names."""
    if (not name or name in (".", "..") or any(char in name for char in '/\\:<>"|?*')
            or any(ord(char) < 32 for char in name) or name.endswith((".", " "))):
        return False
    stem = name.split(".", 1)[0].upper()
    return stem not in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} and not re.fullmatch(
        r"(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]", stem)


def _progress(callback, transferred, total, phase, remote):
    if callback is not None:
        callback({"bytes_transferred": transferred, "total_bytes": total, "phase": phase, "path": remote})


async def transfer_sftp_file(sftp: Any, local: Path, remote: str, direction: str, overwrite: bool,
                     progress=None, *, max_bytes: int | None = None, expected_destination_sha256=None,
                     expected_source_sha256=None, write_window=_SFTP_WINDOW) -> dict[str, Any]:
    local_transfer_path(local)
    temporary_remote = remote + ".remote-mng-" + uuid.uuid4().hex + ".partial"
    temporary_local = local.with_name(local.name + ".remote-mng-" + uuid.uuid4().hex + ".partial")
    if direction == "upload":
        if local.is_symlink() or not local.is_file():
            raise RemoteError("unsafe_path", "Upload source must be a regular file, not a symlink")
        try:
            attrs = await sftp.lstat(remote)
        except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
            attrs = None
        if expected_destination_sha256 is not None and (not attrs or attrs.type != asyncssh.FILEXFER_TYPE_REGULAR):
            raise _destination_changed()
        if attrs and not overwrite:
            raise RemoteError("already_exists", "Remote destination already exists")
        if attrs and (attrs.type != asyncssh.FILEXFER_TYPE_REGULAR):
            raise RemoteError("unsafe_path", "Remote destination must be a regular file")
        staged = False
        try:
            digest = hashlib.sha256()
            size = 0
            before = local.stat()
            total = before.st_size
            _progress(progress, 0, total, "transferring", remote)
            async with _open_sftp_file(sftp, temporary_remote, "xb") as dest:
                staged = True
                with local.open("rb") as source:
                    while chunk := source.read(write_window):
                        digest.update(chunk)
                        size += len(chunk)
                        await dest.write(chunk)
                        _progress(progress, size, total, "transferring", remote)
            after = local.stat()
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise RemoteError("source_changed", "Upload source changed during transfer; temporary data was not published")
            expected = digest.hexdigest()
            if expected_source_sha256 is not None and expected != expected_source_sha256:
                raise RemoteError("source_changed", "本次待传文件与确认时的内容不同，已保留接收文件。")
            _progress(progress, size, total, "verifying", remote)
            actual, _ = await _remote_digest_size(sftp, temporary_remote, expected_size=size)
            if actual != expected:
                raise RemoteError("verification_failed", "Uploaded file SHA-256 differs")
            if overwrite:
                # Server must support atomic replacement. No remove-then-rename fallback.
                key = (asyncio.get_running_loop(), posixpath.normpath(remote))
                async with _REMOTE_PUBLICATIONS.setdefault(key, asyncio.Lock()):
                    if expected_destination_sha256 is not None:
                        try:
                            attrs = await sftp.lstat(remote)
                            if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR:
                                raise _destination_changed()
                            digest, old_size = await _remote_digest_size(sftp, remote, expected_size=attrs.size)
                        except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
                            raise _destination_changed() from None
                        if digest != expected_destination_sha256:
                            raise _destination_changed(destination_sha256=digest, destination_bytes=old_size)
                    await sftp.posix_rename(temporary_remote, remote)
            else:
                try:
                    await sftp.rename(temporary_remote, remote)
                except (asyncssh.SFTPFileAlreadyExists, asyncssh.SFTPFailure):
                    # SFTP v3 often replies FAILURE for a no-replace rename collision.
                    # The continued presence of our unique staged file proves it was never published.
                    if await sftp.lexists(temporary_remote) and await sftp.lexists(remote):
                        raise RemoteError("already_exists", "Remote destination already exists") from None
                    raise
            staged = False
            _progress(progress, size, total, "completed", remote)
            return {"bytes": size, "sha256": expected}
        finally:
            if staged and not asyncio.current_task().cancelling():
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(sftp.remove(temporary_remote), 3)
    attrs = await sftp.lstat(remote)
    if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR:
        raise RemoteError("unsafe_path", "Download source must be a regular file, not a symlink")
    _check_download_size(attrs.size, max_bytes)
    if (local.exists() or local.is_symlink()) and not overwrite:
        raise RemoteError("already_exists", "Download destination already exists")
    if not local.parent.is_dir():
        raise RemoteError("invalid_path", "Download parent directory does not exist")
    try:
        digest = hashlib.sha256()
        size = 0
        _progress(progress, 0, attrs.size, "transferring", remote)
        with temporary_local.open("xb") as dest:
            async with _open_sftp_file(sftp, remote, "rb") as source:
                while chunk := await source.read(_read_window(size, attrs.size)):
                    _check_download_size(size + len(chunk), max_bytes)
                    digest.update(chunk)
                    dest.write(chunk)
                    size += len(chunk)
                    _progress(progress, size, attrs.size, "transferring", remote)
        expected = digest.hexdigest()
        _progress(progress, size, attrs.size, "verifying", remote)
        if expected_source_sha256 is not None and expected_source_sha256 != expected:
            raise RemoteError("source_changed", "远端源文件已改变，未发布下载文件。")
        if await asyncio.to_thread(_hash_local, temporary_local) != expected:
            raise RemoteError("verification_failed", "Downloaded file SHA-256 differs")
        actual, _ = await _remote_digest_size(sftp, remote, max_bytes, expected_size=size)
        if actual != expected:
            raise RemoteError("verification_failed", "Remote file changed during download")
        size = temporary_local.stat().st_size
        await asyncio.to_thread(publish_local, temporary_local, local, overwrite,
                                expected_destination_sha256=expected_destination_sha256)
        _progress(progress, size, attrs.size, "completed", remote)
        return {"bytes": size, "sha256": expected}
    finally:
        with contextlib.suppress(OSError):
            temporary_local.unlink()


async def transfer_scp(conn: Any, target: dict[str, Any], local: Path, remote: str,
                      direction: str, overwrite: bool, recursive: bool, progress=None,
                      *, max_bytes: int | None = None) -> dict[str, Any]:
    local_transfer_path(local)
    if recursive:
        raise RemoteError("unsupported", "Recursive legacy SCP is not supported; use SFTP or upload an archive")
    if target.get("shell", "posix") != "posix":
        raise RemoteError("unsupported", "Legacy SCP safety checks require a POSIX remote shell")
    quoted = shlex.quote(remote)
    temporary_remote = remote + ".remote-mng-" + uuid.uuid4().hex + ".partial"
    temporary_local = local.with_name(local.name + ".remote-mng-" + uuid.uuid4().hex + ".partial")
    qtemp = shlex.quote(temporary_remote)
    def on_progress(_source, _dest, copied, total):
        _check_download_size(total, max_bytes)
        _check_download_size(copied, max_bytes)
        _progress(progress, copied, total, "transferring", remote)
    if direction == "upload":
        if local.is_symlink() or not local.is_file():
            raise RemoteError("unsafe_path", "Upload source must be a regular file")
        preflight = await conn.run(f"if [ -L {quoted} ] || [ -d {quoted} ]; then exit 21; "
                                   f"elif [ -e {quoted} ]; then exit 20; fi", check=False)
        if preflight.exit_status == 21:
            raise RemoteError("unsafe_path", "Refusing to overwrite a symlink or directory")
        if preflight.exit_status == 20 and not overwrite:
            raise RemoteError("already_exists", "Remote destination already exists")
        if preflight.exit_status not in (0, 20):
            raise RemoteError("transport_error", "SCP preflight failed")
        try:
            # AsyncSSH sends the remote SCP path verbatim in an SSH command.
            # Quote explicitly, both for spaces and to prevent shell expansion.
            await asyncssh.scp(local, (conn, shlex.quote(temporary_remote)), progress_handler=on_progress)
            # -T prevents a concurrently created destination directory from
            # changing the meaning to "copy inside this directory". Systems
            # lacking this option fail safely instead of using a racy fallback.
            publish = f"mv -fT {qtemp} {quoted}" if overwrite else f"ln -T {qtemp} {quoted}"
            result = await conn.run(publish, check=False)
            if result.exit_status != 0:
                raise RemoteError("publish_failed", "SCP upload publication failed; destination was not confirmed",
                                  {"outcome": "unknown"})
            _progress(progress, local.stat().st_size, local.stat().st_size, "completed", remote)
            return {"bytes": local.stat().st_size, "verification": "not_performed", "protocol": "scp"}
        finally:
            if not asyncio.current_task().cancelling():
                with contextlib.suppress(Exception):
                    await conn.run(f"rm -f {qtemp}", check=False, timeout=5)
    if (local.exists() or local.is_symlink()) and not overwrite:
        raise RemoteError("already_exists", "Download destination already exists")
    preflight = await conn.run(f"[ ! -L {quoted} ] && [ -f {quoted} ]", check=False)
    if preflight.exit_status != 0:
        raise RemoteError("unsafe_path", "SCP download requires a regular remote file")
    if max_bytes is not None:
        measured = await conn.run(f"wc -c < {quoted}", check=False)
        raw_size = measured.stdout.strip()
        if measured.exit_status != 0 or not re.fullmatch(r"[0-9]{1,20}", raw_size):
            raise RemoteError("unsupported", "Bounded SCP download requires a readable file size; use SFTP")
        _check_download_size(int(raw_size), max_bytes)
    try:
        # SCP announces the total size before each file. Its public progress
        # callback runs after the first block, so cap that block as well. A
        # changed/incorrect size therefore cannot write more than the limit.
        options = {"block_size": min(65536, max_bytes)} if max_bytes is not None else {}
        await asyncssh.scp((conn, shlex.quote(remote)), temporary_local, progress_handler=on_progress, **options)
        size = temporary_local.stat().st_size
        _check_download_size(size, max_bytes)
        await asyncio.to_thread(publish_local, temporary_local, local, overwrite)
        _progress(progress, size, size, "completed", remote)
        return {"bytes": size, "verification": "not_performed", "protocol": "scp"}
    finally:
        with contextlib.suppress(OSError):
            temporary_local.unlink()


async def transfer_sftp_batch(sftp, local, remote, direction, recursive, conflict, resume, concurrency, progress, conn,
                         manifest_sink=None, expected_destination_sha256=None, expected_source_sha256=None):
    manifest = []
    directories = []
    created_directories = []

    async def scan(path, remote_path):
        local_transfer_path(path)
        if direction == "upload":
            directory = path.is_dir()
            if not directory and not path.is_file():
                raise RemoteError("unsafe_path", "Upload source must be a regular file")
            size = 0 if directory else path.stat().st_size
        else:
            attrs = await sftp.lstat(remote_path)
            directory = attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY
            if not directory and attrs.type != asyncssh.FILEXFER_TYPE_REGULAR:
                raise RemoteError("unsafe_path", "Download refuses remote symlinks and special files")
            size = attrs.size or 0
        if directory:
            if not recursive:
                raise RemoteError("invalid_argument", "Directory transfer requires recursive=True")
            directories.append((path, remote_path))
            if direction == "upload":
                for child in sorted(path.iterdir()):
                    await scan(child, posixpath.join(remote_path, child.name))
            else:
                async for entry in sftp.scandir(remote_path):
                    name = entry.filename
                    if name in (".", ".."):
                        continue
                    if not safe_local_name(name):
                        raise RemoteError("unsafe_path", "Remote entry is not a safe local filename")
                    await scan(path / name, posixpath.join(remote_path, name))
        else:
            if len(manifest) >= 10000:
                raise RemoteError("transfer_limit", "A transfer may contain at most 10000 files; split the source tree")
            manifest.append({"path": remote_path, "local_path": str(path), "bytes": size, "state": "pending", "phase": "pending"})
    await scan(local, remote)
    if manifest_sink:
        manifest_sink(manifest)
    for path, remote_path in directories:
        local_transfer_path(path)
        if direction == "upload":
            if await sftp.lexists(remote_path):
                if (await sftp.lstat(remote_path)).type != asyncssh.FILEXFER_TYPE_DIRECTORY:
                    raise RemoteError("unsafe_path", "Remote destination is not a directory")
                if conflict == "error" and not resume:
                    raise RemoteError("already_exists", "Remote directory already exists")
            else:
                await sftp.mkdir(remote_path)
                created_directories.append(remote_path)
        else:
            if path.exists():
                if path.is_symlink() or not path.is_dir():
                    raise RemoteError("unsafe_path", "Local destination is not a directory")
                if conflict == "error" and not resume:
                    raise RemoteError("already_exists", "Local directory already exists")
            else:
                path.mkdir()
                created_directories.append(str(path))
    total_bytes = sum(item["bytes"] for item in manifest)
    transferred = [0] * len(manifest)
    total_transferred = completed_files = failed_files = verified_bytes = 0
    queue = asyncio.Queue()
    for index in range(len(manifest)):
        queue.put_nowait(index)

    def emit(index, event):
        # Workers share this synchronous callback on one event loop. Account
        # for a file once, after the worker has recorded its final state.
        nonlocal total_transferred, completed_files, failed_files, verified_bytes
        item = manifest[index]
        if event["phase"] == "completed" and item["state"] == "running":
            return
        count = event.get("bytes_transferred", transferred[index])
        total_transferred += count - transferred[index]
        transferred[index] = count
        item["phase"] = event.get("phase", item["phase"])
        completed = item["state"] in ("completed", "skipped_verified")
        failed = item["state"] in ("failed", "unknown")
        verified = item["bytes"] if completed else 0
        if progress:
            progress({**event, "total_bytes": total_bytes, "bytes_transferred": total_transferred,
                      "file_bytes_transferred": event.get("bytes_transferred", 0),
                      "file_total_bytes": item["bytes"], "total_files": len(manifest),
                      "completed_files": completed_files + completed, "failed_files": failed_files + failed,
                      "verified_bytes": verified_bytes + verified})
        completed_files += completed
        failed_files += failed
        verified_bytes += verified

    async def verify_existing(client, path, remote_path, index):
        remote_attrs = await client.lstat(remote_path)
        if remote_attrs.type != asyncssh.FILEXFER_TYPE_REGULAR or path.is_symlink() or not path.is_file():
            raise RemoteError("unsafe_path", "Verified resume requires regular source and destination files")
        emit(index, {"path": remote_path, "phase": "verifying_existing"})
        before = path.stat()
        local_hash = await asyncio.to_thread(_hash_local, path)
        if expected_source_sha256 is not None and local_hash != expected_source_sha256:
            raise RemoteError("source_changed", "本次待传文件与确认时的内容不同，已保留接收文件。")
        remote_hash, remote_size = await _remote_digest_size(client, remote_path, expected_size=remote_attrs.size)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise RemoteError("source_changed", "Local file changed during resume verification")
        if local_hash == remote_hash:
            manifest[index].update(state="skipped_verified", phase="completed", sha256=local_hash,
                                   verification="sha256", bytes=after.st_size)
            emit(index, {"path": remote_path, "phase": "completed"})
            return True
        if conflict == "overwrite":
            return False
        upload = direction == "upload"
        raise RemoteError("content_conflict", "Existing file differs; choose overwrite explicitly or a different destination",
                          {"destination_sha256": remote_hash if upload else local_hash,
                           "destination_bytes": remote_size if upload else after.st_size})

    async def worker(client):
        while not queue.empty():
            index = queue.get_nowait()
            item = manifest[index]
            path, remote_path = Path(item["local_path"]), item["path"]
            try:
                item["state"] = "running"
                local_transfer_path(path)
                if resume or conflict == "skip-identical":
                    exists = await client.lexists(remote_path) if direction == "upload" else path.exists() or path.is_symlink()
                    if exists and await verify_existing(client, path, remote_path, index):
                        continue
                try:
                    # Concurrent files already pipeline requests over one SSH
                    # socket. Give each channel a turn before filling it again.
                    result = await transfer_sftp_file(client, path, remote_path, direction, conflict == "overwrite",
                                              lambda event: emit(index, event), expected_destination_sha256=expected_destination_sha256,
                                              expected_source_sha256=expected_source_sha256,
                                              write_window=131072 if len(clients) > 1 else _SFTP_WINDOW)
                except RemoteError as error:
                    if error.code == "already_exists" and conflict == "skip-identical":
                        # A new file appeared during staging. Inspect it once, without replaying the upload.
                        await verify_existing(client, path, remote_path, index)
                        continue
                    raise
                item.update(result, state="completed", phase="completed", verification="sha256")
                emit(index, {"path": remote_path, "phase": "completed", "bytes_transferred": result["bytes"]})
            except Exception as exc:
                error = exc if isinstance(exc, RemoteError) else transport_error(exc, "File transfer", unknown=True)
                item.update(state="unknown" if error.details.get("outcome") == "unknown" else "failed", error=error.as_dict())
                emit(index, {"path": remote_path, "phase": item["phase"], "bytes_transferred": transferred[index]})
            finally:
                queue.task_done()
    clients = [sftp]
    try:
        for _ in range(max(0, min(concurrency, len(manifest)) - 1)):
            clients.append(await conn.start_sftp_client())
    except BaseException as exc:
        for client in clients[1:]:
            client.exit()
        if isinstance(exc, (OSError, asyncssh.Error)):
            raise enrich(RemoteError("sftp_concurrency_unsupported", "Endpoint could not open the requested SFTP channels; no file transfers started",
                                    {"created_directories": created_directories}), "sftp",
                         business_input="sent" if created_directories else "not_sent", actions=["inspect_transfer_manifest", "reduce_transfer_concurrency"]) from None
        raise
    workers = [asyncio.create_task(worker(client)) for client in clients[:min(concurrency, len(manifest))]]
    try:
        await asyncio.gather(*workers)
    except BaseException:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        raise
    finally:
        for client in clients[1:]:
            client.exit()
    failed = [item for item in manifest if item["state"] in ("failed", "unknown")]
    if failed:
        error = RemoteError("transfer_partial", "Some files were not confirmed; inspect the manifest and resume by verifying complete files", {
            "manifest": manifest, "failed_files": len(failed), "completed_files": len(manifest) - len(failed),
            **({"outcome": "unknown"} if any(i["state"] == "unknown" for i in failed) else {})})
        if len(manifest) == 1:
            error.code, error.message = failed[0]["error"]["code"], failed[0]["error"]["message"]
        raise enrich(error, "file_transfer", business_input="unknown" if error.details.get("outcome") else "sent",
                     actions=["inspect_transfer_manifest", "resume_verified_files"])
    result = {"files": manifest, "manifest": manifest, "bytes": sum(i["bytes"] for i in manifest),
              "transferred_bytes": sum(transferred), "skipped_files": sum(i["state"] == "skipped_verified" for i in manifest),
              "total_files": len(manifest), "concurrency": concurrency, "conflict": conflict, "resume": resume}
    if len(manifest) == 1 and not directories:
        result["sha256"] = manifest[0]["sha256"]
    return result
