"""Synchronous sandbox entry point backed by process-local MCP sessions."""

import atexit
import json
import logging
import os
import socket
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from threading import Lock
from time import monotonic

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from corpcom.mcp_ptc import launch_label

# docker exec has its own stderr. Send MCP logs to the container's Docker log stream.
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
destination = os.getenv("CORPCOM_MCP_LOG")
handler = logging.FileHandler(destination) if destination else logging.StreamHandler()
execution = os.getenv("CORPCOM_EXECUTION_ID", "-")
handler.setFormatter(logging.Formatter(f"%(levelname)s %(name)s execution={execution} %(message)s"))
logger.addHandler(handler)
logger.propagate = False


@asynccontextmanager
async def connect(name, config):
    # Package installers and numeric libraries run within the sandbox's PID budget.
    started = monotonic()
    logger.info("MCP 启动服务 server=%s launch=%s", name, launch_label(config))
    env = {"HOME": os.environ.get("CORPCOM_MCP_HOME", "/var/mcp-home"), "UV_CONCURRENT_INSTALLS": "2",
           "TOKIO_WORKER_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"}
    env.update({key: os.environ[key] for key in config.get("required_env", [])})
    if config["command"] == "npx":
        env["npm_config_loglevel"] = "http"
    params = StdioServerParameters(
        command=config["command"], args=config["args"],
        env=env,
    )
    async with stdio_client(params, errlog=handler.stream) as streams, ClientSession(*streams) as session:
        await session.initialize()
        logger.info("MCP 会话就绪 server=%s elapsed=%.2fs", name, monotonic() - started)
        yield session


async def discover(servers):
    schemas = {}
    for name, config in servers.items():
        async with connect(name, config) as session:
            logger.info("MCP tools/list server=%s", name)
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
    if server not in _sessions:
        catalog = Path(os.environ.get("CORPCOM_MCP_ROOT", "/opt/corpcom-mcp"))
        servers = json.loads((catalog / "servers.json").read_text())
        if servers[server].get("required_env") and os.getenv("CORPCOM_MCP_SOCKET"):
            with socket.socket(socket.AF_UNIX) as peer:
                peer.connect("\0" + os.environ["CORPCOM_MCP_SOCKET"])
                peer.sendall(json.dumps([server, tool, arguments]).encode())
                peer.shutdown(socket.SHUT_WR)
                with peer.makefile("r") as stream:
                    reply = json.load(stream)
            if "error" in reply:
                raise RuntimeError(reply["error"])
            return reply["result"]
    with _connect_lock:
        if _portal is None:
            _portal = _stack.enter_context(start_blocking_portal())
        if server not in _sessions:
            context = _portal.wrap_async_context_manager(connect(server, servers[server]))
            try:
                _sessions[server] = _stack.enter_context(context)
            except Exception as exc:
                cause = exc
                while isinstance(cause, BaseExceptionGroup):
                    cause = cause.exceptions[0]
                logger.error("MCP 会话启动失败 server=%s error=%s", server, cause)
                raise
    started = monotonic()
    logger.info("MCP tools/call 开始 server=%s tool=%s", server, tool)
    try:
        response = _portal.call(_sessions[server].call_tool, tool, arguments)
        if response.isError:
            raise RuntimeError(f"{server}.{tool}: {response.content}")
    except Exception as exc:
        logger.error("MCP tools/call 失败 server=%s tool=%s elapsed=%.2fs error=%s",
                     server, tool, monotonic() - started, type(exc).__name__)
        raise
    logger.info("MCP tools/call 完成 server=%s tool=%s elapsed=%.2fs", server, tool, monotonic() - started)
    if response.structuredContent is not None:
        value = response.structuredContent
        return value["result"] if set(value) == {"result"} else value
    if len(response.content) == 1 and response.content[0].type == "text":
        return response.content[0].text
    return [block.model_dump(mode="json", by_alias=True) for block in response.content]
