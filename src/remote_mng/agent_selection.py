"""Interactive Agent selection shared by the CLI and the offline launcher."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


AGENT_IDS = ("claude-code", "codex", "opencode", "hermes")


def _answer(prompt):
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input().strip()
    except EOFError:
        return None


def _windows_folder():
    """Return the selected directory, or let the console handle the fallback."""
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$dialog = [Windows.Forms.FolderBrowserDialog]::new(); "
        "$dialog.Description = 'Choose the directory your Agent scans for Skills'; "
        "try { if ($dialog.ShowDialog() -eq 'OK') { ConvertTo-Json -Compress -InputObject $dialog.SelectedPath } } "
        "finally { $dialog.Dispose() }"
    )
    try:
        response = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=300,
                                  creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        value = json.loads(response.stdout.decode("utf-8-sig"))
        return value if isinstance(value, str) and value else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def absolute_user_dir(value):
    """Resolve a user's relative input from the launching directory, before staging."""
    if not value.strip() or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("A local directory must be nonempty and contain no control characters")
    return str(Path(os.path.abspath(Path(value).expanduser())))


def _custom_directory():
    prompt = "输入 Agent 会扫描的 Skills 父目录"
    if os.name == "nt":
        value = _answer(prompt + "（直接回车打开文件夹选择器）：")
        if value == "":
            value = _windows_folder() or _answer(prompt + "（回车返回）：")
    else:
        value = _answer(prompt + "（回车返回）：")
    if not value:
        return None
    if len(value) > 1 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    try:
        return absolute_user_dir(value)
    except (OSError, RuntimeError, ValueError):
        print("无法识别这个目录，请核对后重新选择。", file=sys.stderr)
        return None


def select_agents(hosts):
    """Present a single review before installing the selected Skill copies."""
    labels = {row["id"]: row["label"] for row in hosts}
    detected = [row for row in hosts if row["detected"]]
    while True:
        print("\n为 Agent 安装 remote-mng Skill", file=sys.stderr)
        if not detected:
            print("未检测到已适配的 Agent。", file=sys.stderr)
        for number, host in enumerate(detected, start=1):
            print(f"  {number}. {host['label']}", file=sys.stderr)
        print("  C. 自定义 Skill 安装目录\n  0. 跳过新增接入", file=sys.stderr)
        answer = _answer("输入编号，可用空格分隔（回车跳过）：")
        if answer in (None, "", "0"):
            return {"agents": [], "skill_dirs": []}
        choices = list(dict.fromkeys(answer.lower().replace("，", " ").replace(",", " ").split()))
        numbered = {str(number): host for number, host in enumerate(detected, start=1)}
        if any(choice not in numbered and choice != "c" for choice in choices):
            print("请使用列表中的编号或 C。", file=sys.stderr)
            continue
        selected = [numbered[choice] for choice in choices if choice in numbered]
        directory = _custom_directory() if "c" in choices else None
        if not selected and not directory:
            continue
        print("\n确认 Skill 安装位置", file=sys.stderr)
        for host in selected:
            destination = Path(host["skills_dir"]) / "remote-mng" / "SKILL.md"
            print(f"  {host['label']} · {destination}", file=sys.stderr)
            if host.get("shared_with"):
                readers = (labels.get(name, name) for name in host["shared_with"])
                print("  还可由这些客户端读取：" + "、".join(readers), file=sys.stderr)
        if directory:
            print(f"  自定义目录 · {Path(directory) / 'remote-mng' / 'SKILL.md'}", file=sys.stderr)
        confirmed = _answer("安装这些 Skill？ [y/N]：")
        if confirmed is None:
            return {"agents": [], "skill_dirs": []}
        if confirmed.lower() in ("y", "yes", "是"):
            return {"agents": [host["id"] for host in selected], "skill_dirs": [directory] if directory else []}
