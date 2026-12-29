"""Apply release-owned paths and source policies to upstream Skill templates."""
from pathlib import Path

from ..identity import stamp
from . import shell
from .source import invalid


def _substitute(source, marker, replacement):
    if marker not in source:
        raise invalid("This upstream companion template needs a compatible distribution builder")
    return source.replace(marker, replacement)


def instructions(payload, profile):
    name = "remote-mng-" + profile["id"]
    text = payload.decode().replace("skills/remote-mng/", "skills/" + name + "/")
    text = text.replace("GitHub 的 LX-Cel/remote-mng 发行标签", name + " 的指定发行源")
    return text.encode()


def personalize(payloads, profile, digests=None):
    """Route all generated paths and fetches. Do not interpolate YAML in executable shell text."""
    stem = profile["id"]
    name = "remote-mng-" + stem
    for key, value in list(payloads.items()):
        if not key.endswith(".md"):
            continue
        text = value.decode().replace("skills/remote-mng/", f"skills/{name}/")
        text = text.replace("LX-Cel/remote-mng", name)
        if key == "SKILL.md":
            text = _substitute(text, "name: remote-mng\n", "name: " + name + "\n")
        if key.endswith("skill-updates.md"):
            text = "\n".join(
                "从当前发行源检查更新。离线更新只使用经核验的 Skill ZIP 和摘要。" if "默认检查" in line else line
                for line in text.splitlines()) + "\n"
        payloads[key] = text.encode()
    scripts = {Path(k).stem: v.decode().replace("\r\n", "\n") for k, v in payloads.items() if k.endswith(".sh")}
    for key in ("rmg", "skill-update"):
        scripts[key] = (scripts[key].replace("skills/remote-mng", "skills/" + name)
                        .replace("remote-mng-skill", name + "-skill")
                        .replace(".remote-mng-project.lock", "." + name + "-project.lock")
                        .replace("runtimes/$platform", "runtimes/" + stem + "/$platform")
                        .replace("state/$platform", "state/" + stem + "/$platform"))
    main = shell.region(scripts["rmg"], 'if [[ ! -v RMG_CLI ]] && ! $cached; then', '[[ -n $cli ]] || missing',
                   'if [[ ! -v RMG_CLI ]] && ! $cached; then\n'
                   '    cli="$HOME/.local/share/' + name + '/bin/rmg"\n'
                   '    if [[ $OSTYPE == @(msys|cygwin)* ]]; then cli="$LOCALAPPDATA/' + name + '/bin/rmg"; fi\n'
                   '    [[ -x $cli ]] || cli=""\nfi\n')
    scripts["rmg"] = _substitute(main, 'if $cached; then\n', '''
identity=$("$cli" --json distribution stamp < /dev/null 2> /dev/null) || fail '无法核对发行身份。'
[[ ${identity%$'\\r'} == '"''' + stamp(profile) + '''"' ]] || fail '所选程序属于其他发行。'
[[ $version == "remote-mng $minimum" ]] || fail '所选程序与当前 Skill 要求的版本不同。'
if $cached; then
''')
    scripts["prepare"] = shell.prepare(scripts["prepare"], profile, digests)
    scripts["skill-release"] = shell.skill_release(scripts["skill-release"], profile)
    scripts["skill-files"] = (scripts["skill-files"].replace("remote-mng/", name + "/")
                              .replace(".Substring(11)", f".Substring({len(name) + 1})"))
    scripts["skill-update"] = shell.region(scripts["skill-update"], '        if [[ -n ${RMG_SKILL_MIRROR-} ]]',
                                      '        if [[ $version == "$current" ]]',
                                      "        printf 'source=distribution\\n'\n")
    scripts["rmg"] = (scripts["rmg"]
                      .replace("或更高版本", "，且须来自同一发行源")
                      .replace("commands/rmg.sh", "commands/rmg-" + stem + ".sh")
                      .replace("unset PYTHONPATH", "unset PYTHONPATH RMG_HOME"))
    for key, text in scripts.items():
        payloads[f"scripts/{key}.sh"] = text.encode()
