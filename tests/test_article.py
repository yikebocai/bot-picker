import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bot_picker.config import registry
from bot_picker.runs import SquadRuns
from bot_picker.server import handoff
from bot_picker.squad import MEMBER_INSTRUCTIONS, squad_system_prompt


class HostRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "bots.toml"
        self.config.write_text("""
[bots.alpha]
name="Alpha"
provider="codex"
sandbox="read-only"
instructions="Return the requested evidence."
[bots.beta]
name="Beta"
provider="codex"
sandbox="read-only"
instructions="Follow the concrete assignment."
[squads.desk]
name="Desk"
workflow="wechat-article"
members=["alpha","beta"]
instructions="Choose a worker after reading the result."
max_handoffs=3
""")
        self.bots, squads = registry(self.config)
        self.squad = squads["desk"]
        self.store = SquadRuns(self.config, "desk", self.root)
        self.id = self.store.start(self.root, "user brief", "user material", self.squad)["run_id"]

    async def assign(self, revision, member="beta", task="check"):
        return await self.store.assign(self.id, self.root, self.squad, self.bots, member,
                                       task, "prior evidence", revision, None)

    async def test_substitution_is_scoped_to_a_single_failed_assignment(self):
        def record(revision, member="beta", result="replacement"):
            return self.store.record_fallback(self.id, self.root, 3, revision, member, result)

        with self.assertRaises(ValueError):
            self.store.finish(self.id, self.root, 3, 0, "no members")
        with self.assertRaises(ValueError):
            record(0)
        errors = [dict(status="error", run_id=str(i), error="Timeout") for i in range(5)]
        with patch("bot_picker.runs.run", side_effect=errors) as worker:
            first = await self.assign(0)
            self.assertFalse(first["fallback_allowed"])
            self.assertEqual((await self.assign(0))["consecutive_failures"], 1)
            self.assertEqual(worker.await_count, 1)
            with self.assertRaises(ValueError):
                record(1)
            self.assertFalse((await self.assign(1, "alpha"))["fallback_allowed"])
            self.assertFalse((await self.assign(2))["fallback_allowed"])
            self.assertFalse((await self.assign(3, task="revise"))["fallback_allowed"])
            last = await self.assign(4, task="revise")
            self.assertTrue(last["fallback_allowed"])
            self.assertEqual(last["failed_assignment"], {"member": "beta", "task": "revise"})
            self.assertIn(MEMBER_INSTRUCTIONS, worker.await_args.args[3])
        self.store = SquadRuns(self.config, "desk", self.root)
        self.assertTrue(self.store.status(self.id, self.root, 3)["fallback_allowed"])
        with self.assertRaises(ValueError):
            self.store.finish(self.id, self.root, 3, 5, "unrecorded")
        for args in [(4,), (5, "alpha"), (5, "beta", " ")]:
            with self.assertRaises(ValueError):
                record(*args)
        saved = record(5)
        self.assertEqual(saved, record(5))
        self.assertEqual((saved["revision"], saved["leader_fallbacks"], saved["remaining_handoffs"]), (6, 1, 3))
        self.assertFalse(saved["fallback_allowed"])
        with self.assertRaises(ValueError):
            record(5, result="different")
        with self.assertRaises(ValueError):
            record(6)
        with patch("bot_picker.runs.run", return_value=dict(status="error", run_id="new", error="Timeout")):
            self.assertEqual((await self.assign(6, task="revise"))["consecutive_failures"], 1)

    async def test_failed_worker_replay_recovery_and_budget(self):
        error = dict(status="error", run_id="attempt1", error="Timeout")
        ok = dict(status="completed", run_id="attempt2", text="needs evidence")
        with patch("bot_picker.runs.run", side_effect=[error, ok, ok, ok]) as worker:
            self.assertEqual((await self.assign(0))["remaining_handoffs"], 3)
            self.assertEqual((await self.assign(0))["revision"], 1)
            retry = await self.assign(1)
            self.assertEqual(retry["consecutive_failures"], 0)
            self.assertFalse(retry["fallback_allowed"])
            await self.assign(2, "alpha")
            await self.assign(3)
            with self.assertRaises(ValueError):
                await self.assign(4)
            self.assertEqual([c.args[0] for c in worker.await_args_list], ["beta", "beta", "alpha", "beta"])
        saved = self.store.status(self.id, self.root, 3, True)
        self.assertEqual((saved["completed_handoffs"], saved["failed_attempts"]), (3, 1))
        self.assertEqual(saved["attempts"][-1]["text"], "needs evidence")
        self.assertEqual(self.store.finish(self.id, self.root, 3, 4, "delivered")["status"], "completed")

    async def test_cancel_replay_is_idempotent_and_rejects_wrong_revisions(self):
        self.bots["beta"] = replace(self.bots["beta"], sandbox=None)
        await self.store.assign(self.id, self.root, self.squad, self.bots, "beta",
                                "check", "prior evidence", 0, handoff)
        for revision in (0, 2):
            with self.assertRaises(ValueError):
                self.store.cancel_pending(self.id, self.root, 3, revision, "stopped")
        cancelled = self.store.cancel_pending(self.id, self.root, 3, 1, "stopped")
        self.assertEqual(cancelled["failed_attempts"], 1)
        self.assertEqual(cancelled["consecutive_failures"], 0)
        self.assertEqual(cancelled["remaining_handoffs"], 3)
        self.assertEqual(self.store.cancel_pending(self.id, self.root, 3, 1, "stopped"), cancelled)
        with self.assertRaises(ValueError):
            self.store.cancel_pending(self.id, self.root, 3, 1, "different reason")

    async def test_running_retry_and_cancel(self):
        started = asyncio.Event()
        async def wait(*args):
            started.set()
            await asyncio.Future()
        with patch("bot_picker.runs.run", side_effect=wait) as worker:
            task = asyncio.create_task(self.assign(0))
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(self.store.status(self.id, self.root, 3)["status"], "running")
            replay = await self.assign(0)
            self.assertEqual((replay["status"], replay["revision"]), ("running", 1))
            with self.assertRaises(ValueError):
                await self.assign(1)
            self.assertEqual(worker.await_count, 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        state = self.store.status(self.id, self.root, 3)
        self.assertFalse(state["fallback_allowed"])
        self.assertEqual((state["failed_attempts"], state["remaining_handoffs"]), (1, 3))

    async def test_legacy_checkpoints_keep_saved_deliverables_and_can_resume(self):
        old = self.root / "articles" / self.id
        self.store.path(self.id).parent.rename(self.root / "old")
        old.parent.mkdir()
        (self.root / "old").rename(old)
        path = old / "state.json"
        state = json.loads(path.read_text())
        state.update(stage="review", status="blocked", error="Handoff budget exhausted",
                     attempts=[dict(status="completed"),dict(status="error"),dict(status="completed")],
                     outputs={"draft": "third version"})
        path.write_text(json.dumps(state))
        self.assertEqual(self.store.status(self.id, self.root, 3, True)["outputs"]["draft"], "third version")
        with self.assertRaises(ValueError):
            self.store.status(self.id, self.root.parent, 3)
        with patch("bot_picker.runs.run", return_value=dict(run_id="child", status="completed", text="ok")):
            reply = await self.assign(3, "alpha")
        self.assertEqual(reply["remaining_handoffs"], 0)

    async def test_host_errors_and_mcp_leader_fallback(self):
        self.config.write_text(self.config.read_text().replace('sandbox="read-only"', ''))
        binary = self.root / "codex"
        binary.write_text("#!" + sys.executable + "\nimport sys\nsys.stdin.read()\nsys.exit(2)\n")
        binary.chmod(0o700)
        params = StdioServerParameters(command=sys.executable, cwd=str(self.root),
            args=["-I", "-m", "bot_picker.cli", "--config", str(self.config), "serve", "desk"],
            env={"PATH": str(self.root), "XDG_STATE_HOME": str(self.root)})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            start = await client.call_tool("run_desk", {"cwd": str(self.root), "task": "investigate"})
            ref = dict(run_id=start.structuredContent["run_id"], cwd=str(self.root))
            for revision in (0, 1):
                assigned = await client.call_tool("assign_desk", dict(run_id=ref["run_id"],
                    member="beta", task="gather data", revision=revision))
                pending = assigned.structuredContent
                self.assertEqual(pending["status"], "requires_host_execution")
                proc = await asyncio.to_thread(subprocess.run, pending["argv"], cwd=pending["cwd"],
                    env=dict(os.environ, **params.env), input=json.dumps(pending["stdin"]),
                    text=True, capture_output=True)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                error = json.loads(proc.stdout)
                self.assertEqual(error["consecutive_failures"], revision + 1)
                self.assertEqual(error["fallback_allowed"], revision == 1)
                if revision == 0:
                    denied = await client.call_tool("record_fallback_desk",
                        dict(ref, member="beta", result="too early", revision=1))
                    self.assertTrue(denied.isError)
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            state = (await client.call_tool("status_desk", ref)).structuredContent
            self.assertTrue(state["fallback_allowed"])
            result = await client.call_tool("record_fallback_desk",
                dict(ref, member="beta", result="leader output", revision=state["revision"]))
            self.assertFalse(result.isError, result.content)
            self.assertFalse(result.structuredContent["fallback_allowed"])
            saved = (await client.call_tool("status_desk", dict(ref, details=True))).structuredContent
            self.assertEqual(saved["attempts"][-1]["actor"], "leader")
            self.assertEqual(saved["attempts"][-1]["text"], "leader output")
            done = await client.call_tool("finish_desk", dict(ref, revision=3, result="leader output"))
            self.assertEqual(done.structuredContent["status"], "completed")

    async def test_plugin_uses_only_selected_member_and_resumes_after_restart(self):
        binary = self.root / "codex"
        binary.write_text("#!" + sys.executable + """
import json, pathlib, sys
prompt = sys.stdin.read()
assert 'Follow the concrete assignment.' in prompt
assert 'collect sources' in prompt and 'prior evidence' in prompt
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text('source with gap')
print(json.dumps({'type':'turn.completed'}))
""")
        binary.chmod(0o700)
        params = StdioServerParameters(command=sys.executable, cwd=str(self.root),
            args=["-I","-m","bot_picker.cli","--config",str(self.config),"serve","desk"],
            env={"PATH":str(self.root)+os.pathsep+os.environ["PATH"], "XDG_STATE_HOME":str(self.root)})
        async with stdio_client(params) as (r,w), ClientSession(r,w) as client:
            initialized = await client.initialize()
            self.assertEqual(initialized.instructions, squad_system_prompt("desk"))
            names = {tool.name for tool in (await client.list_tools()).tools}
            self.assertIn("assign_desk", names)
            self.assertNotIn("advance_desk", names)
            started = (await client.call_tool("run_desk",dict(cwd=str(self.root),task="a user task"))).structuredContent
            self.assertEqual(started["instructions"], self.squad.instructions)
            self.assertEqual(started["system_prompt"], initialized.instructions)
            self.assertEqual(set(started["roster"]), {"alpha","beta"})
            ref = dict(cwd=str(self.root),run_id=started["run_id"])
            assigned = await client.call_tool("assign_desk",dict(run_id=started["run_id"],revision=0,
                                              member="beta",task="collect sources",context="prior evidence"))
            self.assertFalse(assigned.isError, assigned.content)
            self.assertEqual(assigned.structuredContent["text"], "source with gap")
        async with stdio_client(params) as (r,w), ClientSession(r,w) as client:
            await client.initialize()
            state=(await client.call_tool("status_desk",dict(ref,details=True))).structuredContent
            self.assertEqual(state["system_prompt"], started["system_prompt"])
            self.assertEqual([a["bot"] for a in state["attempts"]], ["beta"])
            final=(await client.call_tool("finish_desk",dict(ref,revision=1,result="source with gap"))).structuredContent
            self.assertEqual(final["result"],"source with gap")
