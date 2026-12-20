import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from polychromatic import mcpserver

SERVER = """#!/usr/bin/python3
import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if q.get("id") == 1:
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "x", "version": "9.1"}}}))
    if q.get("id") == 2:
        print(json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "a", "description": "b"}]}}))
"""

CLAUDE = """#!/usr/bin/python3
import json, os, sys
path = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], ".claude.json")
data = json.load(open(path)) if os.path.exists(path) else {}
servers = data.setdefault("mcpServers", {})
args = sys.argv[1:]
if args[:5] == ["mcp", "add", "-s", "user", "openrazer"] and args[5] == "--" and "openrazer" not in servers:
    servers["openrazer"] = {"command": args[6], "args": args[7:]}
elif args == ["mcp", "remove", "-s", "user", "openrazer"] and "openrazer" in servers:
    del servers["openrazer"]
else:
    sys.exit("refused")
json.dump(data, open(path, "w"))
"""


class TestMCPServer(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        env = patch.dict(os.environ, {"PATH": self.folder + ":/usr/bin", "CLAUDE_CONFIG_DIR": self.folder, "HOME": self.folder})
        env.start()
        self.addCleanup(env.stop)
        self.server = self.program("openrazer-mcp", SERVER)

    def program(self, name, text):
        path = os.path.join(self.folder, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, stat.S_IRWXU)
        return path

    def settings(self, text):
        with open(os.path.join(self.folder, ".claude.json"), "w", encoding="utf-8") as f:
            f.write(text)

    def test_server_is_found_and_asked(self):
        self.assertEqual(mcpserver.find_server(), self.server)
        self.assertEqual(mcpserver.inspect_server(self.server), {"version": "9.1", "tools": [("a", "b")]})

    def test_broken_servers(self):
        for text in ("#!/bin/sh\nexit 1\n", "#!/bin/sh\necho nonsense\n", "#!/bin/sh\n", "#!/bin/sh\necho []\n", "#!/no/such/program\n"):
            with self.subTest(text), self.assertRaises(mcpserver.MCPError):
                mcpserver.inspect_server(self.program("broken", text))

    def get(self, name):
        return [p for p in mcpserver.get_programs() if p.name == name][0]

    def read(self, file):
        with open(file, encoding="utf-8") as f:
            return json.load(f)

    def test_claude_settings(self):
        claude = self.get("Claude Code")
        self.assertIsNone(claude.get_state(self.server))
        for text in ("", "[]", "{}", '{"mcpServers": []}', '{"mcpServers": null}', '{"mcpServers": {"other": {"command": "x"}}}'):
            with self.subTest(text):
                self.settings(text)
                self.assertIsNone(claude.get_state(self.server))
        for entry in ("5", '{"command": "old"}', json.dumps({"command": self.server, "args": ["x"]})):
            with self.subTest(entry):
                self.settings('{"mcpServers": {"openrazer": %s}}' % entry)
                self.assertEqual(claude.get_state(self.server), "other")

    def test_connect_and_disconnect_with_command(self):
        self.program("claude", CLAUDE)
        self.settings('{"keep": 1, "mcpServers": {"openrazer": {"command": "old"}, "other": {"command": "x"}}}')
        claude = self.get("Claude Code")
        claude.connect(self.server)
        claude.connect(self.server)
        self.assertEqual(claude.get_state(self.server), "connected")
        claude.disconnect()
        self.assertEqual(self.read(os.path.join(self.folder, ".claude.json")), {"keep": 1, "mcpServers": {"other": {"command": "x"}}})
        with self.assertRaisesRegex(mcpserver.MCPError, "refused"):
            claude.disconnect()

    def test_missing_program(self):
        with patch.object(mcpserver.shutil, "which", return_value=None):
            for program in mcpserver.get_programs():
                self.assertFalse(program.is_installed(), program.name)
            with self.assertRaises(mcpserver.MCPError):
                self.get("Claude Code").connect(self.server)

    def test_programs_with_a_file(self):
        for program in mcpserver.get_programs():
            if not isinstance(program, mcpserver.FileProgram):
                continue
            with self.subTest(program.name), patch.object(mcpserver, "set_address") as set_address, \
                    patch.object(mcpserver, "get_address", return_value={"url": "u", "headers": {"Authorization": "Bearer t"}}):
                self.assertTrue(program.file.startswith(self.folder))
                program.connect(self.server)
                self.assertEqual(os.stat(program.file).st_mode & 0o777, 0o600)
                self.assertEqual(program.get_state(self.server), "connected")
                self.assertEqual(set_address.called, program.uses_address)
                program.disconnect()
                self.assertIsNone(program.get_state(self.server))
                before = {"a": "\u00e6", program.key: {"other": {"x": 1}, "openrazer": {"command": "old"}}}
                with open(program.file, "w", encoding="utf-8") as f:
                    json.dump(before, f)
                os.chmod(program.file, 0o640)
                self.assertEqual(program.get_state(self.server), "other")
                program.connect(self.server)
                self.assertEqual(program.get_state(self.server), "connected")
                program.disconnect()
                del before[program.key]["openrazer"]
                self.assertEqual(self.read(program.file), before)
                self.assertEqual(os.stat(program.file).st_mode & 0o777, 0o640)
                self.assertEqual(os.listdir(os.path.dirname(program.file)).count(os.path.basename(program.file)), 1)
                self.assertFalse([n for n in os.listdir(os.path.dirname(program.file)) if n.startswith(".openrazer-mcp-")])

    def test_files_that_cannot_be_changed_stay_as_they_are(self):
        program = self.get("Cursor")
        os.makedirs(os.path.dirname(program.file))
        for text in ('{"a": 1} // comment', "[]", '{"mcpServers": []}'):
            with self.subTest(text):
                with open(program.file, "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertIsNone(program.get_state(self.server))
                with self.assertRaises(mcpserver.MCPError):
                    program.connect(self.server)
                with open(program.file, encoding="utf-8") as f:
                    self.assertEqual(f.read(), text)

    def test_linked_settings_stay_linked(self):
        program = self.get("Cursor")
        os.makedirs(os.path.dirname(program.file))
        real = os.path.join(self.folder, "real.json")
        os.symlink(real, program.file)
        program.connect(self.server)
        self.assertTrue(os.path.islink(program.file))
        self.assertIn("openrazer", self.read(real)["mcpServers"])

    def test_address(self):
        new = self.program("new", '#!/bin/sh\necho \'{"url": "http://127.0.0.1:1/mcp", "token": "t"}\'\n')
        self.assertEqual(json.loads(mcpserver.get_address_config(new))["mcpServers"]["openrazer"],
                         {"url": "http://127.0.0.1:1/mcp", "headers": {"Authorization": "Bearer t"}})
        with self.assertRaises(mcpserver.MCPError):
            mcpserver.get_address(self.server)

    def test_config_for_other_programs(self):
        self.assertEqual(json.loads(mcpserver.get_config("/a b")), {"mcpServers": {"openrazer": {"command": "/a b"}}})
