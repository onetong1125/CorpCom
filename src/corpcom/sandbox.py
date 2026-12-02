"""Run research programs in local Docker sandboxes."""

import argparse
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import subprocess
import uuid
from threading import Lock

_workspace_locks: dict[str, Lock] = {}
_workspace_locks_guard = Lock()

IMAGE = "corpcom-sandbox:local"
MCP_TIMEOUT_SECONDS = 180


def sandbox_user() -> str:
    return f"{os.getuid()}:{os.getgid()}"


@contextmanager
def _credential_session(container: str, directory: Path | None):
    """Only the MCP worker receives credentials. Workspace scripts get a socket name."""
    launches = json.loads((directory / "servers.json").read_text()) if directory else {}
    names = {name for launch in launches.values() for name in launch.get("required_env", [])}
    if not names:
        yield []
        return
    address = f"corpcom-mcp-{uuid.uuid4().hex}"
    worker_uid = 65534 if os.getuid() != 65534 else 65533
    command = [
        "docker", "exec", "-i", "--user", f"{worker_uid}:{worker_uid}",
        "--workdir", "/opt/corpcom", *[flag for name in sorted(names) for flag in ("--env", name)],
        "--env", "CORPCOM_MCP_LOG=", container, "python", "/opt/corpcom/sandbox_python.py",
        str(MCP_TIMEOUT_SECONDS + 5), "-P", "-m", "corpcom.mcp_ptc.worker", address,
    ]
    # The worker UID cannot open PID 1's log fd. The workspace UID can.
    log_command = ["docker", "exec", "-i", container, "sh", "-c", "exec cat >/proc/1/fd/2"]
    with (
        subprocess.Popen(log_command, stdin=subprocess.PIPE) as log_sink,
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=log_sink.stdin, text=True) as worker,
    ):
        if worker.stdout.readline() != "ready\n":
            raise RuntimeError(f"Credentialed MCP worker failed to start. See docker logs {container}")
        yield ["--env", f"CORPCOM_MCP_SOCKET={address}"]


def run_python(
    code: str,
    *,
    runs_root: Path | None = None,
    task_dir: Path | None = None,
    mcp_directory: Path | None = None) -> dict:
    base_dir = Path.cwd() / "runs" if runs_root is None else runs_root
    run_dir = base_dir.resolve() / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    (run_dir / "analysis.py").write_text(code)

    work_dir = run_dir if task_dir is None else task_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    container_name = f"corpcom-{run_dir.name}"

    command = [
        "docker", "run", "--rm",
        "--name", container_name,
        "--network", "bridge",
        "--memory", "1g",
        "--cpus", "1",
        "--pids-limit", "64",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,size=64m",
        "--user", sandbox_user(),
        "--mount", f"type=bind,src={run_dir},dst=/execution",
        "--mount", f"type=bind,src={work_dir},dst=/workspace",
        "--workdir", "/workspace",
    ]
    timeout = 90
    if mcp_directory is not None:
        timeout = MCP_TIMEOUT_SECONDS
        command.extend([
            "--volume", "/var/mcp-home",
            "--mount", f"type=bind,src={mcp_directory.resolve()},dst=/opt/corpcom-mcp,readonly",
            "--env", "PYTHONPATH=/opt/corpcom:/opt/corpcom-mcp",
        ])
    command.extend([IMAGE, "python", "/execution/analysis.py"])
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True, text=True, timeout=10, check=True,
        )
        return {"status": "error", "error": f"sandbox timed out after {timeout} seconds", "run_dir": str(run_dir)}

    return _python_result(completed, run_dir)


def _python_result(completed: subprocess.CompletedProcess, run_dir: Path) -> dict:
    if completed.returncode:
        return {
            "status": "error",
            "exit_code": completed.returncode,
            "error": completed.stderr[-4000:],
            "run_dir": str(run_dir),
        }

    if run_dir.resolve() != run_dir:
        return {"status": "error", "error": "run directory was redirected", "run_dir": str(run_dir)}
    result_file = run_dir / "result.json"
    if result_file.is_symlink():
        return {"status": "error", "error": "result.json must be a regular file", "run_dir": str(run_dir)}
    if not result_file.is_file():
        return {"status": "error", "error": "sandbox did not create result.json", "run_dir": str(run_dir)}
    if result_file.stat().st_size > 16384:
        return {"status": "error", "error": "result.json exceeds 16 KiB", "run_dir": str(run_dir)}

    try:
        result = json.loads(result_file.read_text())
    except json.JSONDecodeError as exc:
        return {"status": "error", "error": f"invalid result.json: {exc}", "run_dir": str(run_dir)}
    return {"status": "ok", "result": result, "run_dir": str(run_dir)}


def run_workspace_python(
    code: str, *, workspace_id: str, workspace_dir: Path, mcp_directory: Path | None = None,
) -> dict:
    runs = workspace_dir.resolve() / ".runs"
    if runs.is_symlink():
        raise ValueError("Workspace .runs must be a directory inside the workspace")
    run_dir = runs / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    (run_dir / "analysis.py").write_text(code)
    timeout = MCP_TIMEOUT_SECONDS if mcp_directory is not None else 90
    logging.getLogger(__name__).info("Workspace 执行 Python workspace=%s execution=%s container=corpcom-workspace-%s",
                                     workspace_id, run_dir.name, workspace_id)
    completed = _workspace_exec(
        workspace_id, workspace_dir, mcp_directory, f"/workspace/.runs/{run_dir.name}",
        ["env", f"CORPCOM_EXECUTION_ID={run_dir.name}", "python", "/opt/corpcom/sandbox_python.py", str(timeout)], timeout,
    )
    return _python_result(completed, run_dir)


