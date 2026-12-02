"""Run with CORPCOM_DOCKER_TESTS=1 after building the sandbox image."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

from corpcom import sandbox
from corpcom.api import create_app, get_model
from test_workspace_agent import ScriptedModel
from corpcom.agent.prompt import build_workspace_prompt
from corpcom.agent.tools import create_workspace_tools
from corpcom.mcp_ptc.catalog import generate_function, load_catalog
from corpcom.mcp_ptc import launch_label
from corpcom.workspace import WorkspaceStore


class ProgressTests(unittest.TestCase):
    def test_launch_label_shows_pinned_package_and_omits_other_arguments(self):
        self.assertEqual(launch_label({"command": "uvx", "args": [
            "--from", "demo==1.2.3", "entry", "--token", "secret",
        ]}), "uvx demo==1.2.3")
        self.assertEqual(launch_label({"command": "npx", "args": [
            "-y", "@org/server@1.2.3", "secret",
        ]}), "npx @org/server@1.2.3")
        self.assertEqual(launch_label({"command": "python", "args": ["-c", "secret"]}), "python")


class WrapperTests(unittest.TestCase):
    def test_python_signature_preserves_wire_names_and_omitted_vs_null(self):
        source, doc = generate_function("demo", {
            "name": "read-item", "inputSchema": {
                "type": "object",
                "properties": {"from": {}, "from_": {}, "page-size": {}},
                "required": ["from"], "additionalProperties": False,
            },
        })
        namespace = {"_call": lambda *args: args, "_missing": object()}
        exec(source, namespace)
        self.assertEqual(doc["import"], "from tools.demo import read_item")
        self.assertEqual(namespace["read_item"](from_=None, page_size=4),
                         ("demo", "read-item", {"from": None, "page-size": 4}))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = root / "mcp.json"
        self.directory = (root / "mcp-server").resolve()
        self.servers = {
            name: {"type": "stdio", "command": "uvx", "args": ["--from", f"{name}==1.0", name],
                   "description": name, "domains": ["market"]}
            for name in ("one", "two")
        }
        self.probe = self.enterContext(patch("corpcom.mcp_ptc.catalog.discover_server"))
        self.probe.return_value = [{"name": "quote", "inputSchema": {"type": "object"}}]

    def restart(self):
        self.config.write_text(json.dumps({"mcpServers": self.servers}))
        self.probe.reset_mock()
        return load_catalog(self.config, self.directory)

    def test_restart_upgrade_and_removal(self):
        first = self.restart().directory
        index = first / "index/two.json"
        unchanged = index.stat()
        self.assertEqual(self.restart().directory, first)
        self.probe.assert_not_called()
        self.assertEqual(index.stat().st_mtime_ns, unchanged.st_mtime_ns)

        self.servers["one"]["args"][1] = "one==2.0"
        catalog = self.restart()
        self.probe.assert_called_once_with("one", {
            "command": "uvx", "args": ["--from", "one==2.0", "one"],
        })
        self.assertEqual((catalog.directory / "index/two.json").stat().st_ino, unchanged.st_ino)
        del self.servers["one"]
        catalog = self.restart()
        self.probe.assert_not_called()
        self.assertNotIn("one", catalog.docs)
        for artifact in ("index/one.json", "tools/one.py", "docs/one"):
            self.assertFalse((catalog.directory / artifact).exists())

    def test_required_settings_control_discovery_binding_and_published_artifacts(self):
        tavily = json.loads(Path("mcp.json").read_text())["mcpServers"]["tavily"]
        self.servers["tavily"] = {**tavily, "required_env": ["TAVILY_API_KEY", "SECOND_SETTING"]}
        self.probe.return_value = [{"name": "tavily_search", "inputSchema": {"type": "object"}}]
        with patch.dict(os.environ, TAVILY_API_KEY="fixture-key", SECOND_SETTING=" "):
            disabled = self.restart()
            self.assertEqual(self.probe.call_count, 2)
            original = (disabled.directory / "tools/one.py").stat()
            os.environ["SECOND_SETTING"] = "configured"
            active = self.restart()
            self.assertEqual(self.probe.call_count, 1)
            self.assertIn("web_search", {t.name for t in create_workspace_tools(
                self.directory, "unused", catalog=active)})
            self.assertTrue(all("tavily" not in str(active.domain_entries(domain))
                                for domain in active.domains()))
            for file in active.directory.rglob("*"):
                if file.is_file():
                    self.assertNotIn(b"fixture-key", file.read_bytes())
            self.assertEqual(self.restart().directory, active.directory)
            self.probe.assert_not_called()
            del os.environ["TAVILY_API_KEY"]
            with self.assertLogs("corpcom.mcp_ptc.catalog", "INFO") as logged:
                disabled = self.restart()
            self.probe.assert_not_called()
            self.assertIn("server=tavily 缺少配置=TAVILY_API_KEY", " ".join(logged.output))
            self.assertNotIn("tavily", disabled.servers)
            self.assertNotIn("web_search", {t.name for t in create_workspace_tools(
                self.directory, "unused", catalog=disabled)})
            for path in ("tools/tavily.py", "docs/tavily", "index/tavily.json"):
                self.assertFalse((disabled.directory / path).exists())
            self.assertEqual((disabled.directory / "tools/one.py").stat().st_ino, original.st_ino)

    def test_repair_only_the_server_with_a_missing_artifact(self):
        catalog = self.restart()
        for artifact in ("index/one.json", "tools/one.py", "docs/one/quote.md"):
            with self.subTest(artifact=artifact):
                (catalog.directory / artifact).unlink()
                other = (catalog.directory / "tools/two.py").stat()
                catalog = self.restart()
                self.probe.assert_called_once_with("one", {
                    "command": "uvx", "args": ["--from", "one==1.0", "one"],
                })
                self.assertTrue((catalog.directory / artifact).is_file())
                self.assertEqual((catalog.directory / "tools/two.py").stat().st_ino, other.st_ino)

    def test_display_changes_reuse_snapshot_and_survive_a_failed_update(self):
        before = self.restart().directory
        self.servers["one"].update(description="new description", tool_exposure_mode="detailed")
        catalog = self.restart()
        self.probe.assert_not_called()
        self.assertEqual(catalog.directory, before)
        entry = catalog.domain_entries("market")["servers"][0]
        self.assertEqual(entry["summary"], "new description")
        self.assertEqual(entry["tools"][0]["tool"], "quote")

        for server in self.servers.values():
            server["args"][1] = server["args"][1].replace("1.0", "2.0")
        self.probe.side_effect = [[], RuntimeError("MCP discovery failed for two: invalid version")]
        with self.assertRaisesRegex(RuntimeError, "two: invalid version"):
            self.restart()
        self.assertEqual((self.directory / "current").resolve(), before)
        self.assertEqual(set(self.directory.iterdir()), {
            before, self.directory / "current", self.directory / ".lock",
        })
        self.assertIn("one==1.0", (before / "servers.json").read_text())
        self.assertTrue((before / "docs/one/quote.md").is_file())


SERVER = """from mcp.server.fastmcp import FastMCP
import sys
print("fixture server started", file=sys.stderr, flush=True)
server = FastMCP("acceptance")
seen = []

