# Polychromatic is licensed under the GPLv3.
"""
Finds OpenRazer's MCP server, which lets an AI assistant control the devices,
and connects it to Claude Code.
"""

import json
import os
import shutil
import subprocess

NAME = "openrazer"
COMMAND = "openrazer-mcp"


class MCPError(Exception):
    """Something to tell the user about."""


def find_server():
    """Returns the path of the server, or None if it isn't installed."""
    return shutil.which(COMMAND)


def inspect_server(path):
    """
    Starts the server, asks what it is and can do, and lets it end.

    Returns: {"version": (str), "tools": [(name, description), ..]}
    """
    questions = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "polychromatic", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    try:
        done = subprocess.run([path], input="".join(json.dumps(q) + "\n" for q in questions),
                              capture_output=True, text=True, timeout=10, check=True)
        answers = {a["id"]: a["result"] for a in map(json.loads, done.stdout.splitlines())}
        return {"version": str(answers[1]["serverInfo"]["version"]),
                "tools": [(str(t["name"]), str(t["description"])) for t in answers[2]["tools"]]}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        raise MCPError("The server didn't answer as expected: {0}".format(type(e).__name__)) from e


def find_claude():
    """Returns the path of Claude Code, or None if it isn't installed."""
    return shutil.which("claude") or shutil.which(os.path.expanduser("~/.local/bin/claude"))


def get_claude_entry():
    """
    Returns the command that Claude Code starts for this server, as a list, or
    None if it isn't connected. Nothing else in its settings is looked at.
    """
    folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~")
    try:
        with open(os.path.join(folder, ".claude.json"), encoding="utf-8") as f:
            entry = json.load(f)["mcpServers"][NAME]
        return [str(entry["command"])] + [str(a) for a in entry.get("args") or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _run_claude(*args):
    claude = find_claude()
    if not claude:
        raise MCPError("Claude Code isn't installed.")
    try:
        # The home folder, as a project's folder can have its own servers
        done = subprocess.run([claude, "mcp", *args], cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise MCPError("Claude Code couldn't be started: {0}".format(type(e).__name__)) from e
    if done.returncode:
        raise MCPError((done.stderr or done.stdout).strip()[-500:] or "Claude Code gave an error.")


def connect_claude(path):
    """Connects the server for all projects, in place of an earlier copy."""
    entry = get_claude_entry()
    if entry == [path]:
        return
    if entry:
        disconnect_claude()
    _run_claude("add", "-s", "user", NAME, "--", path)
    if get_claude_entry() != [path]:
        raise MCPError("Claude Code didn't save the server.")


def disconnect_claude():
    _run_claude("remove", "-s", "user", NAME)


def get_config(path):
    """Returns the settings for other programs as text."""
    return json.dumps({"mcpServers": {NAME: {"command": path}}}, indent=2)
