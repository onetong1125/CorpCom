"""Serve credentialed MCP calls for one workspace execution under a separate UID."""

import json
import os
import select
import socket
import sys
from pathlib import Path
from stat import S_ISDIR


def main(address):
    # Only this UID can populate the launchers' package cache.
    cache = Path(f"/var/mcp-home/private-{os.getuid()}")
    cache.mkdir(mode=0o700, exist_ok=True)
    info = cache.lstat()
    if not S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Unsafe MCP worker cache: {cache}")
    os.environ["CORPCOM_MCP_HOME"] = str(cache)
    catalog = Path(os.environ["CORPCOM_MCP_ROOT"])
    launches = json.loads((catalog / "servers.json").read_text())
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("\0" + address)
        listener.listen()
        print("ready", flush=True)
        while True:
            ready, _, _ = select.select([sys.stdin, listener], [], [])
            if sys.stdin in ready:
                return
            peer, _ = listener.accept()
            with peer:
                from corpcom.mcp_ptc.client import call

                try:
                    with peer.makefile("r") as stream:
                        server, tool, args = json.load(stream)
                    if not launches[server].get("required_env"):
                        raise ValueError(f"Server does not require credentials: {server}")
                    reply = {"result": call(server, tool, args)}
                except Exception as exc:
                    reply = {"error": f"{type(exc).__name__}: {exc}"}
                try:
                    peer.sendall(json.dumps(reply).encode())
                except BrokenPipeError:
                    print("MCP caller disconnected before reading its result", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1])
