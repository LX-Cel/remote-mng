"""Canonical filenames for verified remote-mng release assets."""


def _standalone_stem(version: str, platform: str) -> str:
    return f"remote-mng-{version}-{platform}"


def standalone_archive_name(version: str, platform: str) -> str:
    return _standalone_stem(version, platform) + ".zip"


def standalone_metadata_name(version: str, platform: str) -> str:
    return _standalone_stem(version, platform) + ".release.json"


def offline_installer_name(version: str, platform: str) -> str:
    suffix = ".exe" if platform.startswith("windows-") else ".run"
    return _standalone_stem(version, platform) + "-setup" + suffix


def source_wheel_name(version: str) -> str:
    return f"remote_mng-{version}-py3-none-any.whl"


def project_skill_archive_name(version: str) -> str:
    return f"remote-mng-{version}-skill.zip"


def vscode_extension_name(version: str, *, distribution: str | None = None) -> str:
    if distribution:
        return f"remote-mng-{distribution}-{version}.vsix"
    return f"remote-mng-{version}-vscode.vsix"
