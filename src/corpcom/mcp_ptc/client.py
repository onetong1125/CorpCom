"""Synchronous sandbox entry point backed by process-local MCP sessions."""

import atexit
import json
import os
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from threading import Lock

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def connect(config):
    # Package installers and numeric libraries run within the sandbox's PID budget.
    params = StdioServerParameters(
        command=config["command"], args=config["args"],
        env={"HOME": "/var/mcp-home", "UV_CONCURRENT_INSTALLS": "2",
             "TOKIO_WORKER_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        yield session


async def discover(servers):
    schemas = {}
    for name, config in servers.items():
        async with connect(config) as session:
            schemas[name] = []
            cursor = None
            while True:
                page = await session.list_tools(cursor=cursor)
                schemas[name].extend(tool.model_dump(by_alias=True, exclude_none=True)
                                     for tool in page.tools)
                cursor = page.nextCursor
                if not cursor:
                    break
    return schemas


_stack = ExitStack()
atexit.register(_stack.close)
_portal = None
_sessions = {}
_connect_lock = Lock()


def call(server, tool, arguments):
    """Keep each stdio child alive for the lifetime of this analysis script."""
    global _portal
    with _connect_lock:
        if _portal is None:
            _portal = _stack.enter_context(start_blocking_portal())
        if server not in _sessions:
            catalog = Path(os.environ.get("CORPCOM_MCP_ROOT", "/opt/corpcom-mcp"))
            servers = json.loads((catalog / "servers.json").read_text())
            context = _portal.wrap_async_context_manager(connect(servers[server]))
            _sessions[server] = _stack.enter_context(context)
    response = _portal.call(_sessions[server].call_tool, tool, arguments)
    if response.isError:
        raise RuntimeError(f"{server}.{tool}: {response.content}")
    if response.structuredContent is not None:
        value = response.structuredContent
        return value["result"] if set(value) == {"result"} else value
    if len(response.content) == 1 and response.content[0].type == "text":
        return response.content[0].text
    return [block.model_dump(mode="json", by_alias=True) for block in response.content]
