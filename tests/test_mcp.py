import asyncio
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

    async def test_squad_with_writer_hands_entire_run_to_host(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = root / "bots.toml"
            config.write_text(Path(cli.__file__).with_name("defaults.toml").read_text()
                              .replace('sandbox = "read-only"', 'sandbox = "workspace-write"')
                              .replace('members = ["creator", "researcher", "coder", "tasker"]',
                                       'leader="tasker"\nmembers=["creator","researcher","coder"]'))
            params = StdioServerParameters(command=sys.executable,
                args=["-I", "-m", "bot_picker.cli", "--config", str(config), "serve", "studio"],
                cwd=str(root))
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                response = await session.call_tool("run_studio", {"task": "review", "cwd": str(root)})
                result = response.structuredContent
                self.assertEqual(result["status"], "requires_host_execution")
                self.assertEqual(result["argv"][-2:], ["run-squad", "studio"])
                self.assertEqual(result["stdin"]["task"], "review")
                config.write_text('[bots.lead]\nname="Lead"\nprovider="codex"\ninstructions="Lead."\n'
                                  '[bots.writer]\nname="Writer"\nprovider="codex"\ninstructions="Write."\n'
                                  'sandbox="workspace-write"\n[squads.studio]\nname="Studio"\n'
                                  'leader="lead"\nmembers=["writer"]\n')
                binary = root / "codex"
                binary.write_text("#!" + sys.executable + """
import json, pathlib, sys
args = sys.argv
prompt = sys.stdin.read()
if '--output-schema' in args:
    assert args[args.index('--sandbox')+1] == 'read-only'
    brief = json.loads(prompt.split('Context from the current conversation:\\n', 1)[1])
    choice = ({'action':'finish','text':'delivered'} if brief['reports'] else
              {'action':'delegate','member':'writer','task':'write'})
    text = json.dumps(choice)
else:
    assert args[args.index('--sandbox')+1] == 'workspace-write'
    pathlib.Path('delivery.txt').write_text('ok')
    text = 'done'
pathlib.Path(args[args.index('-o')+1]).write_text(text)
print(json.dumps({'type':'turn.completed'}))
""")
                binary.chmod(0o755)
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"])
                proc = await asyncio.create_subprocess_exec(*result["argv"], cwd=result["cwd"],
                    env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
                stdout, _ = await proc.communicate(json.dumps(result["stdin"]).encode())
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(json.loads(stdout)["text"], "delivered")
                self.assertEqual((root / "delivery.txt").read_text(), "ok")

    async def test_host_is_leader_and_only_selected_members_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = root / "bots.toml"
            config.write_text(Path(cli.__file__).with_name("defaults.toml").read_text()
                              .replace("max_handoffs = 3", "max_handoffs = 2")
                              .replace('sandbox = "read-only"', 'sandbox = "workspace-write"'))
            worker = root / "agy"
            worker.write_text("#!" + sys.executable + "\nimport json,sys\n"
                              "print(json.dumps({'status':'SUCCESS','response':sys.argv[-1]}))\n")
            worker.chmod(0o755)
            params = StdioServerParameters(command=sys.executable, args=["-I", "-m", "bot_picker.cli",
                "--config", str(config), "serve", "studio"], cwd=str(root), env={"PATH": str(root)})
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                root_request = {"cwd": str(root), "task": "original task", "context": "user context"}
                started = (await session.call_tool("run_studio", root_request)).structuredContent
                self.assertEqual(started["status"], "host_leads")
                self.assertIn("tasker", started["roster"])
                assignment = {"run_id": started["run_id"], "task": "draft", "context": "prior work"}
                rejected = await session.call_tool("assign_studio", dict(assignment, member="studio"))
                self.assertTrue(rejected.isError)
                answer = (await session.call_tool("assign_studio",
                                                  dict(assignment, member="creator"))).structuredContent
                self.assertEqual(answer["bot"], "creator")
                self.assertEqual(answer["remaining_handoffs"], 1)
                for expected in ["original task", "user context", "prior work", "draft"]:
                    self.assertIn(expected, answer["text"])
                writer = (await session.call_tool("assign_studio",
                                                  dict(assignment, member="coder"))).structuredContent
                self.assertEqual(writer["status"], "requires_host_execution")
                self.assertEqual(writer["argv"][-2:], ["run-write", "coder"])
                exhausted = await session.call_tool("assign_studio", dict(assignment, member="creator"))
                self.assertTrue(exhausted.isError)
