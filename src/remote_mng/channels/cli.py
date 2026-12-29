"""Distribution authoring never contacts a manager, an update service or a device."""
from __future__ import annotations


def commands(actions, sub):
    def command(name, description):
        return sub(actions, name, description, track_task=False, allow_abbrev=False)

    def project(name, description):
        item = command(name, description)
        item.add_argument("directory", nargs="?", default=".")
        return item

    command("id", "Print the active distribution ID")
    command("stamp", "Print the release source and publisher fingerprint")
    command("identity", "Identify the active runtime and core revision")
    init = project("init", "Create a distribution and store its signing key outside the project")
    init.add_argument("--id")
    init.add_argument("--name")
    init.add_argument("--source", default="offline", help="offline, github:owner/repo, HTTPS base or file URI")
    init.add_argument("--signing-key", help="Path to an existing signing key")
    sync = project("sync", "Pin reviewed core archives and extension packages")
    sync.add_argument("--core", action="append", help="Complete core set, once per platform")
    sync.add_argument("--extension", action="append", help="Add or replace an extension by ID")
    sync.add_argument("--remove-extension", action="append", help="Remove this ID from the next distribution")
    sync.add_argument("--vscode", help="Matching upstream VSIX")
    sync.add_argument("--version", help="New distribution version")
    project("lock", "Refresh the lock after reviewing distribution.yaml")
    verify = project("verify", "Check locked inputs and optionally a staged release without running it")
    verify.add_argument("--artifacts", help="Verify all assets and signed indexes in this release directory")
    verify.add_argument("--require-installers", action="store_true", help="Require a signed installer for every platform")
    build = project("build", "Build release archives, companions and signed offline indexes")
    build.add_argument("--out")
    build.add_argument("--signing-key")
    build.add_argument("--installer", action="store_true", help="Also build a native one-file installer from a source checkout")


def dispatch(args):
    from .. import __version__
    from ..identity import DISTRIBUTION, DISTRIBUTION_STAMP
    from ..extensions import API_VERSION
    from ..identity import describe
    if args.action == "id":
        return DISTRIBUTION["id"] if DISTRIBUTION else "remote-mng"
    if args.action == "stamp":
        return DISTRIBUTION_STAMP
    if args.action == "identity":
        return {"version": __version__, "core_version": DISTRIBUTION["core"]["version"] if DISTRIBUTION else __version__, "distribution": describe(DISTRIBUTION),
                "extension_api": API_VERSION}

    from pathlib import Path
    from ..runtime import management_home
    from . import project
    root = Path(args.directory).resolve()
    if args.action == "init":
        return project.init(root, management_home(args.home), identifier=args.id, name=args.name,
                            source=args.source, signing_key=args.signing_key)
    if args.action == "sync":
        return project.sync(root, core=args.core, extensions=args.extension, remove=args.remove_extension,
                            vscode=args.vscode, version=args.version)
    if args.action == "lock":
        return project.sync(root, refresh=True)
    if args.action == "verify":
        saved = project.locked(root)[1]
        if args.artifacts or args.require_installers:
            from .verify import verify_assets
            return verify_assets(args.artifacts or root / "dist", saved, require_installers=args.require_installers)
        return saved
    from .build import build
    return build(root, management_home(args.home), output=args.out, signing_key=args.signing_key,
                 installer=args.installer)
