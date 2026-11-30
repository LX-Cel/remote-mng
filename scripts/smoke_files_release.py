"""Exercise the shipped files console through a frozen manager and loopback SFTP.

Uses fresh state, a private simulator directory, and an explicitly owned foreground
manager. It never opens the default installation, Skill or a real remote device.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

import aiohttp
import asyncssh

from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.runtime import subprocess_environment


def require(value, message):
    if not value:
        raise AssertionError(message)


class LoopbackSSH(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False


async def smoke(build_result):
    build = json.loads(build_result.read_text(encoding="utf-8"))
    executable = build_result.parent / "onedir/rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
    require(executable.is_file(), "Missing frozen executable")
    checks = []
    result = {"state": "failed", "version": build["version"], "platform": build["platform"],
              "checks": checks, "real_targets": False, "default_install_changed": False}
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="rmg files smoke 中文 '") as temporary:
        base = Path(temporary).resolve()
        home, remote = base / "home", base / "remote"
        home.mkdir()
        remote.mkdir()
        key = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(LoopbackSSH, "127.0.0.1", 0, server_host_keys=[key],
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(remote)))
        hosts = base / "known_hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="utf-8")
        target = {"protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(), "username": "smoke",
                  "known_hosts": str(hosts), "client_keys": [], "ssh_config": [], "connect_timeout": 5}
        atomic_json(home / "config.json", {"targets": {"files-lab": target,
            "telnet-files": {"protocol": "telnet", "host": "127.0.0.1", "port": 9, "transfer": target}}})
        env = subprocess_environment(independent=True)
        env.update(RMG_HOME=str(home), CLAUDE_CONFIG_DIR=str(base / "claude"))
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        daemon = None
        client = Client(home, autostart=False)
        info = None

        async def invoke(*arguments):
            process = await asyncio.create_subprocess_exec(str(executable), "--json", "--home", str(home),
                *arguments, cwd=base, env=env, stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, creationflags=flags)
            try:
                stdout, _ = await asyncio.wait_for(process.communicate(), 45)
            except BaseException:
                if process.returncode is None:
                    process.kill()
                await process.communicate()
                raise
            require(process.returncode == 0, f"Frozen CLI {arguments[:2]} failed")
            return json.loads(stdout.decode("utf-8"))

        try:
            runtime = await invoke("runtime-info")
            require(runtime["frozen"] and runtime["version"] == build["version"], "Wrong frozen runtime")
            require(runtime["resources"].get("dashboard/files.js"), "File page is missing from runtime resources")
            daemon = await asyncio.create_subprocess_exec(str(executable), "--home", str(home), "server", "run",
                cwd=base, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=flags)
            for _ in range(200):
                info = client.info()
                if info and await client.healthy(info):
                    break
                require(daemon.returncode is None, "Private manager exited during startup")
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("Private manager did not become ready")
            ui = urlsplit((await client.request(info, "server.ui"))["url"])
            require(ui.hostname == "127.0.0.1", "UI must be loopback")
            origin = f"{ui.scheme}://{ui.netloc}"
            token = parse_qs(ui.fragment)["token"][0]
            headers = {"Origin": origin, "Authorization": "Bearer " + token}
            checks.append("frozen_runtime_and_private_manager")
            async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=45)) as http:
                async def api(route, method="GET", body=None):
                    async with http.request(method, origin + "/ui/api/files/" + route,
                                            **({"json": body or {}} if method == "POST" else {})) as response:
                        payload = await response.json()
                        require(response.status == 200 and payload.get("ok"),
                                "Files API rejected " + route + ": " + str(payload.get("error", {}).get("code")))
                        return payload["result"]

                async def settled(operation):
                    for _ in range(200):
                        value = await api("transfers/" + operation["operation_id"])
                        if value["state"] not in {"running", "pending"}:
                            return value
                        await asyncio.sleep(.05)
                    raise AssertionError("Transfer did not finish")

                # Exceeds the daemon's JSON body limit: proves multipart bytes are streamed.
                content = b"remote-mng frozen upload\n" * 140000
                form = aiohttp.FormData()
                form.add_field("file", content, filename="测试 package.bin", content_type="application/octet-stream")
                async with http.post(origin + "/ui/api/files/uploads", data=form) as response:
                    payload = await response.json()
                    require(response.status == 200 and payload.get("ok"), "Multipart staging failed")
                    staged = payload["result"]
                require(staged["sha256"] == hashlib.sha256(content).hexdigest(), "Staging digest mismatch")
                revision = (await api("transfers"))["config_revision"]
                request = {"request_id": "release-files-upload", "target": "files-lab", "direction": "upload",
                    "remote_path": "/测试 package.bin", "upload_id": staged["upload_id"], "overwrite": False,
                    "protocol": "sftp", "expected_revision": revision}
                operation = await api("transfers", "POST", request)
                same = await api("transfers", "POST", request)
                require(same["operation_id"] == operation["operation_id"], "Duplicate request was replayed")
                uploaded = await settled(operation)
                require(uploaded["state"] == "succeeded", "Upload failed")
                require((remote / "测试 package.bin").read_bytes() == content, "Remote bytes differ")
                checks.append("multipart_over_2MiB_upload_and_request_deduplication")
                conflict = await settled(await api("transfers", "POST", {**request, "request_id": "release-files-conflict"}))
                require(conflict["state"] == "failed" and conflict["error"]["code"] == "already_exists",
                        "Default conflict did not preserve destination")
                require((remote / "测试 package.bin").read_bytes() == content, "Conflict changed remote bytes")
                checks.append("same_name_rejection_preserves_remote_file")
                listing = await api("list", "POST", {"target": "telnet-files", "path": "/"})
                require(any(entry["name"] == "测试 package.bin" for entry in listing["entries"]), "Missing remote file")
                cli_listing = await invoke("file", "list", "files-lab", "/")
                require(any(entry["name"] == "测试 package.bin" for entry in cli_listing["entries"]), "Frozen file list failed")
                checks.append("directory_browsing_and_cli_with_telnet_ssh_file_endpoint")
                downloaded = await settled(await api("transfers", "POST", {
                    "request_id": "release-files-download", "target": "files-lab", "direction": "download",
                    "remote_path": "/测试 package.bin", "protocol": "sftp", "overwrite": False,
                    "expected_revision": revision}))
                require(downloaded["state"] == "succeeded" and downloaded["can_download"], "Download did not prepare")
                async with http.post(origin + "/ui/api/files/transfers/" + downloaded["operation_id"] + "/content", json={}) as response:
                    require(response.status == 200 and await response.read() == content, "HTTP download bytes differ")
                checks.append("SFTP_download_and_authenticated_browser_content")
                async with http.get(origin + "/ui/files.js") as response:
                    require(response.status == 200 and b"files-dialog" in await response.read(), "File panel script missing")
                async with http.get(origin + "/ui/") as response:
                    panel = await response.read()
                    require(response.status == 200 and b'id="files-dialog"' in panel and b'data-view="files"' not in panel,
                            "Packaged console did not include the device file panel")
                # The background reservation watcher observes terminal states
                # every 0.2 s; allow it to release a completed download first.
                await asyncio.sleep(.3)
                await api("cleanup", "POST")
                history = await api("transfers")
                require(len(history["transfers"]) == 3, "Cleanup deleted transfer history")
                require(not any(item["can_download"] for item in history["transfers"]), "Cleaned download is still offered")
                require((remote / "测试 package.bin").read_bytes() == content, "Cleanup touched remote data")
                checks.append("packaged_static_page_and_cache_cleanup")
            result["state"] = "passed"
        except Exception as exc:
            result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        finally:
            try:
                if daemon is not None and daemon.returncode is None:
                    if info and await client.healthy(info):
                        await client.request(info, "server.stop", timeout=10)
                    await asyncio.wait_for(daemon.wait(), 15)
            except Exception:
                result["state"] = "failed"
                result["cleanup_error"] = "Private manager did not stop normally"
                if daemon is not None and daemon.returncode is None:
                    daemon.kill()
                    await daemon.wait()
            server.close()
            await server.wait_closed()
            result["cleanup"] = {"manager_stopped": daemon is None or daemon.returncode is not None,
                                 "simulator_stopped": True}
    result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", type=Path, required=True)
    options = parser.parse_args()
    path = options.build_result.resolve()
    result = asyncio.run(smoke(path))
    path.with_name("files-release-smoke-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))
    raise SystemExit(0 if result["state"] == "passed" else 1)
