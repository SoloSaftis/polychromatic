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

    def test_claude_settings(self):
        self.assertIsNone(mcpserver.get_claude_entry())
        for text in ("", "[]", "{}", '{"mcpServers": []}', '{"mcpServers": null}', '{"mcpServers": {"openrazer": 5}}', '{"mcpServers": {"other": {"command": "x"}}}'):
            with self.subTest(text):
                self.settings(text)
                self.assertIsNone(mcpserver.get_claude_entry())
        self.settings('{"mcpServers": {"openrazer": {"command": "python3", "args": ["a.py"]}}}')
        self.assertEqual(mcpserver.get_claude_entry(), ["python3", "a.py"])

    def test_connect_and_disconnect(self):
        self.program("claude", CLAUDE)
        self.settings('{"keep": 1, "mcpServers": {"openrazer": {"command": "old"}, "other": {"command": "x"}}}')
        mcpserver.connect_claude(self.server)
        mcpserver.connect_claude(self.server)
        self.assertEqual(mcpserver.get_claude_entry(), [self.server])
        mcpserver.disconnect_claude()
        with open(os.path.join(self.folder, ".claude.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"keep": 1, "mcpServers": {"other": {"command": "x"}}})
        with self.assertRaisesRegex(mcpserver.MCPError, "refused"):
            mcpserver.disconnect_claude()

    def test_without_claude(self):
        self.assertIsNone(mcpserver.find_claude())
        with self.assertRaises(mcpserver.MCPError):
            mcpserver.connect_claude(self.server)

    def test_config_for_other_programs(self):
        self.assertEqual(json.loads(mcpserver.get_config("/a b")), {"mcpServers": {"openrazer": {"command": "/a b"}}})