def _workspace_exec(
    workspace_id: str, workspace_dir: Path, mcp_directory: Path | None,
    workdir: str, argv: list[str], timeout: int,
) -> subprocess.CompletedProcess:
    container = ensure_workspace_container(workspace_id, workspace_dir, mcp_directory)
    with _credential_session(container, mcp_directory) as flags:
        return subprocess.run(
            ["docker", "exec", *flags, "--workdir", workdir, container, *argv],
            capture_output=True, text=True, timeout=timeout + 12,
        )


def search_web(query: str, *, workspace_id: str, workspace_dir: Path, mcp_directory: Path) -> str:
    """Invoke the discovered Tavily wrapper without creating analysis artifacts."""
    script = (
        "import json, sys; from tools.tavily import tavily_search; "
        "print(json.dumps(tavily_search(query=sys.argv[1]), ensure_ascii=False))"
    )
    completed = _workspace_exec(
        workspace_id, workspace_dir, mcp_directory, "/opt/corpcom",
        ["timeout", "--signal=KILL", f"{MCP_TIMEOUT_SECONDS}s", "python", "-P", "-c", script, query],
        MCP_TIMEOUT_SECONDS,
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr[-4000:] or f"Tavily exited with status {completed.returncode}")
    result = json.loads(completed.stdout)
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def run_bash(
    command: str, *, workspace_id: str, workspace_dir: Path, timeout_seconds: int = 90,
    mcp_directory: Path | None = None,
) -> dict:
    """Run a shell command in the workspace's shared container."""
    completed = _workspace_exec(
        workspace_id, workspace_dir, mcp_directory, "/workspace",
        ["timeout", "--signal=KILL", f"{timeout_seconds}s", "bash", "-c", command],
        timeout_seconds,
    )
    return {
        "exit_code": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }

def create_workspace_container(
    workspace_id: str,
    workspace_dir: Path,
    catalog_root: Path | None,
    layout: str,
) -> str:
    """Start a persistent container backed by the workspace directory."""
    container_name = f"corpcom-workspace-{workspace_id}"
    command = [
        "docker", "run", "--init", "-d",
        "--name", container_name,
        "--network", "bridge",
        "--memory", "1g",
        "--cpus", "1",
        "--pids-limit", "64",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,size=64m",
        "--user", sandbox_user(),
        "--mount", f"type=bind,src={workspace_dir.resolve()},dst=/workspace",
        "--workdir", "/workspace",
        "--label", f"corpcom.workspace-layout={layout}",
    ]
    if catalog_root is not None:
        command.extend([
            "--volume", "/var/mcp-home",
            "--mount", f"type=bind,src={catalog_root},dst=/opt/corpcom-mcp,readonly",
            "--env", "PYTHONPATH=/opt/corpcom:/opt/corpcom-mcp/current",
            "--env", "CORPCOM_MCP_ROOT=/opt/corpcom-mcp/current",
        ])
    command.extend([IMAGE, "sleep", "infinity"])

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return completed.stdout.strip()

def ensure_workspace_container(
    workspace_id: str,
    workspace_dir: Path,
    mcp_directory: Path | None = None,
) -> str:
    """Return a running container for the workspace, creating it if needed."""
    with _workspace_locks_guard:
        if workspace_id not in _workspace_locks:
            _workspace_locks[workspace_id] = Lock()
        workspace_lock = _workspace_locks[workspace_id]

    with workspace_lock:
        container_name = f"corpcom-workspace-{workspace_id}"
        # Bind the stable parent: catalog publication switches its current symlink.
        catalog_root = mcp_directory.parent.resolve() if mcp_directory is not None else None
        layout = f"shared-v2:{workspace_dir.resolve()}:{catalog_root or ''}"

        completed = subprocess.run(
            [
                "docker", "container", "ls",
                "-a",
                "--no-trunc",
                "--filter", f"name=^/{container_name}$",
                "--format", '{{.ID}}\t{{.State}}\t{{.Label "corpcom.workspace-layout"}}',
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )

        output = completed.stdout.rstrip("\n")
        if not output:
            return create_workspace_container(workspace_id, workspace_dir, catalog_root, layout)

        container_id, state, existing_layout = output.split("\t")
        if existing_layout != layout:
            # Pre-migration containers lack the shared Python runtime or MCP mounts.
            subprocess.run(["docker", "rm", "-fv", container_id], check=True, capture_output=True, timeout=30)
            return create_workspace_container(workspace_id, workspace_dir, catalog_root, layout)
        if state == "running":
            return container_id
        if state in ("created", "exited"):
            subprocess.run(
                ["docker", "start", container_id],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            return container_id
        raise RuntimeError(
            f"Cannot reuse container {container_id}: state={state}"
        )



def main() -> None:
    parser = argparse.ArgumentParser(description="Run a fixed Python script in the Docker sandbox")
    parser.add_argument("script", type=Path)
    args = parser.parse_args()
    print(json.dumps(run_python(args.script.read_text()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
