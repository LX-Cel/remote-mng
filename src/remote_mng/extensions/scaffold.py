"""Small, vendorable, dependency-free SDKs for the versioned stdio protocol."""
from pathlib import Path

from .contract import require, valid_id

PYTHON_SDK = r'''"""remote-mng extension API 1. Reserve stdout for the protocol."""
import json
import sys


def send(**body):
    data = json.dumps({"jsonrpc": "2.0", **body}, ensure_ascii=False, allow_nan=False)
    sys.stdout.buffer.write(data.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def receive():
    data = sys.stdin.buffer.readline()
    if not data:
        raise SystemExit
    return json.loads(data)


class Context:
    def __init__(self, request):
        self.request = request["id"]
        self.context = request["params"]["context"]
        self.event = request["params"].get("event")
        self._index = 0

    def progress(self, percent, message=""):
        send(method="progress", params={"request": self.request, "percent": percent, "message": message})

    def read(self, permission):
        self._index += 1
        send(id=self._index, method="read", params={"request": self.request, "permission": permission})
        reply = receive()
        if reply.get("id") != self._index or "error" in reply:
            raise PermissionError(permission)
        return reply["result"]


def serve(handler):
    while True:
        request = receive()
        params = request["params"]
        try:
            result = handler(params["action"], params["input"], Context(request))
            send(id=request["id"], result=result)
        except Exception:
            send(id=request["id"], error={"code": -32000, "message": "Action failed"})
'''

NODE_SDK = r'''// remote-mng extension API 1. Reserve stdout for the protocol.
const lines = require("node:readline").createInterface({input: process.stdin})[Symbol.asyncIterator]();
const send = body => process.stdout.write(JSON.stringify({jsonrpc: "2.0", ...body}) + "\n");
async function receive() {
    const line = await lines.next();
    if (line.done) process.exit(0);
    return JSON.parse(line.value);
}

exports.serve = async handler => {
    for (;;) {
        const {id, params} = await receive();
        let index = 0;
        const ctx = {
            context: params.context,
            event: params.event,
            progress(percent, message = "") {
                send({method: "progress", params: {request: id, percent, message}});
            },
            async read(permission) {
                send({id: ++index, method: "read", params: {request: id, permission}});
                const reply = await receive();
                if (reply.id !== index || reply.error) throw new Error(permission);
                return reply.result;
            }
        };
        try {
            send({id, result: await handler(params.action, params.input, ctx)});
        } catch {
            send({id, error: {code: -32000, message: "Action failed"}});
        }
    }
};
'''

PYTHON_MAIN = '''from rmg_sdk import serve


def run(action, data, ctx):
    ctx.progress(50)
    return {"message": data["text"]}


if __name__ == "__main__":
    serve(run)
'''

NODE_MAIN = '''const {serve} = require("./rmg_sdk.cjs");

serve(async (action, data, ctx) => {
    ctx.progress(50);
    return {message: data.text};
});
'''

TEMPLATE = """id: {key}
name: {key}
version: 1.0.0
apiVersion: 1
{runtime}
capabilities:
  - id: echo
    title: Echo
    contributions: [workspace.actions, agent.tools, workflow.steps]
    input:
      type: object
      properties:
        text: {{type: string, title: Text, default: Hello}}
    output:
      type: object
      required: [message]
      properties:
        message: {{type: string}}
    view:
      - {{kind: text, title: Message, field: message}}
"""


def init(directory, runtime, key=None, template="action"):
    path = Path(directory).resolve()
    key = valid_id(key or path.name)
    path.mkdir(parents=True, exist_ok=True)
    files = {}
    if runtime == "python":
        files = {"main.py": PYTHON_MAIN, "rmg_sdk.py": PYTHON_SDK}
        setting = "runtime: {type: process, entry: main.py}\nfiles: [rmg_sdk.py]"
    elif runtime == "node":
        files = {"main.cjs": NODE_MAIN, "rmg_sdk.cjs": NODE_SDK}
        setting = "runtime: {type: process, entry: main.cjs}\nfiles: [rmg_sdk.cjs]"
    else:
        setting = "runtime: {type: declarative}"
    files["extension.yaml"] = TEMPLATE.format(key=key, runtime=setting)
    if runtime == "declarative":
        files["extension.yaml"] += '    result: {message: "$input.text"}\n'
    if template == "transport":
        require(runtime == "python", "The transport template uses Python")
        files = {"extension.yaml": TRANSPORT.format(key=key), "main.py": TRANSPORT_MAIN, "rmg_sdk.py": PYTHON_SDK}
    if template == "adapter":
        runtime = "declarative"
        files = {"extension.yaml": ADAPTER.format(key=key)}
    require(not any((path / name).exists() for name in files), "Use an empty directory to avoid overwriting work")
    for name, text in files.items():
        with (path / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    return {"id": key, "directory": str(path), "runtime": runtime}


TRANSPORT_MAIN = '''"""Replace the upstream socket with another byte transport. Leave SSH to the host."""
import socket
import threading

from rmg_sdk import serve


def pipe(reader, writer):
    try:
        while data := reader.recv(65536):
            writer.sendall(data)
    finally:
        try:
            writer.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def connect(action, data, ctx):
    route = ctx.context["route"]
    upstream = socket.create_connection((route["host"], route["port"]), timeout=10)
    local = socket.create_connection(("127.0.0.1", route["callback"]), timeout=10)
    local.sendall(route["ticket"].encode("ascii"))
    local.settimeout(None)
    upstream.settimeout(None)
    for left, right in ((upstream, local), (local, upstream)):
        threading.Thread(target=pipe, args=(left, right), daemon=True).start()
    return {"connected": True}


if __name__ == "__main__":
    serve(connect)
'''

TRANSPORT = """id: {key}
name: {key}
version: 1.0.0
apiVersion: 1
runtime: {{type: process, entry: main.py, timeout: 15}}
files: [rmg_sdk.py]
capabilities:
  - id: connect
    title: SSH route
    contributions: [transport.routes]
    permissions: [transport.open]
    input: {{type: object}}
    output:
      type: object
      required: [connected]
      properties:
        connected: {{type: boolean}}
"""

ADAPTER = """id: {key}
name: {key}
version: 1.0.0
apiVersion: 1
runtime: {{type: declarative}}
capabilities:
  - id: resolve
    title: Device profile
    contributions: [device.adapters, agent.tools]
    input:
      type: object
      properties:
        address: {{type: string, title: Address, default: localhost}}
    output:
      type: object
      required: [host, protocol, port]
      properties:
        host: {{type: string}}
        protocol: {{type: string}}
        port: {{type: integer}}
    result: {{host: "$input.address", protocol: ssh, port: 22}}
"""
