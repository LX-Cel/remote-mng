"""Offline internal CLI for the Agent console acceptance tests. No network or model."""
import argparse
import json
import os
import re
import subprocess
import sys


def demo_draft():
    # This script may run under an unrelated interpreter. Keep the mock output
    # independent from the validator and the manager's own demo generator.
    steps = []

    def step(key, label, role, kind="remote", **fields):
        steps.append(dict(id=key, label=label, role=role, kind=kind, when="success",
                          needs=[steps[-1]["id"]] if steps else [], **fields))

    step("build", "生成演示包", "buildhost", action="build-demo", produces="/out/board.pkg")
    step("version", "记录包版本", "buildhost", action="read-build-id", capture_version=True)
    step("send", "传输并核对文件", "loader", kind="transfer", from_role="buildhost",
         source="{{steps.build.output}}", destination_dir="/in", overwrite=False)
    step("load", "加载设备版本", "loader", action="load-demo board.pkg", cwd="/in")
    step("verify", "回读运行版本", "loader", action="read-running-id", verify_version_from="version")
    step("test", "运行回环测试", "tester", kind="test", test="sim-prbs",
         parameters={"duration": .15, "outcome": "pass"})
    return {"format": "remote-mng.workflow", "version": 2, "name": "回环演示 · 构建与板端验证",
            "description": "仅供本机模拟器。演示包只写入独立目录，命令不适用于真实设备。",
            "requires": [], "steps": steps,
            "roles": [{"kind": "device", "key": key, "label": label} for key, label in
                      (("buildhost", "编译机"), ("loader", "加载节点"), ("tester", "测试节点"))],
            "path_links": [{"source": "send.destination_dir", "target": "load.cwd", "suffix": ""}]}


def reply(prompt):
    challenge = re.search(r"RMG_OK_[0-9a-f]{16}", prompt)
    if challenge:
        return {"kind": "analysis", "text": challenge[0]}
    if '"kind":"analysis"' in prompt or "输出快照" in prompt or "运行回执" in prompt:
        return {"kind": "analysis", "text": "已查看所选记录。请先核对原始输出，不要重复执行。"}
    if "已选回执生成的草稿" in prompt or "原任务" in prompt:
        for field in ("已选回执生成的草稿", "原任务"):
            match = re.search(r'"' + field + r'"\s*:\s*(?=\{)', prompt)
            if match:
                draft, _ = json.JSONDecoder().raw_decode(prompt[match.end():])
                draft["name"] = "核对设备信息"
                return {"kind": "draft", "definition": draft}
    if "build-demo" in prompt and "sim-prbs" in prompt:
        return {"kind": "draft", "definition": demo_draft()}
    return {"kind": "draft", "definition": {
        "format": "remote-mng.workflow", "version": 2, "name": "查看磁盘空间",
        "description": "", "requires": [],
        "roles": [{"kind": "device", "key": "device", "label": "执行设备"}],
        "steps": [{"id": "check", "kind": "remote", "role": "device",
                   "label": "查看磁盘空间", "action": "df -h", "needs": [], "when": "success"}],
    }}


def interactive_input():
    # Avoid Linux canonical-mode truncation and terminal echo of task data. This
    # terminal is created solely for this fixture and never shared with a shell.
    if os.name != "nt":
        import termios
        attrs = termios.tcgetattr(sys.stdin)
        attrs[3] &= ~(termios.ECHO | termios.ICANON)
        attrs[6][termios.VMIN], attrs[6][termios.VTIME] = 1, 0
        termios.tcsetattr(sys.stdin, termios.TCSANOW, attrs)
    print("中文终端已就绪 CODEAGENT_READY", flush=True)
    while True:
        prompt = input()
        if prompt == "size":
            print("SIZE=%dx%d" % os.get_terminal_size(), flush=True)
        elif prompt.strip():
            return prompt


def main():
    parser = argparse.ArgumentParser(prog="codeagent", description="Offline Agent CLI fixture")
    parser.add_argument("--prompt", help="run a single prompt and reply with JSON")
    parser.add_argument("--version", action="version", version="codeagent 1.0.0 (fixture)")
    args = parser.parse_args()
    interactive = args.prompt is None and sys.stdin.isatty()
    if interactive:
        prompt = interactive_input()
    else:
        prompt = args.prompt if args.prompt is not None else sys.stdin.buffer.read().decode("utf-8")
    if not prompt.strip():
        parser.error("missing prompt")
    result = json.dumps(reply(prompt), ensure_ascii=False).encode("utf-8")
    if not interactive:
        sys.stdout.buffer.write(result + b"\n")
        return 0

    # Exercise the actual one-use result channel, not screen text matching.
    command = json.loads(os.getenv("RMG_AGENT_SUBMIT_ARGV", "[]"))
    if not command or command[-4:-1] != ["agent", "submit", "--task-id"]:
        print("CODEAGENT_NO_RETURN_CHANNEL", flush=True)
        return 2
    done = subprocess.run([*command, "--file", "-"], input=result, capture_output=True, timeout=30)
    print("CODEAGENT_SUBMITTED" if done.returncode == 0 else "CODEAGENT_REJECTED", flush=True)
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