@server.tool(name="first-value")
def first(value: int) -> int:
    seen.append(value)
    return value * 2

@server.tool()
def finish(value: int) -> int:
    return seen[0] + value
"""

ANALYSIS = """import json
from pathlib import Path
from tools.demo import first_value, finish
value = finish(value=first_value(value=7))
Path("result.json").write_text(json.dumps({"summary": {"value": value}, "outputs": []}))
"""


@unittest.skipUnless(os.getenv("CORPCOM_DOCKER_TESTS") == "1", "requires sandbox image and Docker")
class SandboxMCPTests(unittest.TestCase):
    def test_credentialed_search_and_ptc_then_disable_in_same_workspace(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        with WorkspaceStore(root) as store:
            wid = store.create_workspace("optional search").id
        self.addCleanup(subprocess.run, ["docker", "rm", "-fv", f"corpcom-workspace-{wid}"],
                        capture_output=True, check=True)
        fixture = """import os
from mcp.server.fastmcp import FastMCP
assert os.environ['CORPCOM_TEST_SEARCH_KEY'] == 'fixture-key'
server = FastMCP("test search")
@server.tool()
def tavily_search(query: str) -> str:
    return "Found " + query
server.run()
"""
        config = root / "mcp.json"
        config.write_text(json.dumps({"mcpServers": {"tavily": {
            "type": "stdio", "command": "python", "args": ["-c", fixture],
            "description": "test search", "domains": [], "required_env": ["CORPCOM_TEST_SEARCH_KEY"],
        }}}))
        with patch.dict(os.environ, CORPCOM_TEST_SEARCH_KEY="fixture-key"):
            catalog = load_catalog(config, root / "catalog")
            tools = {t.name: t for t in create_workspace_tools(root, wid, catalog=catalog)}
            query = "company's \"annual report\""
            self.assertEqual(tools["web_search"].invoke({"query": query}), "Found " + query)
            command = (
                "python -c \"import os; from tools.tavily import tavily_search; "
                "assert 'CORPCOM_TEST_SEARCH_KEY' not in os.environ; print(tavily_search(query='PTC'))\""
            )
            result = tools["execute_bash"].invoke({"command": command})
            self.assertEqual(result["exit_code"], 0, result)
            self.assertEqual(result["stdout"].strip(), "Found PTC")
            logs = subprocess.check_output(["docker", "logs", f"corpcom-workspace-{wid}"],
                                           stderr=subprocess.STDOUT, text=True)
            self.assertIn("MCP tools/call 完成 server=tavily tool=tavily_search", logs)
            self.assertNotIn("fixture-key", logs)
            del os.environ["CORPCOM_TEST_SEARCH_KEY"]
            catalog = load_catalog(config, root / "catalog")
            tools = {t.name: t for t in create_workspace_tools(root, wid, catalog=catalog)}
            self.assertNotIn("web_search", tools)
            result = tools["execute_bash"].invoke({"command": "python -c 'import tools.tavily'"})
            self.assertNotEqual(result["exit_code"], 0)
            self.assertIn("ModuleNotFoundError", result["stderr"])

    def test_workspace_timeout_reaps_detached_children_and_preserves_other_call(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        with WorkspaceStore(root) as store:
            wid = store.create_workspace("workspace timeout").id
        self.addCleanup(subprocess.run, ["docker", "rm", "-fv", f"corpcom-workspace-{wid}"],
                        capture_output=True, check=True)
        config = root / "mcp.json"
        config.write_text('{"mcpServers":{}}')
        catalog = load_catalog(config, root / "catalog")
        tools = {t.name: t for t in create_workspace_tools(root, wid, catalog=catalog)}
        workspace = root / "workspaces" / wid
        before = tools["execute_bash"].invoke({"command": "hostname"})["stdout"].strip()
        with ThreadPoolExecutor() as pool, patch.object(sandbox, "MCP_TIMEOUT_SECONDS", 2):
            survivor = pool.submit(tools["execute_bash"].invoke, {"command": "sleep 3 && hostname"})
            timed = tools["execute_python"].invoke({"archive_path": "check/v1", "code": (
                "import os, subprocess, time\nfrom pathlib import Path\n"
                "child = subprocess.Popen(['sleep','30'], start_new_session=True)\n"
                "Path('/workspace/pids').write_text(f'{os.getpid()} {child.pid}')\ntime.sleep(30)"
            )})
            self.assertEqual(timed["status"], "error")
            self.assertIn("sandbox timed out after 2 seconds", timed["error"])
            self.assertEqual(survivor.result()["stdout"].strip(), before)
        pids = (workspace / "pids").read_text().split()
        check = " && ".join(f"test ! -e /proc/{int(pid)}" for pid in pids)
        self.assertEqual(tools["execute_bash"].invoke({"command": check})["exit_code"], 0)

    def test_discover_compose_and_reload_in_real_execute_python(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        image = os.getenv("CORPCOM_TEST_IMAGE", sandbox.IMAGE)
        self.enterContext(patch.object(sandbox, "IMAGE", image))
        with WorkspaceStore(root) as store:
            wid = store.create_workspace("MCP acceptance").id
        self.addCleanup(subprocess.run, ["docker", "rm", "-fv", f"corpcom-workspace-{wid}"],
                        capture_output=True, check=True)
        config = root / "mcp.json"
        changes = ["", "@server.tool()\ndef extra() -> int:\n    return 9\n", ""]
        for generation, change in enumerate(changes):
            with self.subTest(generation=generation):
                directory = root / "catalog"
                config.write_text(json.dumps({"mcpServers": {"demo": {
                    "type": "stdio", "command": "python",
                    "args": ["-c", SERVER + change + "\nserver.run()"],
                    "domains": ["market"], "description": "Arithmetic fixture",
                    "tool_exposure_mode": "detailed" if generation == 1 else "summary",
                }}}))
                catalog = load_catalog(config, directory)
                tools = {t.name: t for t in create_workspace_tools(root, wid, catalog=catalog)}
                prompt = build_workspace_prompt({}, initialize_research=False, catalog=catalog)
                self.assertNotIn("first_value", prompt)
                self.assertNotIn("first_value", tools)
                browse = tools["browse_research_tools"]
                domain = browse.invoke({"domain": "market"})
                self.assertEqual("tools" in domain["servers"][0], generation == 1)
                detail = browse.invoke({"domain": "market", "server": "demo", "tool_name": "first_value"})
                self.assertIn("value", detail["inputSchema"]["required"])
                self.assertEqual(detail["import"], "from tools.demo import first_value")
                doc_path = catalog.directory / "docs/demo/first_value.md"
                self.assertIn(detail["import"], doc_path.read_text())
                if generation == 1:
                    analysis = ANALYSIS + "\nfrom tools.demo import extra\nassert extra() == 9"
                else:
                    analysis = ANALYSIS + "\nfrom tools import demo\nassert not hasattr(demo, 'extra')"
                result = tools["execute_python"].invoke({"code": analysis, "archive_path": "check/v1"})
                self.assertEqual(result, {"status": "ok", "result": {"value": 21}, "artifacts": []})
                logs = subprocess.check_output(
                    ["docker", "logs", f"corpcom-workspace-{wid}"], stderr=subprocess.STDOUT, text=True,
                )
                self.assertIn("MCP 启动服务 server=demo", logs)
                self.assertIn("MCP tools/call 完成 server=demo tool=finish", logs)
                self.assertIn("fixture server started", logs)

        # Start the HTTP app from its configured registration file. Only the
        # model responses and the unrelated Redis event sink are substituted.
        model = ScriptedModel(responses=[
            AIMessage(content="", tool_calls=[{
                "name": "browse_research_tools", "args": {"domain": "market"}, "id": "domain",
            }]),
            AIMessage(content="", tool_calls=[{
                "name": "browse_research_tools",
                "args": {"domain": "market", "server": "demo"}, "id": "server",
            }]),
            AIMessage(content="", tool_calls=[{
                "name": "browse_research_tools",
                "args": {"domain": "market", "server": "demo", "tool_name": "first_value"}, "id": "doc",
            }]),
            AIMessage(content="", tool_calls=[{
                "name": "execute_python", "args": {"code": ANALYSIS, "archive_path": "check/v1"},
                "id": "compose",
            }]),
            AIMessage(content="结果为 21。"),
        ])
        with (
            patch.dict(os.environ, CORPCOM_MCP_CONFIG=str(config), CORPCOM_REDIS_URL="redis://localhost"),
            patch("corpcom.api.Redis.from_url"),
        ):
            app = create_app(root)
            app.dependency_overrides[get_model] = lambda: model
            with TestClient(app) as client:
                base = f"/api/workspaces/{wid}/threads"
                thread = client.post(base, json={"title": "PTC"}).json()
                response = client.post(f"{base}/{thread['id']}/messages", json={"content": "组合调用"})
                self.assertEqual(response.status_code, 201, response.text)
        results = {m.tool_call_id: json.loads(m.content) for m in model.requests[-1]
                   if isinstance(m, ToolMessage)}
        self.assertNotIn("tools", results["domain"]["servers"][0])
        self.assertEqual(results["doc"]["import"], "from tools.demo import first_value")
        self.assertEqual(results["compose"], {"status": "ok", "result": {"value": 21}, "artifacts": []})
