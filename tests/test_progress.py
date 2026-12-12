import asyncio
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bot_picker.config import Bot, parse_bots
from bot_picker.progress import worker_status
from bot_picker.runner import run


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(self.root)))
        os.environ.pop("BOT_PICKER_CHILD", None)
        self.bot = Bot("Reviewer", "agy", "Review", "model", timeout=5, idle_timeout=1)

    async def execute(self, script, bot=None):
        with patch("bot_picker.runner.command", return_value=([sys.executable, "-u", "-c", script], b"")):
            return await run("reviewer", bot or self.bot, self.root, "check", "")

    async def test_progress_and_session_survive_until_final_without_content(self):
        script = """
import json,time
print(json.dumps({"event":"init","conversation_id":"session-123","init":{"model":"actual"}}))
for _ in range(8):
    print(json.dumps({"event":"step_update","step_update":{
        "step_type":"agent_response","state":"ACTIVE","text_delta":"PRIVATE CONTENT"}}))
    time.sleep(.2)
print(json.dumps({"event":"result","result":{"status":"SUCCESS","response":"review done"}}))
"""
        task = asyncio.create_task(self.execute(script))
        async with asyncio.timeout(3):
            while not worker_status() or worker_status()[0].get("events", 0) < 2:
                await asyncio.sleep(.03)
        live = worker_status()[0]
        self.assertEqual(live["status"], "running")
        self.assertEqual(live["conversation_id"], "session-123")
        self.assertNotIn("PRIVATE", Path(live["progress_path"]).read_text())
        result = await task
        self.assertEqual(result["text"], "review done")
        self.assertEqual(result["reported_model"], "actual")
        self.assertGreater(result["elapsed_seconds"], self.bot.idle_timeout)
        self.assertEqual(worker_status(result["run_id"])["status"], "completed")

    async def test_stderr_does_not_prevent_idle_timeout(self):
        result = await self.execute("import sys,time\nwhile True:\n print('diagnostic',file=sys.stderr)\n time.sleep(.05)")
        self.assertEqual(result["timeout_kind"], "idle")
        self.assertEqual(worker_status(result["run_id"])["timeout_kind"], "idle")

    async def test_active_output_still_has_a_total_limit(self):
        result = await self.execute(
            "import time\nwhile True:\n print('{\"event\":\"init\"}')\n time.sleep(.1)",
            replace(self.bot, timeout=1, idle_timeout=2))
        self.assertEqual(result["timeout_kind"], "total")
        self.assertGreater(result["events"], 1)

    async def test_cancel_persists_interrupted(self):
        task = asyncio.create_task(self.execute("import time; time.sleep(10)"))
        async with asyncio.timeout(2):
            while not worker_status():
                if task.done():
                    self.fail(f"Worker exited before reporting progress: {task.result()}")
                await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(worker_status()[0]["status"], "interrupted")

    async def test_cancellation_during_launch_still_reaps_the_process(self):
        started = asyncio.Event()
        release = asyncio.Event()
        spawn = asyncio.create_subprocess_exec
        children = []

        async def delayed_launch(*args, **kwargs):
            children.append(await spawn(*args, **kwargs))
            started.set()
            await release.wait()
            return children[0]

        with patch("bot_picker.runner.asyncio.create_subprocess_exec", delayed_launch):
            task = asyncio.create_task(self.execute("import time; time.sleep(10)"))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                task.cancel()
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=3)
                self.assertIsNotNone(children[0].returncode)
            finally:
                release.set()
                for child in children:
                    if child.returncode is None:
                        child.kill()
                        await child.wait()

    async def test_partial_and_large_events_and_stderr_drain(self):
        script = """
import json,sys
sys.stderr.write('x' * 200000)
raw=json.dumps({"event":"result","result":{"status":"SUCCESS","response":"x"*200000}})
for i in range(0,len(raw),17):
    sys.stdout.write(raw[i:i+17])
"""
        result = await self.execute(script)
        self.assertEqual(result["text"], "x" * 200000)

    def test_config_limits(self):
        base = dict(name="Review", provider="codex", instructions="Review")
        for value in (0, -1, True, "600", 3601):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_bots({"review": dict(base, idle_timeout=value)})
        self.assertEqual(parse_bots({"review": base})["review"].timeout, 1800)
