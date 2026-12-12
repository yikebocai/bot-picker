import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from bot_picker import cli


class RoleEndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("BOT_PICKER_CHILD", None)

    async def test_host_signals_return_interrupted_and_reap_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "bots.toml"
            config.write_text('[bots.writer]\nname="Writer"\nprovider="codex"\ninstructions="Write."\n')
            binary = root / "codex"
            binary.write_text("#!" + sys.executable + """
import os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, lambda *_: Path("terminating").touch())
Path("child").write_text(str(os.getpid()))
time.sleep(10)
""")
            binary.chmod(0o700)
            host = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-m", "bot_picker.cli", "--config", str(config), "run-write", "writer",
                cwd=root, env=dict(os.environ, PATH=folder, XDG_STATE_HOME=folder),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            io = asyncio.create_task(host.communicate(b'{"task":"probe"}'))
            try:
                async with asyncio.timeout(5):
                    for filename, sig in (("child", signal.SIGTERM), ("terminating", signal.SIGINT)):
                        while not (root / filename).exists():
                            if io.done():
                                self.fail(f"Host exited early: {io.result()}")
                            await asyncio.sleep(.005)
                        host.send_signal(sig)
                    out, err = await io
                self.assertNotEqual(host.returncode, 0)
                self.assertNotIn(b"Traceback", err)
                self.assertEqual(json.loads(out)["status"], "interrupted")
                with self.assertRaises(ProcessLookupError):
                    os.killpg(int((root / "child").read_text()), 0)
            finally:
                if host.returncode is None:
                    host.kill()
                    await host.wait()
                if (root / "child").exists():
                    try:
                        os.killpg(int((root / "child").read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    async def test_solo_and_squad_use_the_members_current_instructions(self):
        from contextlib import AsyncExitStack

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = root / "bots.toml"
            initial = "Cite the affected file."
            updated = "Group findings by module."
            source = ('[bots.inspector]\nname="Inspector"\nprovider="codex"\n'
                      f'instructions="{initial}"\n[squads.pair]\nname="Pair"\n'
                      'members=["inspector"]\ninstructions="""Check the submitted changes.\n'
                      '## @inspector\nUse the team template.\n## Delivery\nLeader only."""\n')
            config.write_text(source)
            binary = root / "codex"
            binary.write_text("#!" + sys.executable + "\nimport json, pathlib, sys\n"
                              "pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(sys.stdin.read())\n"
                              "print(json.dumps({'type':'turn.completed'}))\n")
            binary.chmod(0o755)
            async with AsyncExitStack() as stack:
                clients = {}
                for key in ("inspector", "pair"):
                    params = StdioServerParameters(command=sys.executable, cwd=str(root),
                        args=["-I", "-m", "bot_picker.cli", "--config", str(config), "serve", key],
                        env={"PATH": str(root), "XDG_STATE_HOME": str(root)})
                    reader, writer = await stack.enter_async_context(stdio_client(params))
                    clients[key] = await stack.enter_async_context(ClientSession(reader, writer))
                    await clients[key].initialize()

                task = {"cwd": str(root), "task": "Inspect the change"}
                started = (await clients["pair"].call_tool("run_pair", task)).structuredContent
                self.assertEqual(started["roster"]["inspector"]["role"], initial)
                self.assertIn("Check the submitted changes.", started["instructions"])
                self.assertIn("Use the team template.", started["instructions"])
                config.write_text(source.replace(initial, updated).replace("team template", "new template"))
                solo = await clients["inspector"].call_tool("run_inspector", task)
                handoff_context = "Verify compatibility with the previous version."
                member = await clients["pair"].call_tool("assign_pair", {
                    "run_id": started["run_id"], "revision": started["revision"],
                    "member": "inspector", "task": task["task"], "context": handoff_context})
                for reply, assigned in ((solo, False), (member, True)):
                    self.assertFalse(reply.isError, reply.content)
                    handoff = reply.structuredContent
                    self.assertEqual(handoff["status"], "requires_host_execution")
                    output = subprocess.run(handoff["argv"], cwd=handoff["cwd"],
                                            env=dict(os.environ, **params.env),
                                            input=json.dumps(handoff["stdin"]), capture_output=True,
                                            text=True, check=True)
                    prompt = json.loads(output.stdout)["text"]
                    self.assertIn(updated, prompt)
                    self.assertNotIn(initial, prompt)
                    self.assertIn(task["task"], prompt)
                    self.assertNotIn(started["instructions"], prompt)
                    self.assertNotIn("Leader only.", prompt)
                    self.assertNotIn("Check the submitted changes.", prompt)
                    self.assertEqual(handoff_context in prompt, assigned)
                    self.assertNotIn("Use the team template.", prompt)
                    self.assertEqual(prompt.count("Use the new template."), int(assigned))

    async def test_role_scope_hot_reload_and_write_handoff(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            config = root / "bots.toml"
            cli.seed_instructions(config)
            source = Path(cli.__file__).with_name("defaults.toml").read_text().replace(
                "[bots.creator]", '[bots.creator]\nsandbox="read-only"')
            config.write_text(source)
            binary = root / "agy"
            binary.write_text("#!" + sys.executable + "\nimport json,os,sys\n"
                              "print(json.dumps({'status':'SUCCESS', 'response':"
                              "sys.argv[sys.argv.index('--model')+1] + ' ' + os.getcwd()}))\n")
            binary.chmod(0o755)
            params = StdioServerParameters(
                command=sys.executable, args=["-I", "-m", "bot_picker.cli", "--config",
                                              str(config), "serve", "creator"],
                cwd=str(root), env={"PATH": str(root) + os.pathsep + os.environ["PATH"],
                                    "XDG_STATE_HOME": str(root)})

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
                                                   env=dict(os.environ, **params.env),
                                                   input=json.dumps(result["stdin"]), capture_output=True,
                                                   text=True)
                    self.assertEqual(json.loads(writer_result.stdout)["text"], "done")

    async def test_host_is_leader_and_only_selected_members_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = root / "bots.toml"
            cli.seed_instructions(config)
            config.write_text(Path(cli.__file__).with_name("defaults.toml").read_text()
                              .replace('[squads.studio]', '[squads.studio]\nleader="reviewer"')
                              .replace("max_handoffs = 3", "max_handoffs = 2")
                              .replace('[bots.creator]', '[bots.creator]\nsandbox="read-only"'))
            worker = root / "agy"
            worker.write_text("#!" + sys.executable + "\nimport json,sys\n"
                              "prompt = json.load(sys.stdin)['message']['content']\n"
                              "print(json.dumps({'event':'result','result':{'status':'SUCCESS','response':prompt}}))\n")
            worker.chmod(0o755)
            params = StdioServerParameters(command=sys.executable, args=["-I", "-m", "bot_picker.cli",
                "--config", str(config), "serve", "studio"], cwd=str(root), env={"PATH": str(root), "XDG_STATE_HOME": str(root)})
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                root_request = {"cwd": str(root), "task": "original task", "context": "user context"}
                started = (await session.call_tool("run_studio", root_request)).structuredContent
                self.assertEqual(started["status"], "host_leads")
                self.assertIn("tasker", started["roster"])
                self.assertNotIn("reviewer", started["roster"])
                self.assertEqual(started["leader"], "current Codex session")
                assign_tool = next(t for t in (await session.list_tools()).tools if t.name == "assign_studio")
                self.assertIn("revision", assign_tool.inputSchema["required"])
                assignment = {"run_id": started["run_id"], "task": "draft", "context": "prior work"}
                for extra in ({}, {"revision": None}, {"revision": 1}):
                    invalid = await session.call_tool("assign_studio", dict(assignment, member="creator", **extra))
                    self.assertTrue(invalid.isError)
                assignment["revision"] = started["revision"]
                rejected = await session.call_tool("assign_studio", dict(assignment, member="studio"))
                self.assertTrue(rejected.isError)
                answer = (await session.call_tool("assign_studio",
                                                  dict(assignment, member="creator"))).structuredContent
                self.assertEqual(answer["bot"], "creator")
                self.assertEqual(answer["remaining_handoffs"], 1)
                for expected in ["original task", "user context", "prior work", "draft"]:
                    self.assertIn(expected, answer["text"])
                repeated = (await session.call_tool("assign_studio", dict(assignment, member="creator"))).structuredContent
                self.assertEqual((repeated["revision"], repeated["completed_handoffs"]), (1, 1))
                assignment["revision"] = answer["revision"]
                writer = (await session.call_tool("assign_studio",
                                                  dict(assignment, member="coder"))).structuredContent
                self.assertEqual(writer["status"], "requires_host_execution")
                self.assertEqual(writer["argv"][-2:], ["run-write", "coder"])
                replay = await session.call_tool("assign_studio", dict(assignment, member="coder"))
                self.assertEqual(replay.structuredContent, writer)
                mismatch = await session.call_tool("assign_studio", dict(assignment, member="coder", context="changed"))
                self.assertTrue(mismatch.isError)
                stale = await session.call_tool("cancel_pending_studio", dict(
                    cwd=str(root), run_id=started["run_id"], revision=assignment["revision"], reason="retry"))
                self.assertTrue(stale.isError)
                assignment["revision"] = writer["revision"]
                exhausted = await session.call_tool("assign_studio", dict(assignment, member="creator"))
                self.assertTrue(exhausted.isError)
                fake_codex = root / "codex"
                fake_codex.write_text("#!" + sys.executable + """
import json, pathlib, sys
assert '--dangerously-bypass-approvals-and-sandbox' in sys.argv
assert sys.argv[sys.argv.index('--model') + 1] == 'gpt-6.3-astra'
assert 'model_reasoning_effort="high"' in sys.argv
assert 'prior work' in sys.stdin.read()
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text('host deliverable')
print(json.dumps({'type':'turn.completed'}))
""")
                fake_codex.chmod(0o700)
                kwargs = dict(cwd=writer["cwd"], env=dict(os.environ, **params.env),
                              input=json.dumps(writer["stdin"]), capture_output=True, text=True)
                result = subprocess.run(writer["argv"], check=True, **kwargs)
                self.assertEqual(json.loads(result.stdout)["remaining_handoffs"], 0)
                replay = subprocess.run(writer["argv"], **kwargs)
                self.assertNotEqual(replay.returncode, 0)
                saved = (await session.call_tool("status_studio", dict(
                    cwd=str(root), run_id=started["run_id"], details=True))).structuredContent
                self.assertEqual(saved["completed_handoffs"], 2)
                self.assertEqual(saved["attempts"][-1]["text"], "host deliverable")
                exhausted = await session.call_tool("assign_studio", dict(assignment, member="creator"))
                self.assertTrue(exhausted.isError)
                finish = dict(cwd=str(root), run_id=started["run_id"],
                              revision=saved["revision"], result="host deliverable")
                stale = await session.call_tool("finish_studio", dict(finish, revision=1))
                self.assertTrue(stale.isError)
                final = await session.call_tool("finish_studio", finish)
                self.assertEqual(final.structuredContent["status"], "completed")
                again = await session.call_tool("finish_studio", finish)
                self.assertEqual(again.structuredContent, final.structuredContent)
                conflict = await session.call_tool("finish_studio", dict(finish, result="another delivery"))
                self.assertTrue(conflict.isError)
