# Polychromatic is licensed under the GPLv3.
"""
Finds OpenRazer's MCP server, which lets an AI assistant control the devices,
and connects it to the AI programs on this computer.
"""

import json
import os
import shutil
import subprocess
import tempfile

NAME = "openrazer"
COMMAND = "openrazer-mcp"
SERVICE = "openrazer-mcp.service"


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


def get_address(path):
    """
    Returns the settings for programs that use the local address instead of
    starting the server, as they run in a sandbox. Contains its password.
    """
    try:
        done = subprocess.run([path, "--show-address"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=True)
        address = json.loads(done.stdout)
        return {"url": address["url"], "headers": {"Authorization": "Bearer " + address["token"]}}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        raise MCPError("The server has no local address. It may be too old.") from e


def _systemctl(*args):
    try:
        return subprocess.run(["systemctl", "--user", *args, SERVICE], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise MCPError("The service couldn't be changed: {0}".format(type(e).__name__)) from e


def is_address_on():
    """Returns whether the server listens on its local address."""
    try:
        return _systemctl("is-active").returncode == 0
    except MCPError:
        return False


def set_address(on):
    """Turns the local address on or off, also for the next logins."""
    done = _systemctl("enable" if on else "disable", "--now")
    if done.returncode:
        raise MCPError(done.stderr.strip()[-500:] or "The service couldn't be changed.")


def get_config(path):
    """Returns the settings for other programs as text."""
    return json.dumps({"mcpServers": {NAME: {"command": path}}}, indent=2)


def get_address_config(path):
    """Returns the settings for programs that need an address as text."""
    return json.dumps({"mcpServers": {NAME: get_address(path)}}, indent=2)


def _home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def _config(*parts):
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or _home(".config"), *parts)


class Program:
    """An AI program. Nothing but this server's own entry in its settings is used."""
    uses_address = False

    def __init__(self, name, commands, folders=()):
        self.name = name
        self.commands = commands
        self.folders = folders

    def find_command(self):
        for command in self.commands:
            found = shutil.which(command) or shutil.which(_home(".local", "bin", command))
            if found:
                return found
        return None

    def is_installed(self):
        return bool(self.find_command()) or any(os.path.isdir(f) for f in self.folders)

    def get_entry(self):
        raise NotImplementedError

    def get_wanted(self, path):
        raise NotImplementedError

    def get_state(self, path):
        """Returns "connected", "other" for a different copy, or None."""
        entry = self.get_entry()
        if entry is None:
            return None
        try:
            wanted = self.get_wanted(path)
        except MCPError:
            return "other"
        same = isinstance(entry, dict) and all(entry.get(k) == v for k, v in wanted.items()) and not (entry.get("args") and "args" not in wanted)
        return "connected" if same else "other"

    def connect(self, path):
        raise NotImplementedError

    def disconnect(self):
        raise NotImplementedError


class CommandProgram(Program):
    """A program with its own command for changing its MCP servers."""
    def __init__(self, name, command, read, add, remove):
        super().__init__(name, [command])
        self.read = read
        self.add = add
        self.remove = remove

    def get_entry(self):
        try:
            return self.read()[NAME]
        except (OSError, ValueError, KeyError, TypeError, ImportError):
            return None

    def get_wanted(self, path):
        return {"command": path}

    def _run(self, args):
        program = self.find_command()
        if not program:
            raise MCPError("{0} isn't installed.".format(self.name))
        try:
            # The home folder, as a project's folder can have its own servers
            done = subprocess.run([program, "mcp", *args], cwd=_home(), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError) as e:
            raise MCPError("{0} couldn't be started: {1}".format(self.name, type(e).__name__)) from e
        if done.returncode:
            raise MCPError((done.stderr or done.stdout).strip()[-500:] or "{0} gave an error.".format(self.name))

    def connect(self, path):
        if self.get_state(path) == "connected":
            return
        if self.get_entry() is not None:
            self.disconnect()
        self._run([*self.add, NAME, "--", path])
        if self.get_state(path) != "connected":
            raise MCPError("{0} didn't save the server.".format(self.name))

    def disconnect(self):
        self._run([*self.remove, NAME])


class FileProgram(Program):
    """A program with its MCP servers in a JSON file."""
    def __init__(self, name, commands, file, key="mcpServers", folder=None, style="command"):
        super().__init__(name, commands, [folder or os.path.dirname(file)])
        self.file = file
        self.key = key
        self.style = style
        self.uses_address = style == "address"

    def get_wanted(self, path):
        if self.style == "address":
            return get_address(path)
        if self.style == "opencode":
            return {"type": "local", "command": [path]}
        return {"command": path}

    def _read(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                text = f.read()
            data = json.loads(text) if text.strip() else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            # It may have comments, which saving it would remove
            raise MCPError("{0} can't be changed automatically. Copy the configuration and add it there.".format(self.file)) from e
        if not isinstance(data, dict) or not isinstance(data.get(self.key, {}), dict):
            raise MCPError("{0} isn't as expected, so it was left as it is.".format(self.file))
        return data

    def _write(self, data):
        # Replaced in one step, so the settings can't end up half written
        file = os.path.realpath(self.file)
        temporary = None
        try:
            os.makedirs(os.path.dirname(file), exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=os.path.dirname(file), prefix=".openrazer-mcp-")
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            if os.path.exists(file):
                shutil.copymode(file, temporary)
            os.replace(temporary, file)
        except OSError as e:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
            raise MCPError("{0} couldn't be saved: {1}".format(self.file, e.strerror)) from e

    def get_entry(self):
        try:
            return self._read().get(self.key, {}).get(NAME)
        except MCPError:
            return None

    def connect(self, path):
        data = self._read()
        wanted = self.get_wanted(path)
        if self.uses_address:
            set_address(True)
        data.setdefault(self.key, {})[NAME] = wanted
        self._write(data)

    def disconnect(self):
        data = self._read()
        if data.get(self.key, {}).pop(NAME, None) is not None:
            self._write(data)


def _read_claude():
    with open(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or _home(), ".claude.json"), encoding="utf-8") as f:
        return json.load(f)["mcpServers"]


def _read_codex():
    import tomllib
    with open(os.path.join(os.environ.get("CODEX_HOME") or _home(".codex"), "config.toml"), "rb") as f:
        return tomllib.load(f)["mcp_servers"]


def get_programs():
    """Returns the programs that can be connected with one click."""
    flatpak = _home(".var", "app", "ai.lmstudio.lm-studio")
    return [
        CommandProgram("Claude Code", "claude", _read_claude, ["add", "-s", "user"], ["remove", "-s", "user"]),
        FileProgram("Claude Desktop", ["claude-desktop"], _config("Claude", "claude_desktop_config.json")),
        CommandProgram("Codex", "codex", _read_codex, ["add"], ["remove"]),
        FileProgram("LM Studio", ["lm-studio", "lmstudio"], _home(".lmstudio", "mcp.json")),
        FileProgram("LM Studio (Flatpak)", [], os.path.join(flatpak, ".lmstudio", "mcp.json"), folder=flatpak, style="address"),
        FileProgram("Gemini CLI", ["gemini"], _home(".gemini", "settings.json")),
        FileProgram("Cursor", ["cursor"], _home(".cursor", "mcp.json")),
        FileProgram("VS Code", ["code"], _config("Code", "User", "mcp.json"), key="servers"),
        FileProgram("opencode", ["opencode"], _config("opencode", "opencode.json"), key="mcp", style="opencode"),
    ]
