"""Derive independent project Skill and editor assets from the same reviewed core inputs."""
from __future__ import annotations

from io import BytesIO
import json
import stat
from xml.etree import ElementTree
import zipfile

from ..errors import RemoteError
from ..identity import stamp
from .metadata import VSCODE_API
from .skill_templates import personalize
from .source import invalid


def _zip(files, *, compressed=False):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in sorted(files.items()):
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | (0o755 if name.endswith(".sh") else 0o644)) << 16
            if compressed:
                item.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(item, content)
    return stream.getvalue()


def skill(archive, profile, digests):
    from ..skill_install import _project_files
    prefix = "_internal/remote_mng/assets/claude_skill/remote-mng/"
    with zipfile.ZipFile(archive) as core:
        templates = {key[len(prefix):]: core.read(key) for key in core.namelist() if key.startswith(prefix)}
    personalize(templates, profile, digests)
    files, _ = _project_files(templates=templates, package_version=profile["version"], profile=profile)
    if any(b"LX-Cel/remote-mng" in content or b"{{RMG_" in content for content in files.values()):
        raise invalid("Unbound source or version in generated Skill")
    return _zip({"remote-mng-" + profile["id"] + "/" + name: content for name, content in files.items()})


def _editor_protocol(archive, core, editor_apis):
    for module in ("extension", "release", "contributions", "runtime"):
        if not archive.getinfo(f"extension/dist/{module}.js").file_size:
            raise ValueError
    marker = "extension/dist/rmg-build.json"
    if all(api is None for api in editor_apis) and marker not in archive.namelist():
        # The first independent builds predate revision markers. The ordinary editor
        # from the same release lacks these modules and uses fixed command IDs.
        return
    if any(type(api) is not int or api != VSCODE_API for api in editor_apis):
        raise ValueError
    if archive.getinfo(marker).file_size > 1024:
        raise ValueError
    build = json.loads(archive.read(marker))
    if (type(build["apiVersion"]) is not int or build["apiVersion"] != VSCODE_API
            or build["revision"] != core["revision"]):
        raise ValueError


def verify_vsix(path, core, editor_apis):
    version = core["version"]
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len({i.filename.casefold() for i in entries}) != len(entries) or len(entries) > 1024 or (
                    sum(i.file_size for i in entries) > 64 * 1024 * 1024):
                raise ValueError
            for item in entries:
                from ..distribution import _relative
                _relative(item.filename)
                if stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError
            package = json.loads(archive.read("extension/package.json"))
            xml = ElementTree.fromstring(archive.read("extension.vsixmanifest"))
            header, = xml.findall("./{*}Metadata/{*}Identity")
            if (header.get("Version") != version or package["version"] != version
                    or "rmgRelease" in package or package["main"] != "./dist/extension.js"
                    or package["extensionKind"] != ["workspace"]
                    or package["name"] != "remote-mng" or package["publisher"] != "remote-mng"
                    or header.get("Publisher") != package["publisher"] or header.get("Id") != package["name"]):
                raise ValueError
            _editor_protocol(archive, core, editor_apis)
    except (zipfile.BadZipFile, KeyError, AttributeError, TypeError, OSError, ValueError, ElementTree.ParseError,
            RuntimeError, RecursionError):
        raise RemoteError("distribution_incompatible",
                          "Use the independent-release capable VSIX built from the same core revision") from None


def editor(path, profile):
    # VS Code registers command IDs, view IDs and configuration keys globally.
    # Do not rename the on-disk marker format or the manager ownership contract.
    stem = "remote-mng-" + profile["id"]
    key = "remoteMng_" + profile["id"].replace("-", "_")
    with zipfile.ZipFile(path) as original:
        files = {item.filename: original.read(item) for item in original.infolist()}
    # Bind contribution IDs in data only. The executable JS and the terminal renderer
    # must remain byte-for-byte identical to the pinned VSIX.
    declaration = files["extension/package.json"].decode().replace("remoteMng", key)
    package = json.loads(declaration)
    views = package["contributes"]["views"]
    for row in package["contributes"]["viewsContainers"].values():
        for container in row:
            old = container["id"]
            new = old.replace("remote-mng", stem, 1)
            container["id"] = new
            if old == "remote-mng":
                container["title"] = profile["name"]
            views[new] = views.pop(old)
    for cmd in package["contributes"]["commands"]:
        cmd["category"] = profile["name"]
    for row in views.values():
        for view in row:
            if "contextualTitle" in view:
                view["contextualTitle"] = profile["name"]
    package["rmgRelease"] = {"stamp": stamp(profile), "namespace": key}
    package.update(version=profile["version"], name=stem, displayName=profile["name"])
    package.pop("repository", None)
    files["extension/package.json"] = json.dumps(package, ensure_ascii=False, indent=2).encode()
    xml = ElementTree.fromstring(files["extension.vsixmanifest"])
    metadata = xml.find("./{*}Metadata")
    metadata.find("{*}Identity").attrib.update(Id=stem, Version=profile["version"])
    metadata.find("{*}DisplayName").text = profile["name"]
    ElementTree.register_namespace("", xml.tag[1:].split("}")[0])
    files["extension.vsixmanifest"] = ElementTree.tostring(xml, encoding="utf-8", xml_declaration=True)
    return _zip(files, compressed=True)
