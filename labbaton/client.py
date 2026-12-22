"""Private JSON RPC over a Unix socket."""

import json
import socket

from .config import SOCKET


def call(method, args=None):
    raw = (json.dumps({"method": method, "params": args or {}}, ensure_ascii=False) + "\n").encode()
    if len(raw) > 512 * 1024:
        raise ValueError("Request too large")
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(100)
        s.connect(SOCKET)
        s.sendall(raw)
        with s.makefile("rb") as f:
            data = json.loads(f.readline(8 * 1024 * 1024))
        if "error" in data:
            raise RuntimeError(data["error"])
        return data["result"]
