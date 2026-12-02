"""Discover stdio tools in Docker and publish a persistent research catalog."""

import fcntl
import json
import keyword
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from corpcom import sandbox
from corpcom.function_catalog import FUNCTIONS, list_function_summaries
from corpcom.mcp_ptc import launch_label

logger = logging.getLogger(__name__)

DOMAINS = {
    "market": "行情：查询证券价格走势。",
    "fundamentals": "财报指标：查询结构化财务报表数字。",
    "disclosures": "公司披露：查找公告和定期报告原文。",
}


class StdioServer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["stdio"]
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    domains: list[Literal["market", "fundamentals", "disclosures"]]
    required_env: list[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]] = Field(default_factory=list)
    description: str = Field(min_length=1)
    tool_exposure_mode: Literal["summary", "detailed"] = "summary"


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mcpServers: dict[str, StdioServer]


def python_name(wire: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_]", "_", wire)
    if not name or name[0].isdigit() or name.startswith("_"):
        name = "mcp_" + name
    return name + "_" if keyword.iskeyword(name) else name


def generate_function(server: str, tool: dict) -> tuple[str, dict]:
    """Derive the wrapper and its documentation from the same wire-name mapping."""
    schema = tool["inputSchema"]
    params = []
    entries = []
    used_names = set()
    properties = schema.get("properties", {})
    for wire in properties:
        name = python_name(wire)
        while name in used_names:
            name += "_"
        used_names.add(name)
        required = wire in schema.get("required", [])
        params.append(name if required else name + "=_missing")
        entries.append(f"{wire!r}: {name}")
    # Accept additional keys for dictionary-shaped schemas.
    extra = schema.get("additionalProperties", True) is not False
    signature = ["*"] + params if params else []
    if extra:
        signature.append("**_extra")
        entries.append("**_extra")
    wire_name = tool["name"]
    name = python_name(wire_name)
    sig = f"{name}({', '.join(signature)})"
    doc = {
        "import": f"from tools.{server} import {name}",
        "signature": sig,
        "description": tool.get("description", ""),
        "inputSchema": schema,
    }
    if "outputSchema" in tool:
        doc["outputSchema"] = tool["outputSchema"]
    source = (
        f"def {sig}:\n"
        f"    {doc['description']!r}\n"
        f"    _arguments = {{{', '.join(entries)}}}\n"
        f"    return _call({server!r}, {wire_name!r}, "
        "{k: v for k, v in _arguments.items() if v is not _missing})\n"
    )
    return source, doc


@dataclass
class ResearchCatalog:
    servers: dict[str, StdioServer]
    docs: dict[str, dict[str, dict]]
    directory: Path | None = None

    def domains(self) -> dict[str, str]:
        available = {key.partition(".")[0] for key in FUNCTIONS}
        for server in self.servers.values():
            available.update(server.domains)
        return {key: description for key, description in DOMAINS.items() if key in available}

    def server_tools(self, server: str) -> list[dict]:
        return [
            {"tool": name, "summary": doc["description"].partition("\n")[0]}
            for name, doc in self.docs[server].items()
        ]

    def domain_entries(self, domain: str) -> dict:
        if domain not in self.domains():
            raise ValueError(f"Unknown research domain: {domain}")
        servers = []
        for name, config in self.servers.items():
            if domain in config.domains:
                entry = {"server": name, "summary": config.description}
                if config.tool_exposure_mode == "detailed":
                    entry["tools"] = self.server_tools(name)
                servers.append(entry)
        functions = [item for item in list_function_summaries()
                     if item["function_id"].partition(".")[0] == domain]
        return {"servers": servers, "functions": functions}


