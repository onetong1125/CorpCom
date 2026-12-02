"""Run inside Linux Docker. Own the processes created by one Python tool call."""

import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys


def main():
    # MCP stdio servers can start new sessions. Adopt their orphaned children
    # so cleanup stays within this execution even when a process leaves its group.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")

    child = subprocess.Popen([sys.executable, *(sys.argv[2:] or ["analysis.py"])])
    try:
        return child.wait(timeout=int(sys.argv[1]))
    except subprocess.TimeoutExpired:
        print(f"sandbox timed out after {sys.argv[1]} seconds", file=sys.stderr, flush=True)
        return 124
    finally:
        children = Path("/proc/thread-self/children")
        while pids := children.read_text().split():
            for pid in pids:
                os.kill(int(pid), signal.SIGKILL)
            # Reap direct children; their children are now adopted by us.
            for pid in pids:
                os.waitpid(int(pid), 0)


if __name__ == "__main__":
    status = main()
    sys.exit(status if status >= 0 else 128 - status)
