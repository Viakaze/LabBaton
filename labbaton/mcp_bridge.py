"""Line-delimited JSON-RPC over MCP stdio; no long-running jobs in the bridge."""

import json
import sys

from . import __version__, desktop
from .api import TOOLS
from .client import call
from .config import HOME


def handle(method, p):
    if method == "initialize":
        v = p.get("protocolVersion")
        known = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]
        return dict(
            protocolVersion=v if v in known else known[-1],
            capabilities={"tools": {}},
            serverInfo=dict(name=desktop.load(HOME)["server_name"], version=__version__),
            instructions="Use project_brief to resume. Review every experiment manifest before run_experiment. Check receipts with inspect_work.",
        )
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(TOOLS.values())}
    if method == "tools/call":
        try:
            name = p["name"]
            if name not in TOOLS:
                raise ValueError("unknown tool")
            value = call(name, p.get("arguments", {}))
            return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
        except Exception as e:
            return {"isError": True, "content": [{"type": "text", "text": str(e)}]}
    raise KeyError(method)


def main():
    for line in sys.stdin:
        ident = None
        try:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            ident = msg["id"]
            out = dict(result=handle(msg["method"], msg.get("params") or {}))
        except KeyError:
            out = dict(error=dict(code=-32601, message="Method not found"))
        except Exception as e:
            out = dict(error=dict(code=-32602, message=str(e)))
        print(json.dumps(dict(jsonrpc="2.0", id=ident, **out), ensure_ascii=False), flush=True)