def discover_server(name: str, launch: dict) -> list[dict]:
    """Run tools/list using the same launch entry that the wrappers will use."""
    probe = (
        "import asyncio, json, sys; from corpcom.mcp_ptc.client import discover; "
        "json.dump(asyncio.run(discover(json.load(sys.stdin))), sys.stdout)"
    )
    container = f"corpcom-discover-{uuid4().hex}"
    command = [
        "docker", "run", "--rm", "--name", container, "-i", "--read-only", "--tmpfs", "/tmp",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--volume", "/var/mcp-home", "--memory", "1g", "--pids-limit", "64",
        "--user", sandbox.sandbox_user(),
        *[flag for var in launch.get("required_env", []) for flag in ("--env", var)],
        sandbox.IMAGE, "python", "-c", probe,
    ]
    logger.info("MCP 启动临时发现容器 server=%s container=%s launch=%s",
                name, container, launch_label(launch))
    try:
        response = subprocess.run(
            command, input=json.dumps({name: launch}), text=True, capture_output=True,
            timeout=sandbox.MCP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
        raise RuntimeError(f"MCP discovery timed out after {sandbox.MCP_TIMEOUT_SECONDS} seconds: {name}") from None
    except OSError as exc:
        raise RuntimeError(f"MCP discovery failed for {name}: {exc}") from exc
    if response.returncode:
        raise RuntimeError(f"MCP discovery failed for {name} (exit {response.returncode}): {response.stderr.strip()}")
    return json.loads(response.stdout)[name]


def render_server(snapshot: Path, server: str, tools: list[dict]) -> dict:
    package = snapshot / "tools"
    docs = {}
    doc_dir = snapshot / "docs" / server
    doc_dir.mkdir(parents=True)
    module = ["from corpcom.mcp_ptc.client import call as _call\n_missing = object()\n"]
    for tool in tools:
        name = python_name(tool["name"])
        if name in docs:
            raise ValueError(f"Duplicate generated name: {server}.{name}")
        source, doc = generate_function(server, tool)
        module.append(source)
        docs[name] = doc
        (doc_dir / f"{name}.md").write_text(
            f"# {server}.{name}\n\n{doc['description']}\n\n"
            f"```python\n{doc['import']}\n```\n\nSignature: `{doc['signature']}`\n\n"
            + json.dumps({k: v for k, v in doc.items() if k.endswith("Schema")},
                         ensure_ascii=False, indent=2) + "\n"
        )
    (package / f"{server}.py").write_text("\n".join(module))
    return docs


# Bump when the generated wrapper or index format changes.
GENERATOR_VERSION = 1


def _cached_docs(current: Path, server: str, launch: dict) -> dict | None:
    index = current / "index" / f"{server}.json"
    if not index.is_file() or not (current / "tools" / f"{server}.py").is_file():
        return None
    entry = json.loads(index.read_text())
    if entry["version"] != GENERATOR_VERSION or entry["launch"] != launch:
        return None
    docs_dir = current / "docs" / server
    if not docs_dir.is_dir() or any(not (docs_dir / f"{name}.md").is_file() for name in entry["tools"]):
        return None
    return entry["tools"]


def load_catalog(config_path: Path, directory: Path) -> ResearchCatalog:
    """Serialize startup reconciliation; a single rename publishes the complete checkout."""
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        servers = Registration.model_validate_json(config_path.read_bytes()).mcpServers
        enabled = {}
        for name, server in servers.items():
            if python_name(name) != name:
                raise ValueError(f"Use a Python module identifier for server {name!r}")
            missing = [key for key in server.required_env if not os.environ.get(key, "").strip()]
            if missing:
                logger.warning("MCP 服务未启用 server=%s 缺少配置=%s", name, ", ".join(missing))
            else:
                enabled[name] = server
        return _publish(directory, enabled)


def _publish(root: Path, servers: dict[str, StdioServer]) -> ResearchCatalog:
    current = root / "current"
    launches = {}
    for name, server in servers.items():
        launch = server.model_dump(include={"command", "args"})
        if server.required_env:
            launch["required_env"] = server.required_env
        launches[name] = launch
    cached = {name: _cached_docs(current, name, launch) for name, launch in launches.items()}
    launch_file = current / "servers.json"
    previous_launches = json.loads(launch_file.read_text()) if launch_file.is_file() else {}
    if (all(docs is not None for docs in cached.values())
            and (current / "tools/__init__.py").is_file()
            and launch_file.is_file() and previous_launches == launches):
        logger.info("MCP 复用工具目录 servers=%s path=%s", ", ".join(servers) or "[]", current)
        return ResearchCatalog(servers, cached, current.resolve())

    updated = []
    # Stage on the same filesystem. Hard links preserve unchanged server files,
    # including their inode and mtime, without writing into the active snapshot.
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp) / "snapshot"
        for subdir in ("tools", "docs", "index"):
            (staging / subdir).mkdir(parents=True)
        (staging / "tools/__init__.py").touch()
        (staging / "servers.json").write_text(json.dumps(launches))
        for name, launch in launches.items():
            index = Path("index") / f"{name}.json"
            module = Path("tools") / f"{name}.py"
            if cached[name] is None:
                if name not in previous_launches:
                    reason = "新增服务"
                elif previous_launches[name] != launch:
                    reason = f"启动配置变更 previous={launch_label(previous_launches[name])}"
                else:
                    reason = "产物缺失或生成格式更新"
                logger.info("MCP 需要发现 server=%s reason=%s launch=%s", name, reason, launch_label(launch))
                started = monotonic()
                try:
                    tools = discover_server(name, launch)
                except Exception as exc:
                    logger.error("MCP 发现失败 server=%s elapsed=%.2fs reason=%s",
                                 name, monotonic() - started, exc)
                    raise
                logger.info("MCP 发现成功，开始生成模块、文档和索引 server=%s tools=%d elapsed=%.2fs",
                            name, len(tools), monotonic() - started)
                docs = render_server(staging, name, tools)
                entry = {"version": GENERATOR_VERSION, "launch": launch, "tools": docs}
                (staging / index).write_text(json.dumps(entry, ensure_ascii=False))
                cached[name] = docs
                updated.append(name)
            else:
                os.link(current / index, staging / index)
                os.link(current / module, staging / module)
                shutil.copytree(current / "docs" / name, staging / "docs" / name, copy_function=os.link)

        previous = current.resolve() if current.is_symlink() else None
        published = root / f"snapshot-{uuid4().hex}"
        staging.rename(published)
        link = Path(temp) / "current"
        link.symlink_to(published.name)
        link.replace(current)
        logger.info("MCP 产物已发布 path=%s updated=%s reused=%s removed=%s", current,
                    updated, [name for name in servers if name not in updated],
                    sorted(previous_launches.keys() - servers.keys()))
        if previous is not None:
            shutil.rmtree(previous)
    return ResearchCatalog(servers, cached, published)
