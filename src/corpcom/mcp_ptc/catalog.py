"""Discover stdio servers inside Docker and publish a per-startup Python tool package."""

import json
import keyword
import re
import subprocess
from uuid import uuid4
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from corpcom import sandbox
from corpcom.function_catalog import FUNCTIONS, list_function_summaries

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
    domains: list[Literal["market", "fundamentals", "disclosures"]] = Field(min_length=1)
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


def load_catalog(config_path: Path, directory: Path) -> ResearchCatalog:
    """Build into a fresh, private directory before publishing it to an agent."""
    servers = Registration.model_validate_json(config_path.read_bytes()).mcpServers
    for name in servers:
        if python_name(name) != name:
            raise ValueError(f"Use a Python module identifier for server {name!r}")
    transport = {name: config.model_dump(include={"command", "args"})
                 for name, config in servers.items()}
    config_json = json.dumps(transport)
    probe = (
        "import asyncio, json, sys; from corpcom.mcp_ptc.client import discover; "
        "json.dump(asyncio.run(discover(json.load(sys.stdin))), sys.stdout)"
    )
    container = f"corpcom-discover-{uuid4().hex}"
    command = [
         "docker", "run", "--rm", "--name", container, "-i", "--read-only", "--tmpfs", "/tmp",
         "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
         "--memory", "1g", "--pids-limit", "64", "--user", sandbox.sandbox_user(),
         sandbox.IMAGE, "python", "-c", probe,
    ]
    try:
        response = subprocess.run(command, input=config_json, text=True, capture_output=True, timeout=90)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10, check=True)
        raise
    if response.returncode:
        raise RuntimeError(f"MCP discovery failed: {response.stderr[-4000:]}")
    discovered = json.loads(response.stdout)
    package = directory / "tools"
    package.mkdir()
    (package / "__init__.py").touch()
    (directory / "servers.json").write_text(config_json)
    docs = {}
    for server, tools in discovered.items():
        docs[server] = {}
        doc_dir = directory / "docs" / server
        doc_dir.mkdir(parents=True)
        module = ["from corpcom.mcp_ptc.client import call as _call\n_missing = object()\n"]
        for tool in tools:
            name = python_name(tool["name"])
            if name in docs[server]:
                raise ValueError(f"Duplicate generated name: {server}.{name}")
            source, doc = generate_function(server, tool)
            module.append(source)
            docs[server][name] = doc
            (doc_dir / f"{name}.md").write_text(
                f"# {server}.{name}\n\n{doc['description']}\n\n"
                f"```python\n{doc['import']}\n```\n\nSignature: `{doc['signature']}`\n\n"
                + json.dumps({k: v for k, v in doc.items() if k.endswith("Schema")},
                             ensure_ascii=False, indent=2) + "\n"
            )
        (package / f"{server}.py").write_text("\n".join(module))
    return ResearchCatalog(servers, docs, directory)
