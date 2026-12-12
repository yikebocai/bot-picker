import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bot_picker import cli
from bot_picker.config import registry
from bot_picker.runs import SquadRuns
from bot_picker.server import handoff
from bot_picker.squad import squad_member


class ReviewFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.file = self.project / "article.html"
        self.file.write_text("first draft")
        self.config = self.root / "bots.toml"
        self.config.write_text("""
[bots.a]
name="Writer"
provider="codex"
instructions="Write."
sandbox="read-only"
[squads.desk]
name="Desk"
members=["a"]
max_handoffs=1
[publishing.desk]
site="https://redig.ai/articles/"
social="https://mp.weixin.qq.com/s/"
""")
        self.bots, squads = registry(self.config)
        self.squad = squads["desk"]
        self.store = SquadRuns(self.config, "desk", self.root)
        self.id = self.store.start(self.project, "write", "", self.squad)["run_id"]
        with patch("bot_picker.runs.run", return_value=dict(status="completed", run_id="1", text="done")):
            await self.assign(0)
        self.rev = 1

    async def assign(self, revision):
        return await self.store.assign(self.id, self.project, self.squad, self.bots, "a",
                                       "render", "", revision, handoff)

    def change(self, action, **kw):
        result = self.store.transition(self.id, self.project, self.squad, self.rev, action, **kw)
        self.rev = result["revision"]
        return result

    def submit(self):
        result = self.change("submit", title="Test article", files=["article.html"])
        self.sha = result["latest"]["sha256"]
        self.assertEqual(result["status"], "awaiting_review")
        return result["latest"]

    def approve(self, *channels):
        return self.change("approve", version=1, sha256=self.sha, user_message="Approved for " + str(channels),
                           channels=list(channels))

    def reserve(self, channel="site"):
        return self.change("reserve", version=1, channel=channel)["reservation"]["id"]

    def complete(self, pid, outcome, evidence, channel="site"):
        return self.change("complete", version=1, channel=channel, publication_id=pid,
                           outcome=outcome, evidence=evidence)

    async def test_explicit_approval_and_revision_budget(self):
        with self.assertRaises(ValueError):
            self.store.finish(self.id, self.project, 1, self.rev, "skip review")
        with self.assertRaises(ValueError):
            self.change("submit", title="X", files=[str(self.config)])
        v1 = self.submit()
        with self.assertRaises(ValueError):
            await self.assign(self.rev)
        with self.assertRaises(ValueError):
            self.reserve()
        with self.assertRaises(ValueError):
            self.approve("other")
        with self.assertRaises(ValueError):
            self.change("approve", version=1, sha256="stale", user_message="yes", channels=["site"])
        self.approve()
        with self.assertRaises(ValueError):
            self.reserve()
        self.approve("site")
        self.file.write_text("second draft")
        with self.assertRaises(ValueError):
            self.reserve()
        edit = self.change("revise", version=1, feedback="change layout")
        self.assertEqual(edit["remaining_handoffs"], 1)
        with self.assertRaises(ValueError):
            self.reserve()
        self.bots["a"] = replace(self.bots["a"], sandbox=None)
        pending = await self.assign(self.rev)
        self.assertEqual(await self.assign(self.rev), pending)
        ref = pending["stdin"]["assignment"]
        self.assertEqual(ref["revision"], self.rev + 1)
        with patch("bot_picker.runs.run", return_value=dict(status="completed", run_id="2", text="done")) as worker:
            done = await self.store.execute_host(ref, "a", self.project, self.squad, self.bots["a"])
            self.assertIn("change layout", worker.await_args.args[-1])
        self.rev = done["revision"]
        v2 = self.submit()
        self.assertEqual(v2["version"], 2)
        self.assertNotEqual(v1["sha256"], v2["sha256"])
        self.assertFalse(v2["approvals"])
        self.assertEqual(Path(v1["files"][0]["snapshot"]).read_text(), "first draft")
        with self.assertRaises(ValueError):
            self.approve("site")
        with self.assertRaises(ValueError):
            self.change("reserve", version=2, channel="site")

    async def test_scoped_channel_retry_and_restart(self):
        self.submit()
        self.approve("social", "site")
        pid = self.reserve("social")
        self.store = SquadRuns(self.config, "desk", self.root)
        self.assertEqual(self.store.recent(self.project, "article")[0]["run_id"], self.id)
        self.assertFalse(self.store.recent(self.root))
        with self.assertRaises(ValueError):
            self.store.transition(self.id, self.project, self.squad, self.rev-1, "reserve", version=1, channel="social")
        with self.assertRaises(ValueError):
            self.complete(pid, "published", "https://mp.weixin.qq.com/preview/123", "social")
        with self.assertRaises(ValueError):
            self.change("revise", version=1, feedback="change")
        self.complete(pid, "unknown", "no response", "social")
        with self.assertRaises(ValueError):
            self.reserve("social")
        done = self.complete(pid, "published", "https://mp.weixin.qq.com/s/example", "social")
        self.assertEqual(done["status"], "partially_published")
        with self.assertRaises(ValueError):
            self.reserve("social")
        first = self.reserve()
        self.complete(first, "failed", "no connection")
        second = self.reserve()
        self.assertNotEqual(first, second)
        with self.assertRaises(ValueError):
            self.complete(first, "failed", "late response")
        final = self.complete(second, "published", "https://redig.ai/articles/test/")
        self.assertEqual(final["status"], "published")
        self.assertEqual(final["completed_handoffs"], 1)
        with self.assertRaises(ValueError):
            self.reserve()

    async def test_channel_requires_reviewed_files_before_approval_and_reservation(self):
        requirements = {"site": ["my-website/articles/*/index.html", "redig-entry.html"]}
        self.squad = replace(self.squad, required_files=requirements)
        page = self.project / "my-website/articles/test/index.html"
        page.parent.mkdir(parents=True)
        page.write_text("Redig")
        entry = self.project / "draft/redig-entry.html"
        entry.parent.mkdir()
        entry.write_text("entry")
        self.submit()
        # Files on disk are not enough. Both must be part of the approved version.
        with self.assertRaisesRegex(ValueError, "missing reviewed file"):
            self.approve("site")
        self.approve("social")
        self.change("revise", version=1, feedback="add site")
        v2 = self.change("submit", title="Test", files=[str(page), str(entry)])["latest"]
        self.change("approve", version=2, sha256=v2["sha256"], user_message="publish", channels=["site"])
        original = self.squad
        self.squad = replace(original, required_files={"site": ["extra.html"]})
        with self.assertRaisesRegex(ValueError, "missing reviewed file"):
            self.change("reserve", version=2, channel="site")
        self.squad = original
        self.assertEqual(self.change("reserve", version=2, channel="site")["status"], "publishing")

    async def test_invalid_channel_file_rules(self):
        source = self.config.read_text()
        for rule in ('unknown=["index.html"]', 'site=[]', 'site="article.html"', 'site=["../x"]'):
            self.config.write_text(source + "\n[squads.desk.required_files]\n" + rule)
            with self.assertRaises(ValueError):
                registry(self.config)

    async def test_add_channel_later_and_detect_tampering(self):
        v = self.submit()
        self.approve("site")
        pid = self.reserve()
        self.assertEqual(self.complete(pid, "published", "https://redig.ai/articles/example/")["status"], "published")
        with self.assertRaises(ValueError):
            self.reserve("social")
        self.assertEqual(self.approve("social")["status"], "partially_published")
        f = Path(v["files"][0]["snapshot"])
        f.chmod(0o600)
        f.write_text("unexpected change")
        with self.assertRaises(ValueError):
            self.reserve("social")

    async def test_uncertain_channel_does_not_block_an_independent_target(self):
        self.submit()
        with patch.dict(os.environ, BOT_PICKER_CHILD="1"), self.assertRaises(ValueError):
            self.approve("social")
        self.approve("site", "social")
        pid = self.reserve("social")
        self.complete(pid, "unknown", "check the remote account", "social")
        self.complete(self.reserve(), "published", "https://redig.ai/articles/example/")
        with self.assertRaises(ValueError):
            self.reserve("social")
        self.complete(pid, "published", "https://mp.weixin.qq.com/s/example", "social")
        self.change("revise", version=1, feedback="user edited original")
        self.file.write_text("third draft")
        second = self.submit()
        self.change("approve", version=2, sha256=second["sha256"], user_message="update site", channels=["site"])
        result = self.change("reserve", version=2, channel="site")
        self.assertEqual(result["reservation"]["action"], "update")
        self.assertEqual(result["reservation"]["previous_url"], "https://redig.ai/articles/example/")

    async def test_real_mcp_review_and_publish_protocol(self):
        params = StdioServerParameters(command=sys.executable, cwd=str(self.project),
            args=["-I", "-m", "bot_picker.cli", "--config", str(self.config), "serve", "desk"],
            env={"PATH": os.environ["PATH"], "XDG_STATE_HOME": str(self.root)})
        # The MCP process uses XDG_STATE_HOME/bot-picker as its state directory.
        (self.root / "bot-picker").mkdir()
        (self.root / "runs").rename(self.root / "bot-picker" / "runs")
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            ref = dict(cwd=str(self.project), run_id=self.id, revision=1)
            async def call(action, **kw):
                reply = await session.call_tool(action+"_desk", dict(ref, **kw))
                self.assertFalse(reply.isError, reply.content)
                ref["revision"] = reply.structuredContent["revision"]
                return reply.structuredContent
            review = await call("submit_review", title="example", files=["article.html"])
            await call("approve", version=1, sha256=review["latest"]["sha256"],
                       user_message="Publish to site", channels=["site"])
            ready = await call("begin_publish", version=1, channel="site")
            done = await call("record_publish", version=1, channel="site", publication_id=ready["reservation"]["id"],
                              outcome="published", evidence="https://redig.ai/articles/test/")
            self.assertEqual(done["status"], "published")


class ExternalInstructions(unittest.TestCase):
    def test_include_reload_and_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder) / "bots.toml"
            cli.seed_instructions(cfg)
            cfg.write_text(Path(cli.__file__).with_name("defaults.toml").read_text())
            file = cfg.parent / "instructions/wechat-style.md"
            self.assertIn("## @coder", registry(cfg)[1]["wechat-article"].instructions)
            file.write_text("## @coder\nnew layout")
            cli.seed_instructions(cfg)
            bots, teams = registry(cfg)
            self.assertIn("new layout", squad_member(teams["wechat-article"], "coder", bots["coder"]).instructions)
            for bad in ["", "@include wechat-style.md"]:
                file.write_text(bad)
                with self.assertRaises(ValueError):
                    registry(cfg)
            file.unlink()
            with self.assertRaisesRegex(ValueError, "wechat-style.md"):
                registry(cfg)
