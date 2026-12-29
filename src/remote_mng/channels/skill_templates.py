"""Apply release-owned paths and source policies to upstream Skill templates."""
from pathlib import Path

from ..identity import stamp
from . import shell
from .source import invalid


def instructions(payload, profile):
    name = "remote-mng-" + profile["id"]
    text = payload.decode().replace("skills/remote-mng/", "skills/" + name + "/")
    if profile["source"] == "offline":
        text = shell.region(text, "2. 告知用户将从 GitHub", "3. 准备成功后",
                            "2. 只使用已核验的本机程序包和可信摘要。经授权后运行同一入口加 "
                            "`--prepare --offline ZIP绝对路径 SHA256`，不联网，不附带业务参数。\n")
    else:
        text = text.replace("GitHub 的 LX-Cel/remote-mng 发行标签", name + " 的指定发行源")
    return text.encode()


def _archive_paths(script, name):
    # A pinned older core may still use the original fixed-width Windows ZIP prefix.
    # Accept exactly the two reviewed layouts. Keep the check and slice in sync.
    prefix = "        $prefix = 'remote-mng/'"
    entries = "        foreach ($entry in $archive.Entries) {"
    check = "$entry.FullName.StartsWith($prefix, [StringComparison]::Ordinal)"
    strip = "$entry.FullName.Substring($prefix.Length)"
    old_strip = "$entry.FullName.Substring(11)"
    if old_strip in script:
        script = shell.substitute(script, entries, prefix + "\n" + entries)
        script = shell.substitute(script, check.replace("$prefix", "'remote-mng/'"), check)
        script = shell.substitute(script, old_strip, strip)
    if any(script.count(marker) != 1 for marker in (prefix, entries, check, strip)):
        raise invalid("Unrecognized Skill archive layout")
    return shell.substitute(script, "remote-mng/", name + "/")


def personalize(payloads, profile, digests=None):
    """Route all generated paths and fetches. Do not interpolate YAML in executable shell text."""
    stem = profile["id"]
    name = "remote-mng-" + stem
    offline = profile["source"] == "offline"
    for key, value in list(payloads.items()):
        if not key.endswith(".md"):
            continue
        text = value.decode().replace("skills/remote-mng/", f"skills/{name}/")
        text = text.replace("LX-Cel/remote-mng", name)
        if key == "SKILL.md":
            text = shell.substitute(text, "name: remote-mng\n", "name: " + name + "\n")
        if key == "references/skill-updates.md":
            note = ("此发行只支持本机备份和已核验的离线 Skill ZIP。" if offline else
                    "从当前发行源检查更新。离线更新只使用经核验的 Skill ZIP 和摘要。")
            text = "\n".join(note if "默认检查" in line else line for line in text.splitlines()
                             if not (offline and line in {'bash "$entry" check', 'bash "$entry" check --version X.Y.Z'})) + "\n"
        if key == "references/updates.md":
            note = ("此发行只支持完整的离线安装包，不查询在线版本。" if offline else
                    "检查时只使用当前发行源，校验签名与摘要。来源不可用时保留当前安装。")
            text = "\n".join(note if "GitHub CLI" in line else line for line in text.splitlines()) + "\n"
        payloads[key] = text.encode()
    scripts = {Path(k).stem: v.decode().replace("\r\n", "\n") for k, v in payloads.items() if k.endswith(".sh")}
    required = {"rmg", "prepare", "skill-files", "skill-release", "skill-update"}
    if scripts.keys() != required:
        raise invalid("This upstream companion needs a compatible distribution builder")
    for key in ("rmg", "skill-update"):
        scripts[key] = shell.substitute(scripts[key], "skills/remote-mng", "skills/" + name)
        scripts[key] = shell.substitute(scripts[key], "remote-mng-skill", name + "-skill")
    scripts["skill-update"] = shell.substitute(scripts["skill-update"], ".remote-mng-project.lock",
                                              "." + name + "-project.lock")
    for directory in ("runtimes", "state"):
        scripts["rmg"] = shell.substitute(scripts["rmg"], directory + "/$platform",
                                         directory + "/" + stem + "/$platform")
    main = shell.region(scripts["rmg"], 'if [[ ! -v RMG_CLI ]] && ! $cached; then', '[[ -n $cli ]] || missing',
                   'if [[ ! -v RMG_CLI ]] && ! $cached; then\n'
                   '    cli="$HOME/.local/share/' + name + '/bin/rmg"\n'
                   '    if [[ $OSTYPE == @(msys|cygwin)* ]]; then cli="$LOCALAPPDATA/' + name + '/bin/rmg"; fi\n'
                   '    [[ -x $cli ]] || cli=""\nfi\n')
    # A different auto-detected version can be resolved in the private Skill cache.
    # Never ignore a user's explicit binding or silently change the publisher.
    checks = '''identity=$("$cli" --json distribution stamp < /dev/null 2> /dev/null) || fail '无法核对发行身份。'
[[ ${identity%$'\\r'} == '"''' + stamp(profile) + '''"' ]] || fail '所选程序属于其他发行。'
if [[ $version != "remote-mng $minimum" ]]; then
    if $cached || [[ -v RMG_CLI ]]; then fail '所选程序与当前 Skill 要求的版本不同。'; fi
    missing '本机安装与项目指定的版本不同。'
fi
if $prepare; then
    printf '%s\\n' "$version"
    exit 0
fi
'''
    scripts["rmg"] = shell.region(main, "if $cached; then\n", 'exec "$cli" "$@"\n', checks)
    scripts["prepare"] = shell.prepare(scripts["prepare"], profile, digests)
    scripts["skill-release"] = shell.skill_release(scripts["skill-release"], profile)
    scripts["skill-files"] = _archive_paths(scripts["skill-files"], name)
    scripts["skill-update"] = shell.region(scripts["skill-update"], '        if [[ -n ${RMG_SKILL_MIRROR-} ]]',
                                      '        if [[ $version == "$current" ]]',
                                      "        printf 'source=distribution\\n'\n")
    scripts["rmg"] = (shell.substitute(scripts["rmg"], "unset PYTHONPATH", "unset PYTHONPATH RMG_HOME")
                      .replace(" 或更高版本", "，且须来自同一发行源")
                      .replace("commands/rmg.sh", "commands/rmg-" + stem + ".sh"))
    for key, text in scripts.items():
        payloads[f"scripts/{key}.sh"] = text.encode()
