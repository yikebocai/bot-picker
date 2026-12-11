import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bot_picker.article import ArticleRuns, artifact
from bot_picker.config import registry


class ArticleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "bots.toml"
        self.config.write_text(Path("bot_picker/defaults.toml").read_text() + """
[bots.reviewer]
name = "Reviewer"
provider = "codex"
instructions = "Review the draft."
[squads.article]
name = "Article"
members = ["researcher","tasker","coder","reviewer"]
workflow = "wechat-article"
max_handoffs = 9
""")
        self.bots, squads = registry(self.config)
        self.squad = squads["article"]
        self.store = ArticleRuns(self.config, "article", self.root / "states")
        self.id = self.store.start(self.root, "article", "material")["run_id"]
        self.first = {"title": "Article", "summary": "Abstract", "paragraphs": ["Opening", "12 signed up."]}
        self.second = dict(self.first, paragraphs=["Opening", "10 attended."])
        self.timeout = dict(status="error", error_kind="timeout", error="Timed out after 300s", run_id="t")

    def result(self, value):
        text = value if isinstance(value, str) else json.dumps(value)
        return dict(status="completed", text=text, run_id="child")

    async def step(self, n):
        return await self.store.advance(self.id, self.root, n, self.squad, self.bots)

    async def test_timeout_retry_then_recovery_in_new_server(self):
        with patch("bot_picker.article.run", side_effect=[self.timeout, self.timeout]) as worker:
            blocked = await self.step(0)
        self.assertEqual((blocked["stage"], blocked["status"], blocked["revision"]), ("research", "blocked", 2))
        self.assertIn("最关键的一项", worker.await_args.args[3])
        self.store = ArticleRuns(self.config, "article", self.root / "states")
        with patch("bot_picker.article.run", return_value=self.result({"report": "facts"})) as worker:
            self.assertEqual((await self.step(0))["revision"], 2)
            resumed = await self.step(2)
            self.assertEqual(resumed["stage"], "check")
            self.assertEqual(worker.await_count, 1)
        with self.assertRaises(ValueError):
            self.store.status(self.id, self.root.parent, details=True)

    async def test_review_revision_html_gate_and_preview(self):
        results = [
            {"report": "registration table"}, "checked", self.first,
            {"verdict": "revise", "notes": "Distinguish attendance"}, self.second,
            {"verdict": "approve", "notes": "Verified"}, {"html":"<p>Changed text</p>"},
            {"html":"<h2>Opening</h2><p>10 <strong>attended.</strong></p>"}
        ]
        with patch("bot_picker.article.run", side_effect=[self.result(v) for v in results]) as worker:
            for i, stage in enumerate(["check","draft","review","draft","review","html","html","preview"]):
                with self.assertRaises(ValueError):
                    self.store.preview(self.id, self.root, "https://mp.weixin.qq.com/s/probe")
                response = await self.step(i)
                self.assertEqual(response["stage"], stage)
                if i == 6:
                    self.assertEqual(response["status"], "blocked")
            self.assertEqual(response["status"], "awaiting_preview")
            self.assertEqual([call.args[0] for call in worker.await_args_list],
                             ["researcher","tasker","coder","reviewer","coder","reviewer","coder","coder"])
            packet = json.loads(worker.await_args_list[4].args[-1])
            self.assertEqual(packet["review"]["verdict"], "revise")
            self.assertEqual(packet["draft"], self.first)
        self.assertEqual(self.store.status(self.id, self.root, True)["outputs"]["draft"], self.second)
        for url in ("https://mp.weixin.qq.com/cgi-bin/appmsg", "https://example.com/s/12",
                    "https://mp.weixin.qq.com.evil.example/s/12"):
            with self.assertRaises(ValueError):
                self.store.preview(self.id, self.root, url)
        url = "https://mp.weixin.qq.com/s/test-fixture"
        self.assertEqual(self.store.preview(self.id, self.root, url)["status"], "completed")
        self.assertEqual(self.store.preview(self.id, self.root, url)["preview_url"], url)

    async def test_active_status_concurrency_cancellation_and_budget(self):
        entered = asyncio.Event()
        async def wait(*args, **kwargs):
            entered.set()
            await asyncio.Future()
        with patch("bot_picker.article.run", side_effect=wait) as worker:
            task = asyncio.create_task(self.step(0))
            await asyncio.wait_for(entered.wait(), timeout=2)
            self.assertEqual(self.store.status(self.id, self.root)["status"], "running")
            self.assertEqual((await self.step(0))["status"], "running")
            self.assertEqual(worker.await_count, 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.store.status(self.id, self.root)["attempts"][-1]["status"], "interrupted")
        self.squad = replace(self.squad, max_handoffs=1)
        self.assertEqual((await self.step(1))["error"], "Handoff budget exhausted")

    def test_invalid_review_or_hidden_html(self):
        with self.assertRaises(ValueError):
            artifact("review", '{"verdict":"maybe","notes":"unsure"}', {})
        for html in ["<p>Opening</p><script>12 signed up.</script>",
                     '<p style="display:none">Opening</p><p>12 signed up.</p>']:
            with self.assertRaises(ValueError):
                artifact("html", json.dumps({"html":html}), {"draft":self.first})

    async def test_mcp_runs_the_entire_chain_and_resumes_after_restart(self):
        import os
        import sys
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self.config.write_text(self.config.read_text().replace('provider = "agy"', 'provider = "codex"')
                               .replace('provider = "grok"', 'provider = "codex"')
                               .replace('effort = "high"', ''))
        binary = self.root / "codex"
        binary.write_text("#!" + sys.executable + """
import json, pathlib, sys
args = sys.argv
prompt = sys.stdin.read()
fields = set()
if "--output-schema" in args:
    schema = pathlib.Path(args[args.index("--output-schema") + 1])
    fields = set(json.loads(schema.read_text())["properties"])
if "report" in fields:
    result = {"report": "sample source"}
elif "paragraphs" in fields:
    assert "sample source" in prompt and "confirmed" in prompt
    result = {"title": "Test", "summary": "Brief", "paragraphs": ["Test article."]}
elif "verdict" in fields:
    result = {"verdict": "approve", "notes": "Checked"}
elif "html" in fields:
    result = {"html": "<p>Test article.</p>"}
else:
    result = "confirmed"
out = pathlib.Path(args[args.index("-o") + 1])
out.write_text(json.dumps(result) if isinstance(result, dict) else result)
print(json.dumps({"type":"turn.completed"}))
""")
        binary.chmod(0o755)
        params = StdioServerParameters(command=sys.executable, cwd=str(self.root),
            args=["-I", "-m", "bot_picker.cli", "--config", str(self.config), "serve", "article"],
            env={"PATH": str(self.root) + os.pathsep + os.environ["PATH"], "XDG_STATE_HOME": str(self.root)})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            self.assertEqual({t.name for t in (await client.list_tools()).tools},
                             {"run_article","advance_article","record_preview_article","status_article"})
            started = (await client.call_tool("run_article", {"cwd":str(self.root), "task":"article"})).structuredContent
            ref = {"cwd":str(self.root), "run_id":started["run_id"]}
            invalid = await client.call_tool("record_preview_article", dict(ref, url="https://mp.weixin.qq.com/s/test"))
            self.assertTrue(invalid.isError)
            response = (await client.call_tool("advance_article", dict(ref, revision=0))).structuredContent
            self.assertEqual(response["status"], "awaiting_preview")
            self.assertEqual(response["revision"], 5)
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            persisted = (await client.call_tool("status_article", dict(ref, details=True))).structuredContent
            self.assertEqual(persisted["outputs"]["check"], "confirmed")
            self.assertEqual(persisted["article"]["html"], "<p>Test article.</p>")
