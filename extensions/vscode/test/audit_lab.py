"""Check a completed disposable desktop run through the manager, independently of the UI."""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from remote_mng.client import Client


def check(valid, message):
    if not valid:
        raise ValueError(message)


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


async def verify(lab: Path, profile: Path):
    lab, profile = lab.resolve(strict=True), profile.resolve(strict=True)
    check(all(".test-state" in path.parts for path in (lab, profile)), "Expected a test directory")
    info = read(lab / "ready.json")
    check(read(profile / "lab.json") == info and Path(info["project"]) == lab / "工程 A", "Wrong lab")
    check((lab / "lab-source/文件/样例 01.pkg").read_bytes() == b"safe fixture", "Wrong SFTP lab")
    client = Client(home=lab / "state", autostart=False)
    digest = sha256((profile.parent / "remote-mng-dev.vsix").read_bytes()).hexdigest()

    def proof(name):
        result = read(profile / f"desktop-{name}.json")
        check(result["digest"] == digest and result["lab"] == info["run"], "Unexpected package or proof")
        return result

    original = proof("proof")["original"]
    single, deployed, solo = proof("verify"), proof("deploy"), proof("ti")
    check(original == info["run"] and proof("recover")["original"] == single["id"], "Wrong recovery")
    expected = {info["baseline"], info["stale"], original, single["id"], deployed["id"]}
    for item in (single, deployed):
        actual = await client.call("verify.lookup", {"request_id": item["request"]})
        check(actual["id"] == item["id"], "Single-board receipt changed")
    for phase in ("batch", "background"):
        record = await client.call("verify.lookup", {"request_id": proof(phase)["request"]})
        check(record["state"] == "finished", "Batch still in progress")
        check([c["target"] for c in record["children"]] == ["A", "B"], "Unexpected batch targets")
        check(all(c["submitted"] for c in record["children"]), "Unstarted target")
        expected.update(c["id"] for c in record["children"])
    workflows = await client.call("workflow.runs", {"limit": 40})
    check(workflows["total"] == len(expected) == 9 and expected == {r["id"] for r in workflows["runs"]},
          "Unexpected workflow count, possible duplicate submission")
    for row in workflows["runs"]:
        check(row["state"] == ("failed" if row["id"] == info["stale"] else "succeeded"), "Wrong run outcome")
    tests = await client.call("test.list", {"limit": 40})
    check(len(tests["runs"]) == 8 and not tests["next_cursor"], "Unexpected number of TI runs")
    check(solo["id"] in {r["id"] for r in tests["runs"]}, "Missing standalone TI")
    check(all(r["state"] == "completed" and r["verdict"] == "pass" and r["written"] for r in tests["runs"]),
          "Incomplete TI evidence")
    relay = await client.call("file.status", {"operation_id": proof("relay")["id"]})
    payload = (lab / "lab-sink/样例 01.pkg").read_bytes()
    check(payload == b"safe fixture" and relay["state"] == "succeeded" and
          relay["result"]["sha256"] == sha256(payload).hexdigest(), "Unverified relay")
    original_session = info["session"]
    second = proof("independent")["second"]
    check(second != original_session and proof("independent")["original"] == original_session, "Wrong session")
    for sid in (original_session, second):
        result = await client.call("session.observe", {"id": sid, "offset": 0, "after_event": 0, "wait": 0})
        session = result["session"]
        check(session["state"] == "open" and session["target"] == "lab-console" and not session.get("controller"),
              "A terminal was closed or claimed")
        check(session["cursor"] == len("终端已连接 · 仅回显\r\nlab@board:~$ ".encode()), "Unexpected echo or input")
    metrics = proof("timing")
    check(len(metrics["samples"]) == 30, "Missing timing samples")
    summary = {"workflows": 9, "expected_failures": 1, "tests": 8, "relay_verified": True,
               "unclaimed_sessions": 2, "timing": metrics["timings"], "digest": digest}
    (profile / "manager-audit.json").write_text(json.dumps(summary) + "\n", encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("profile", type=Path)
    args = parser.parse_args()
    asyncio.run(verify(args.lab, args.profile))
