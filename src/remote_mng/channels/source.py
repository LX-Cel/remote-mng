"""Explicit release sources. A named distribution never delegates to the default repository."""
from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ..errors import RemoteError
from ..extensions.contract import DIGEST, VERSION, decode, encode, filename, valid_id

MAX_INDEX = 256 * 1024


def invalid(message):
    return RemoteError("invalid_distribution", message)


def source_type(source):
    if source == "offline":
        return "offline"
    if not isinstance(source, str) or len(source) > 2048 or not source.isprintable():
        raise invalid("Use offline, github:owner/repo, an HTTPS base URL or an absolute file URI")
    if re.fullmatch(r"github:[a-zA-Z0-9_-]+/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", source):
        return "github"
    try:
        parsed = urllib.parse.urlsplit(source)
        if (parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None
                or "\\" in source or not parsed.path.startswith("/") and not parsed.hostname):
            raise ValueError
        if parsed.scheme == "file" and not parsed.netloc and Path(urllib.request.url2pathname(parsed.path)).is_absolute():
            return "directory"
        if (parsed.hostname and not any(c.isspace() for c in source)
                and (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1")))):
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError
            return "static"
    except (ValueError, OSError):
        pass
    raise invalid("Use an absolute file URI, github:owner/repo or credential-free HTTPS base URL")


def public_key(key):
    return base64.b64encode(key.public_key().public_bytes_raw()).decode("ascii")


def key_for(home, identifier, path=None, *, create=False):
    key_path = Path(path) if path else Path(home) / "signing" / (valid_id(identifier) + ".key")
    from ..install_files import safe_install_path
    safe_install_path(key_path.absolute())
    if create and path is None and not key_path.exists():
        key = Ed25519PrivateKey.generate()
        key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with key_path.open("xb") as out:
            key_path.chmod(0o600)
            out.write(key.private_bytes_raw())
        return key
    try:
        if not key_path.is_file() or key_path.stat().st_size != 32:
            raise ValueError
        return Ed25519PrivateKey.from_private_bytes(key_path.read_bytes())
    except (OSError, ValueError):
        raise RemoteError("distribution_key_missing", "Use the original signing key for this distribution") from None


def signed(data, key):
    return {"release": data, "signature": base64.b64encode(key.sign(encode(data))).decode("ascii")}


def authenticate(envelope, profile):
    try:
        release = envelope["release"]
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(profile["publicKey"], validate=True))
        key.verify(base64.b64decode(envelope["signature"], validate=True), encode(release))
        if (release["id"] != profile["id"] or release["source"] != profile["source"]
                or release["apiVersion"] != profile["apiVersion"] or not VERSION.fullmatch(release["version"])):
            raise ValueError
        return release
    except (InvalidSignature, ValueError, TypeError, KeyError):
        raise RemoteError("distribution_untrusted", "Release signature or distribution identity does not match") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def resource(source, name, version=None):
    """A local path or a direct response. No ambient proxy, browser cookie or source fallback."""
    kind = source_type(source)
    if kind == "offline":
        raise RemoteError("offline_update_required", "Install the complete offline distribution")
    if "/" in filename(name):
        raise invalid("Expected an asset filename")
    if kind == "directory":
        folder = Path(urllib.request.url2pathname(urllib.parse.urlsplit(source).path))
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            raise RemoteError("distribution_asset_missing", "The selected source does not contain this asset")
        return path.open("rb")
    if kind == "github":
        repository = source.removeprefix("github:")
        route = f"download/v{version}" if version else "latest/download"
        source = f"https://github.com/{repository}/releases/{route}"
    url = source.rstrip("/") + "/" + name
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                          urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    for _ in range(4):
        try:
            return opener.open(url, timeout=30)
        except urllib.error.HTTPError as error:
            redirect = error.headers.get("Location", "")
            error.close()
            target = urllib.parse.urlsplit(redirect)
            if not (kind == "github" and error.code in (301, 302, 303, 307, 308)
                    and target.scheme == "https" and target.hostname in
                    {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
                    and target.username is None and target.password is None):
                break
            url = redirect
        except (OSError, ValueError):
            break
    raise RemoteError("distribution_unavailable", "Could not read this distribution's configured release source")


def index_name(profile, version=None, channel="stable"):
    return f"remote-mng-{valid_id(profile['id'])}-{version or channel}.json"


def release_for(profile, platform, tag=None, channel="stable"):
    if tag is not None and (not isinstance(tag, str) or not tag.startswith("v") or not VERSION.fullmatch(tag[1:])):
        raise invalid("Use an exact vX.Y.Z release tag")
    if channel not in {"preview", "stable"}:
        raise invalid("Unknown release channel")
    version = tag[1:] if tag else None
    try:
        with closing(resource(profile["source"], index_name(profile, version, channel), version)) as stream:
            raw = stream.read(MAX_INDEX + 1)
        if len(raw) > MAX_INDEX:
            raise ValueError
        release = authenticate(decode(raw), profile)
        asset = release["artifacts"][platform]
        expected = f"remote-mng-{release['version']}-{platform}.zip"
        if (version and version != release["version"] or asset.get("asset") != expected
                or not DIGEST.fullmatch(asset["sha256"]) or type(asset["bytes"]) is not int
                or not 0 < asset["bytes"] <= 2 * 1024**3 or release["channel"] not in {"stable", "preview"}
                or (not tag and release["channel"] != channel)):
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError, AttributeError, json.JSONDecodeError):
        raise RemoteError("distribution_unavailable", "No verified release is available for this platform") from None
    return {"platform": platform, "version": release["version"], "tag": "v" + release["version"],
            "repository": "distribution/" + profile["id"], "prerelease": release["channel"] == "preview",
            "asset": expected, "bytes": asset["bytes"], "sha256": asset["sha256"]}


def download(profile, release, destination):
    if (not VERSION.fullmatch(release["version"]) or not DIGEST.fullmatch(release["sha256"])
            or release.get("repository") != "distribution/" + profile["id"]):
        raise invalid("The selected release belongs to a different installation")
    digest = hashlib.sha256()
    count = 0
    partial = False
    try:
        with closing(resource(profile["source"], release["asset"], release["version"])) as stream:
            with destination.open("xb") as out:
                partial = True
                while block := stream.read(1024 * 1024):
                    count += len(block)
                    if count > release["bytes"]:
                        raise ValueError
                    digest.update(block)
                    out.write(block)
        if count != release["bytes"] or digest.hexdigest() != release["sha256"]:
            raise ValueError
    except (ValueError, OSError, TypeError, KeyError):
        if partial:
            destination.unlink(missing_ok=True)
        raise RemoteError("distribution_integrity", "Download is incomplete or differs from the signed release") from None
