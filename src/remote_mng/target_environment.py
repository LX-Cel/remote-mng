"""Device identity observations and explicit, incarnation-bound environment choices."""
from __future__ import annotations

import asyncio
import hashlib
import re

from .errors import RemoteError


PROFILES = ("auto", "hi1712-openubmc", "ibmc-cli")
IDENTITY_FIELDS = ("platform", "chip", "firmware", "os", "os_version", "os_id", "os_family", "architecture", "entry")
_DECLARATIONS = {"hi1712-openubmc": {"platform": "openUBMC", "chip": "Hi1712"},
                 "ibmc-cli": {"platform": "iBMC", "entry": "management_cli"}, "auto": {}}


# Read these fixed files as data; an os-release file is never sourced. Select only
# the identity fields and known package names on the target; never ship a package list.
SHELL_IDENTITY_PROBE = r"""
arch=$(uname -m 2>/dev/null) && printf 'architecture\t%.32s\n' "$arch"
for f in /etc/os-release /usr/lib/os-release; do
    [ -f "$f" ] && [ -r "$f" ] || continue
    printf 'release_file\t%s\n' "$f"
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            ID=*|VERSION_ID=*|ID_LIKE=*) printf 'release_%s\t%.128s\n' "${line%%=*}" "${line#*=}";;
        esac
    done < "$f"
    break
done
if [ -f /etc/package_info ] && [ -r /etc/package_info ]; then
    awk -F'[/@]' 'tolower($3) ~ /^openubmc([.]|$)/ && ($1=="mdbctl" || $1=="bmc_upgrade"){
        print "openubmc_" $1 "\ttrue"; seen[$1]=1; if ("mdbctl" in seen && "bmc_upgrade" in seen) exit
    }' /etc/package_info 2>/dev/null
fi
for f in /proc/device-tree/compatible /sys/firmware/devicetree/base/compatible; do
    [ -f "$f" ] && [ -r "$f" ] || continue
    tr '\000' '\n' < "$f" | awk -F, 'tolower($NF) ~ /^(hi171[012]|ast2600)$/ {
        print "compatible_chip\t" $NF; exit
    }'
    break
done
"""


def _fact(value=None, source="unknown"):
    return {"value": value, "source": source}


def shell_observations(values):
    """Project a few data-only fields from the same verified POSIX inspection."""
    fields = {"entry": _fact("posix", "shell_probe")}
    if values.get("linux") is True:
        fields["os"] = _fact("Linux", "proc")
    arch = values.get("architecture", "")
    if re.fullmatch(r"x86_64|i[3-6]86|aarch64(?:_be)?|armv[4-9][a-z0-9]*|riscv(?:32|64)|"
                    r"ppc(?:64le|64)?|s390x?|loongarch64|mips(?:64)?(?:el)?", arch, re.ASCII):
        fields["architecture"] = _fact(arch, "uname_m")
    path = values.get("release_file")
    if path in ("/etc/os-release", "/usr/lib/os-release"):
        def release_field(key, pattern):
            value = values.get("release_" + key, "")
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            return value if re.fullmatch(pattern, value, re.ASCII) else None

        identifier = release_field("ID", r"[a-zA-Z0-9._-]{1,64}")
        if identifier:
            key = identifier.lower()
            fields["os_id"] = _fact(identifier, path)
            fields["os"] = _fact({"ubuntu": "Ubuntu", "openeuler": "openEuler"}.get(key, identifier), path)
            if key == "openubmc":
                fields["platform"] = _fact("openUBMC", path)
            version = release_field("VERSION_ID", r"[a-zA-Z0-9._+-]{1,64}")
            if version:
                fields["os_version"] = _fact(version, path)
        family = release_field("ID_LIKE", r"[a-zA-Z0-9._ -]{1,128}")
        if family:
            fields["os_family"] = _fact(family.split(), path)
    if values.get("openubmc_mdbctl") == values.get("openubmc_bmc_upgrade") == "true":
        fields["platform"] = _fact("openUBMC", "/etc/package_info")
    chip = values.get("compatible_chip", "").lower()
    chips = {"hi1710": "Hi1710", "hi1711": "Hi1711", "hi1712": "Hi1712", "ast2600": "AST2600"}
    if chip in chips:
        fields["chip"] = _fact(chips[chip], "device_tree")
    return fields


