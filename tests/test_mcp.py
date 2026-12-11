import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from bot_picker import cli


class RoleEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_role_scope_hot_reload_and_write_handoff(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            config = root / "bots.toml"
            source = Path(cli.__file__).with_name("defaults.toml").read_text()
            config.write_text(source)
            binary = root / "agy"
            binary.write_text("#!" + sys.executable + "\nimport json,os,sys\n"
                              "print(json.dumps({'status':'SUCCESS', 'response':"
                              "sys.argv[sys.argv.index('--model')+1] + ' ' + os.getcwd()}))\n")
            binary.chmod(0o755)
            params = StdioServerParameters(
                command=sys.executable, args=["-I", "-m", "bot_picker.cli", "--config",
                                              str(config), "serve", "creator"],
                cwd=str(root), env={"PATH": str(root) + os.pathsep + os.environ["PATH"]})

            async def list_roots(_):
                return types.ListRootsResult(roots=[types.Root(uri=project.as_uri())])

            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer, list_roots_callback=list_roots) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual([t.name for t in tools.tools], ["run_creator"])
                    args = {"task": "probe", "cwd": str(project)}
                    first = await session.call_tool("run_creator", args)
                    self.assertFalse(first.isError, first.content)
                    self.assertEqual(first.structuredContent["text"], f"gemini-4-neon-medium {project}")
                    config.write_text(source.replace("neon-medium", "neon-low"))
                    second = await session.call_tool("run_creator", args)
                    self.assertIn("gemini-4-neon-low", second.structuredContent["text"])
                    denied = await session.call_tool("run_creator", dict(args, cwd=str(root)))
                    self.assertTrue(denied.isError)
                    config.write_text('[bots.creator]\nname="Implementer"\nprovider="codex"\n'
                                      'sandbox="workspace-write"\ninstructions="Implement."\n')
                    result = (await session.call_tool("run_creator", args)).structuredContent
                    self.assertEqual(result["status"], "requires_host_execution")
                    self.assertEqual(result["cwd"], str(project))
                    self.assertEqual(result["argv"][-2:], ["run-write", "creator"])
                    self.assertEqual(result["stdin"]["task"], "probe")
                    binary = root / "codex"
                    binary.write_text("#!" + sys.executable + "\nimport json, pathlib, sys\n"
                                      "assert sys.argv[sys.argv.index('--sandbox')+1]=='workspace-write'\n"
                                      "assert 'probe' in sys.stdin.read()\n"
                                      "pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text('done')\n"
                                      "print(json.dumps({'type':'turn.completed'}))\n")
                    binary.chmod(0o755)
                    writer_result = subprocess.run(result["argv"], cwd=result["cwd"], check=True,
                                                   env=dict(os.environ, PATH=params.env["PATH"]),
                                                   input=json.dumps(result["stdin"]), capture_output=True,
                                                   text=True)
                    self.assertEqual(json.loads(writer_result.stdout)["text"], "done")
