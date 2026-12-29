#!/usr/bin/env bash
# Local-only project Skill archives. Validate the complete snapshot before writing.
set -euo pipefail
umask 077
# Git Bash without a locale can mistake UTF-8 path bytes for control characters.
if [[ $OSTYPE == @(msys|cygwin)* ]]; then export LC_ALL=C.UTF-8; fi
export MSYS2_ARG_CONV_EXCL='*'
unset PYTHONHOME PYTHONPATH CDPATH
fail() {
    printf 'remote-mng: %s\n' "$1" >&2
    exit 2
}
[[ ($# == 2 && $1 == verify) || ($# == 3 && ($1 == pack || $1 == unpack)) ]] ||
    fail '用法：skill-files.sh verify 目录 | pack 目录 新ZIP | unpack ZIP 新目录'

local_path() {
    local p=$1
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        p=${p//\\//}
        if [[ $p == [a-zA-Z]:/* ]]; then p=$(/usr/bin/cygpath -u "$p"); fi
    fi
    [[ $p == /* && $p != //* && $p != */ && ! $p =~ [[:cntrl:]] &&
        /$p/ != */../* && /$p/ != */./* ]] || fail '请使用本机绝对路径。'
    printf '%s' "$p"
}
src=$(local_path "$2")
dst=
if [[ $# == 3 ]]; then
    dst=$(local_path "$3")
    [[ ! -e $dst && ! -L $dst ]] || fail '目标已存在，未覆盖。'
    p=${dst%/*}
    [[ -d $p ]] || fail '目标父目录不存在。'
    while [[ -n $p ]]; do
        [[ ! -L $p && ! $p -ef $src ]] || fail '目标不能位于链接或原目录内。'
        p=${p%/*}
    done
fi
export RMG_FILES_MODE=$1
RMG_FILES_REQUIRED='SKILL.md .gitattributes scripts/rmg.sh scripts/prepare.sh'
RMG_FILES_REQUIRED+=' scripts/skill-update.sh scripts/skill-files.sh scripts/skill-release.sh'
export RMG_FILES_REQUIRED
export RMG_FILES_VERSION='(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})'
RMG_FILES_UNSAFE='[\\:\x00-\x1f\x7f*?<>|\x22]|(^|/)(/|$)|[. ](/|$)'
RMG_FILES_UNSAFE+='|(^|/)(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9]|LPT[1-9]) *([./]|$)'
RMG_FILES_UNSAFE+='|(^|/)\.git(/|$)'
export RMG_FILES_UNSAFE
export RMG_FILES_MANIFEST='.remote-mng-install.json'

linux_files() {
    /usr/bin/python3 -I -B - "$src" "$dst" << 'PY'
import hashlib, json, os, pathlib, re, stat, sys, zipfile

mode = os.environ['RMG_FILES_MODE']
manifest = os.environ['RMG_FILES_MANIFEST']
src, dst = map(pathlib.Path, sys.argv[1:])
files, nodes = {}, {}
total = 0

def check(ok):
    if not ok:
        sys.exit(2)

def regular(path):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info.st_size

def add(name, size, stream):
    global total
    total += size
    parts = name.split('/')
    check(len(files) < 512 and total <= 8*1024**2 and len(parts) <= 16)
    check(name != manifest or size <= 1024**2)
    check(not re.search(os.environ['RMG_FILES_UNSAFE'], name, re.I))
    for i in range(1, len(parts) + 1):
        node = '/'.join(parts[:i])
        key = node.casefold()
        check(key not in nodes or (i < len(parts) and nodes[key] == node + '/'))
        nodes[key] = node + ('/' if i < len(parts) else '')
    data = stream.read(size + 1)
    check(len(data) == size)
    files[name] = data

def walk(folder, depth=0):
    check(depth < 16 and stat.S_ISDIR(folder.lstat().st_mode))
    found = False
    for item in folder.iterdir():
        found = True
        if stat.S_ISDIR(item.lstat().st_mode):
            walk(item, depth+1)
        else:
            size = regular(item)
            with item.open('rb') as stream:
                add(item.relative_to(src).as_posix(), size, stream)
    check(found)

for path in (src, dst) if mode != 'verify' else (src,):
    for parent in reversed(path.parents):
        check(stat.S_ISDIR(parent.lstat().st_mode))
if mode == 'unpack':
    check(regular(src) <= 16*1024**2)
    with zipfile.ZipFile(src) as archive:
        check(len(archive.infolist()) <= 512)
        for entry in archive.infolist():
            check(entry.filename.startswith('remote-mng/') and entry.orig_filename == entry.filename)
            check(not entry.external_attr & 0x450 and not entry.flag_bits & 1)
            check(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG))
            check(entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            with archive.open(entry) as stream:
                add(entry.filename[len('remote-mng/'):], entry.file_size, stream)
else:
    walk(src)

# Reconstruct the installer's exact JSON, including field names, sorting and LF.
check(set(os.environ['RMG_FILES_REQUIRED'].split()) <= files.keys())
version = json.loads(files[manifest].decode())['package_version']
check(re.fullmatch(os.environ['RMG_FILES_VERSION'], version))
expected = {'files': {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if k != manifest},
            'format': 1, 'managed_by': 'remote-mng.project-skill', 'package_version': version}
check(files[manifest] == (json.dumps(expected, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode())

if mode == 'pack':
    with zipfile.ZipFile(dst, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr('remote-mng/' + name, data)
elif mode == 'unpack':
    dst.mkdir()
    for name, data in files.items():
        path = dst / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as output:
            output.write(data)
        if name.startswith('scripts/') and name.endswith('.sh'):
            path.chmod(0o700)
print(version)
PY
}

windows_files() {
    local code
    export RMG_FILES_SRC RMG_FILES_DST=
    RMG_FILES_SRC=$(/usr/bin/cygpath -aw "$src")
    if [[ -n $dst ]]; then RMG_FILES_DST=$(/usr/bin/cygpath -aw "$dst"); fi
    IFS= read -r -d '' code << 'PS' || :
$ErrorActionPreference = 'Stop'
[AppContext]::SetSwitch('Switch.System.IO.UseLegacyPathHandling', $false)
[AppContext]::SetSwitch('Switch.System.IO.BlockLongPaths', $false)
Add-Type -AssemblyName System.IO.Compression
$src, $dst = $env:RMG_FILES_SRC, $env:RMG_FILES_DST
# cygpath -aw prefixes long drive paths with \\?\. Keep the same drive-only
# validation and parent checks for them as for ordinary paths.
if ($src.StartsWith('\\?\')) { $src = $src.Substring(4) }
if ($dst -and $dst.StartsWith('\\?\')) { $dst = $dst.Substring(4) }
$mode, $manifest = $env:RMG_FILES_MODE, $env:RMG_FILES_MANIFEST
$files = [Collections.Generic.SortedDictionary[string,byte[]]]::new([StringComparer]::Ordinal)
$nodes = [Collections.Generic.Dictionary[string,string]]::new([StringComparer]::OrdinalIgnoreCase)
$total = 0L

function Assert-Regular($item) {
    if (($item.Attributes -band 0x450) -or !$item.PSObject.Properties['LinkType'] -or $item.LinkType) { throw 'link' }
}
function Add-SkillFile($name, [long]$size, $stream) {
    $script:total += $size
    $parts = $name.Split('/')
    if ($files.get_Count() -ge 512 -or $total -gt 8MB -or $parts.Length -gt 16 -or
        ($name -eq $manifest -and $size -gt 1MB) -or $name -match $env:RMG_FILES_UNSAFE) { throw 'entry' }
    $prefix = ''
    foreach ($part in $parts) {
        $node = $prefix + $part
        if ($nodes.ContainsKey($node) -and ($node -ceq $name -or $nodes[$node] -cne "$node/")) { throw 'duplicate' }
        $prefix = "$node/"
        $nodes[$node] = if ($node -ceq $name) { $node } else { $prefix }
    }
    $data = [byte[]]::new($size)
    $pos = 0
    while ($pos -lt $size) {
        $n = $stream.Read($data, $pos, $size - $pos)
        if (!$n) { throw 'size' }
        $pos += $n
    }
    if ($stream.ReadByte() -ne -1) { throw 'size' }
    $files.Add($name, $data)
}
function Read-SkillTree($dir, $prefix, $depth) {
    if (($dir.Attributes -band 1024) -or $depth -ge 16) { throw 'directory' }
    $items = $dir.GetFileSystemInfos()
    if (!$items.Length) { throw 'empty' }
    foreach ($item in $items) {
        $name = $prefix + $item.Name
        if ($item -is [IO.DirectoryInfo]) {
            Read-SkillTree $item "$name/" ($depth + 1)
        } else {
            Assert-Regular $item
            $stream = $item.OpenRead()
            try { Add-SkillFile $name $item.Length $stream } finally { $stream.Dispose() }
        }
    }
}
foreach ($path in @($src, $dst)) {
    if (!$path) { continue }
    if ($path -notmatch '^[a-zA-Z]:\\' -or $path.Substring(2).Contains(':')) { throw 'path' }
    for ($dir = [IO.Directory]::GetParent($path); $dir; $dir = $dir.Parent) {
        if (!$dir.Exists -or ($dir.Attributes -band 1024)) { throw 'link' }
    }
}
if ($mode -eq 'unpack') {
    $item = [IO.FileInfo]::new($src)
    Assert-Regular $item
    if ($item.Length -gt 16MB) { throw 'zip' }
    $archive = [IO.Compression.ZipArchive]::new($item.OpenRead())
    try {
        if ($archive.Entries.Count -gt 512) { throw 'zip' }
        $prefix = 'remote-mng/'
        foreach ($entry in $archive.Entries) {
            if (!$entry.FullName.StartsWith($prefix, [StringComparison]::Ordinal) -or
                ($entry.ExternalAttributes -band 0x450) -or
                (($entry.ExternalAttributes -shr 16) -band 0xf000) -notin 0,0x8000) { throw 'entry' }
            $stream = $entry.Open()
            try { Add-SkillFile $entry.FullName.Substring($prefix.Length) $entry.Length $stream } finally { $stream.Dispose() }
        }
    } finally { $archive.Dispose() }
} else {
    Read-SkillTree ([IO.DirectoryInfo]::new($src)) '' 0
}

foreach ($name in $env:RMG_FILES_REQUIRED.Split(' ')) {
    if (!$files.ContainsKey($name)) { throw 'required' }
}
$raw = [Text.UTF8Encoding]::new($false, $true).GetString($files[$manifest])
if ($raw -cnotmatch ('"package_version": "(' + $env:RMG_FILES_VERSION + ')"')) { throw 'version' }
$version = $Matches[1]
# The path policy excludes JSON escapes. Compare exact canonical UTF-8 text.
$sum = [Security.Cryptography.SHA256]::Create()
$lines = foreach ($name in $files.get_Keys()) {
    if ($name -ceq $manifest) { continue }
    $digest = [BitConverter]::ToString($sum.ComputeHash($files[$name])).Replace('-', '').ToLowerInvariant()
    '    "' + $name + '": "' + $digest + '"'
}
$expected = @('{', '  "files": {', ($lines -join ",`n"), '  },', '  "format": 1,',
              '  "managed_by": "remote-mng.project-skill",',
              ('  "package_version": "' + $version + '"'), '}', '') -join "`n"
if (!$raw.Equals($expected)) { throw 'manifest' }

if ($mode -eq 'pack') {
    $output = [IO.File]::Open($dst, 'CreateNew', 'Write')
    $archive = [IO.Compression.ZipArchive]::new($output, 'Create')
    try {
        foreach ($name in $files.get_Keys()) {
            $stream = $archive.CreateEntry("remote-mng/$name").Open()
            try { $stream.Write($files[$name], 0, $files[$name].Length) } finally { $stream.Dispose() }
        }
    } finally { $archive.Dispose() }
} elseif ($mode -eq 'unpack') {
    if ([IO.Directory]::Exists($dst)) { throw 'occupied' }
    foreach ($name in $files.get_Keys()) {
        $file = [IO.Path]::Combine($dst, $name)
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
        $stream = [IO.File]::Open($file, 'CreateNew', 'Write')
        try { $stream.Write($files[$name], 0, $files[$name].Length) } finally { $stream.Dispose() }
    }
}
$version
PS
    "$ps" -NoLogo -NoProfile -NonInteractive -Command "$code"
}

case $OSTYPE in
    linux*)
        [[ -x /usr/bin/python3 ]] || fail '需要系统 Python 3.8 或更高版本。'
        run=linux_files
        ;;
    msys* | cygwin*)
        ps="${SYSTEMROOT:-C:/Windows}/System32/WindowsPowerShell/v1.0/powershell.exe"
        [[ -x $ps ]] || fail '需要 Windows PowerShell 5.1。'
        run=windows_files
        ;;
    *) fail '仅支持 Linux、WSL 或 Windows Git Bash。' ;;
esac
if [[ -n $dst ]]; then
    final=$dst
    stage=$(/usr/bin/mktemp -d -- "${dst%/*}/.rmg-files-XXXXXXXX" 2> /dev/null) || fail '无法创建暂存目录。'
    trap '/usr/bin/rm -rf -- "$stage"' EXIT
    trap 'exit 2' HUP INT TERM
    dst=$stage/item
fi
version=$("$run" 2> /dev/null) || fail 'Skill 文件或归档校验失败，请检查目录、托管清单、发行版本和文件完整性。'
version=${version%$'\r'}
[[ $version =~ ^$RMG_FILES_VERSION$ ]] || fail '未能核对 Skill 版本。'
if [[ -n $dst ]]; then
    if ! /usr/bin/mv -nT -- "$dst" "$final" 2> /dev/null || [[ -e $dst ]]; then
        fail '无法写入新目标，未覆盖已有内容。'
    fi
fi
printf '%s\n' "$version"
