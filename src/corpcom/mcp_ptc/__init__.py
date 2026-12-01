"""Registration details shared by the backend and the sandbox client."""

import os
import re


def launch_label(config):
    """Describe a pinned package without printing server arguments or inline code."""
    command = os.path.basename(config["command"])
    args = config["args"]
    if command == "uvx" and args[:1] == ["--from"] and len(args) >= 2:
        package = args[1]
        pattern = r"[\w.-]+(?:\[[\w.,-]+\])?==[\w.+!-]+"
    elif command == "npx" and args[:1] == ["-y"] and len(args) >= 2:
        package = args[1]
        pattern = r"(?:@[\w.-]+/)?[\w.-]+@[\w.+-]+"
    else:
        return command
    return f"{command} {package}" if re.fullmatch(pattern, package) else command
