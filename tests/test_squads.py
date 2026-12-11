import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bot_picker.config import registry
from bot_picker.runner import answer, command, structured_command
from bot_picker.squad import DECISION_SCHEMA, run_squad


DEFAULTS = Path(__file__).resolve().parents[1] / "bot_picker/defaults.toml"


def reply(value):
    return {"run_id": "test-run", "status": "completed",
            "text": json.dumps(value) if isinstance(value, dict) else value}


class SquadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bots, squads = registry(DEFAULTS)
        self.squad = replace(squads["studio"], leader="tasker", members=["creator", "researcher", "coder"])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)

    async def invoke(self):
        return await run_squad("studio", self.squad, self.bots, self.project, "original task", "context")

    async def test_leader_routes_then_reviews_ordered_reports(self):
        answers = [
            reply({"action": "delegate", "member": "researcher", "task": "find facts"}),
            reply("sourced facts"),
            reply({"action": "delegate", "member": "creator", "task": "write a draft"}),
            reply("finished draft"), reply({"action": "finish", "text": "reviewed draft"})]
        with patch("bot_picker.squad.run", side_effect=answers) as run:
            result = await self.invoke()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["text"], "reviewed draft")
        self.assertEqual([s["bot"] for s in result["steps"]],
                         ["tasker", "researcher", "tasker", "creator", "tasker"])
        for call in run.await_args_list:
            self.assertEqual(call.args[2], self.project)
        second_assignment = json.loads(run.await_args_list[3].args[-1])
        self.assertEqual(second_assignment["prior_reports"][0]["text"], "sourced facts")
        self.assertEqual(second_assignment["context"], "context")
        review = json.loads(run.await_args.args[-1])
        self.assertEqual(review["reports"][-1]["text"], "finished draft")

    async def test_invalid_decisions_never_dispatch(self):
        for decision in ("invalid json", {"action": "delegate", "member": "studio", "task": "recurse"},
                         {"action": "delegate", "member": "unknown", "task": "work"},
                         {"action": "finish", "text": "unverified work"}):
            with self.subTest(decision=decision), patch("bot_picker.squad.run",
                    return_value=reply(decision)) as run:
                self.assertEqual((await self.invoke())["status"], "error")
                self.assertEqual(run.await_count, 1)

    async def test_handoff_limit_keeps_partial_report(self):
        self.squad = replace(self.squad, max_handoffs=1)
        assign = reply({"action": "delegate", "member": "coder", "task": "review"})
        with patch("bot_picker.squad.run", side_effect=[assign, reply("findings"), assign]) as run:
            result = await self.invoke()
        self.assertEqual(result["status"], "error")
        self.assertEqual(run.await_count, 3)
        self.assertEqual(result["reports"][0]["text"], "findings")

    async def test_blocker_worker_failure_and_cancellation(self):
        assign = reply({"action": "delegate", "member": "creator", "task": "write"})
        with patch("bot_picker.squad.run", return_value=reply({"action": "blocked", "text": "Need input"})):
            self.assertEqual((await self.invoke())["status"], "blocked")
        error = {"run_id": "test-run", "status": "error", "error": "provider offline"}
        with patch("bot_picker.squad.run", side_effect=[assign, error]):
            result = await self.invoke()
            self.assertIn("creator: provider offline", result["error"])
        with patch("bot_picker.squad.run", side_effect=[assign, asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                await self.invoke()

    def test_leader_provider_output_contracts(self):
        for key in ["creator", "coder", "tasker"]:
            bot = self.bots[key]
            args, _ = command(bot, self.project, "coordinate", self.project)
            args = structured_command(args, bot.provider, DECISION_SCHEMA, self.project)
            if bot.provider == "codex":
                self.assertEqual(args[-1], "-")
                schema = Path(args[args.index("--output-schema") + 1]).read_text()
            elif bot.provider == "grok":
                self.assertNotIn("--json-schema", args)
                self.assertIn(json.dumps(DECISION_SCHEMA), args[args.index("--system-prompt") + 1])
                continue
            else:
                schema = args[args.index("--json-schema") + 1]
            self.assertEqual(json.loads(schema), DECISION_SCHEMA)
        raw = json.dumps({"subtype": "success", "result": "summary",
                          "structured_output": {"action": "delegate"}}).encode()
        text, _ = answer("grok", raw, self.project, structured=True)
        self.assertEqual(json.loads(text)["action"], "delegate")

    def test_config_compatibility_and_roster_validation(self):
        config = self.project / "bots.toml"
        old = DEFAULTS.read_text().split("[squads.")[0]
        config.write_text(old)
        self.assertEqual(registry(config)[1], {})
        squad = '[squads.studio]\nname="Studio"\nleader="tasker"\nmembers=["coder"]\n'
        for invalid in (squad.replace("squads.studio", "squads.creator"),
                        squad.replace('"Studio"', '"Creator"'), squad.replace('"tasker"', '"bad"'),
                        squad.replace('["coder"]', '["coder","coder"]'),
                        squad.replace('["coder"]', '["studio"]'), squad + "max_handoffs=0"):
            with self.subTest(invalid=invalid):
                config.write_text(old + invalid)
                with self.assertRaises(ValueError):
                    registry(config)