def _version_observations(output):
    fields = {"entry": _fact("management_cli", "clp_prompt")}
    for line in output.splitlines():
        name, sep, value = line.strip().partition(":")
        if not sep:
            continue
        key = " ".join(name.lower().split())
        value = value.strip()
        if key in ("bmc product name", "product name", "management controller"):
            product = {"huawei ibmc": "iBMC", "openubmc": "openUBMC"}.get(value.lower())
            if product:
                fields["platform"] = _fact(product, "ipmcget_version")
        elif key == "ipmc cpu" and re.fullmatch(r"Hi171[012]|AST2600", value, re.I):
            fields["chip"] = _fact(value.upper() if value.lower() == "ast2600" else value.capitalize(), "ipmcget_version")
        elif key in ("active ibmc version", "active openubmc version"):
            if re.fullmatch(r"(?:\([a-zA-Z0-9._-]+\))?[a-zA-Z0-9._+-]{1,64}", value, re.ASCII):
                fields["firmware"] = _fact(value, "ipmcget_version")
                if key == "active openubmc version":
                    fields["platform"] = _fact("openUBMC", "ipmcget_version")
    return fields


async def inspect_terminal_entry(terminal, timeout):
    """Classify the inspection's own login. Only a known CLP receives the version query."""
    from .transports import terminal_prompt

    fields = {}
    async def read_prompt(output, first):
        while len(output) < 32768:
            kind = terminal_prompt(output)
            if kind == "management_cli" or (first and kind):
                return kind, output
            part = await terminal.read()
            if not part:
                break
            output += part
        return "unknown", ""

    try:
        async with asyncio.timeout(min(timeout, 2)):
            start, _ = await read_prompt(getattr(terminal, "login_tail", ""), first=True)
        if start == "shell_candidate":
            return {}, True
        if start == "management_cli":
            fields["entry"] = _fact("management_cli", "clp_prompt")
            async with asyncio.timeout(min(timeout, 8)):
                await terminal.write("ipmcget -d version\r\n")
                ended, version = await read_prompt("", first=False)
            if ended == "management_cli":
                fields = _version_observations(version)
    except (RemoteError, OSError, TimeoutError):
        pass  # Retain only completed observations, never partial version output.
    return fields, False


def inspection_id(target, generation):
    return "inspection-" + hashlib.sha256((target + ":" + generation).encode()).hexdigest()[:24]


def _record(manager, key, binding):
    try:
        record = manager.store.get(key)
    except RemoteError as exc:
        if exc.code != "not_found":
            raise
        return {}
    return record if all(record.get(k) == v for k, v in binding.items()) else {}


def declared_profile(manager, binding):
    record = _record(manager, "environment-policy-" + binding["target_generation"], binding)
    profile = record.get("profile")
    return profile if record.get("format") == 1 and profile in PROFILES else "auto"


def environment_report(observed, declared, protocol, checked_at, previous=None):
    fields = {key: observed.get(key, _fact()) for key in IDENTITY_FIELDS}
    expected = _DECLARATIONS[declared]
    conflicts = []
    for key, value in expected.items():
        if previous and key in previous.get("conflicting_fields", ()) and fields[key]["value"] is None:
            prior = previous[key]
            # A failed or partial inspection cannot resolve a known contradiction.
            fields[key] = {**prior, "observed_at": prior.get("observed_at", previous["checked_at"])}
        actual = fields[key]["value"]
        if actual is None:
            fields[key] = _fact(value, "user")
        elif actual != value:
            conflicts.append(key)
    profile = declared
    if declared == "auto":
        for candidate in ("hi1712-openubmc", "ibmc-cli"):
            if all(fields[k]["value"] == v and "observed_at" not in fields[k]
                   for k, v in _DECLARATIONS[candidate].items()):
                profile = candidate
    return {**fields, "profile": "auto" if conflicts else profile, "declared_profile": declared,
            "conflict": bool(conflicts), "conflicting_fields": conflicts, "protocol": protocol, "checked_at": checked_at}


def get_environment(manager, target):
    with manager.config.lock:
        binding = manager.target_check_binding(target)
        protocol = manager.config.target(target)["protocol"]
        report = _record(manager, inspection_id(target, binding["target_generation"]), binding)
        previous = report.get("environment", {})
        observed = {k: previous[k] for k in IDENTITY_FIELDS if k in previous and previous[k]["source"] != "user"}
        env = environment_report(observed, declared_profile(manager, binding), protocol, previous.get("checked_at"))
    return {"target": target, **binding, "environment": env}


def set_environment(manager, target, profile, expected_target_generation, expected_target_config_fingerprint):
    if profile not in PROFILES:
        raise RemoteError("invalid_environment_profile", "Choose auto, hi1712-openubmc or ibmc-cli")
    with manager.config.lock, manager.store.db:
        binding = manager.target_check_binding(target)
        if binding != {"target_generation": expected_target_generation,
                       "target_config_fingerprint": expected_target_config_fingerprint}:
            raise RemoteError("target_binding_changed", "Refresh the device environment before selecting its profile")
        manager.store.write_record({"id": "environment-policy-" + binding["target_generation"],
                                    "kind": "environment_policy", "format": 1, "target": target,
                                    **binding, "profile": profile})
        result = get_environment(manager, target)
        inspection = _record(manager, inspection_id(target, binding["target_generation"]), binding)
        if inspection:
            manager.store.write_record({**inspection, "environment": result["environment"]})
        return result
