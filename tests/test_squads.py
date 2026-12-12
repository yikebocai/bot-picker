import json
import tempfile
import unittest
from pathlib import Path

from righty.config import registry
from righty.delivery import verify_required_files
from righty.runner import answer, command, structured_command
from righty.squad import squad_member


DEFAULTS = Path(__file__).resolve().parents[1] / "righty/defaults.toml"


class SquadTests(unittest.TestCase):
    def setUp(self):
        self.bots, _ = registry(DEFAULTS)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)

    def test_structured_provider_output_contracts(self):
        schema_spec = {"type": "object", "properties": {"result": {"type": "string"}}}
        for key in ["creator", "coder", "tasker"]:
            bot = self.bots[key]
            args, _ = command(bot, self.project, "summarize", self.project)
            args = structured_command(args, bot.provider, schema_spec, self.project)
            if bot.provider == "codex":
                self.assertEqual(args[-1], "-")
                schema = Path(args[args.index("--output-schema") + 1]).read_text()
            elif bot.provider == "grok":
                self.assertNotIn("--json-schema", args)
                self.assertIn(json.dumps(schema_spec), args[args.index("--system-prompt") + 1])
                continue
            else:
                schema = args[args.index("--json-schema") + 1]
            self.assertEqual(json.loads(schema), schema_spec)
        raw = json.dumps({"subtype": "success", "result": "summary",
                          "structured_output": {"result": "summary"}}).encode()
        text, _ = answer("grok", raw, self.project, structured=True)
        self.assertEqual(json.loads(text)["result"], "summary")

    def test_template_is_scoped_to_the_article_squads_coder(self):
        bots, squads = registry(DEFAULTS)
        article = squads["wechat-article"]
        template = article.instructions.rsplit("\n## @coder\n", 1)[1].strip()
        self.assertIn("#article > section.lead", template)
        self.assertIn("text-decoration:none", template)
        self.assertEqual(squad_member(article, "coder", bots["coder"]).instructions.count(template), 1)
        coder = squad_member(article, "coder", bots["coder"]).instructions
        self.assertIn("/articles/article.css", coder)
        self.assertIn("redig-entry.html", coder)
        self.assertNotIn("git push origin main", coder)
        self.assertIn("git push origin main", article.instructions)
        self.assertNotIn(template, bots["coder"].instructions)
        self.assertIs(squad_member(squads["studio"], "coder", bots["coder"]), bots["coder"])
        for key in article.members:
            if key != "coder":
                self.assertIs(squad_member(article, key, bots[key]), bots[key])

    def test_wechat_cover_is_a_leader_task_and_required_for_wechat(self):
        bots, squads = registry(DEFAULTS)
        article = squads["wechat-article"]
        self.assertIn("内置图像生成工具", article.instructions)
        for key in article.members:
            self.assertNotIn("内置图像生成工具", squad_member(article, key, bots[key]).instructions)
        state = {"project": str(self.project)}
        body = {"path": str(self.project / "draft/article.html")}
        cover = {"path": str(self.project / "draft/cover.png")}
        for single in (body, cover):
            with self.assertRaisesRegex(ValueError, "missing reviewed file"):
                verify_required_files(state, {"files": [single]}, article, ["wechat"])
        verify_required_files(state, {"files": [body, cover]}, article, ["wechat"])

    def test_redig_review_from_site_or_parent_workspace(self):
        article = registry(DEFAULTS)[1]["wechat-article"]
        site = self.project / "my-website"
        page = site / "articles/example/index.html"
        entry = site / "drafts/example/redig-entry.html"
        for root in (self.project, site):
            with self.subTest(root=root):
                state = {"project": str(root)}
                version = {"files": [{"path": str(page)}, {"path": str(entry)}]}
                verify_required_files(state, version, article, ["redig"])
                with self.assertRaises(ValueError):
                    verify_required_files(state, version, article, ["wechat"])
                version["files"].pop()
                with self.assertRaises(ValueError):
                    verify_required_files(state, version, article, ["redig"])

    def test_config_compatibility_and_roster_validation(self):
        config = self.project / "bots.toml"
        old = DEFAULTS.read_text().split("[squads.")[0]
        config.write_text(old)
        self.assertEqual(registry(config)[1], {})
        squad = '[squads.studio]\nname="Studio"\nleader="tasker"\nmembers=["coder"]\n'
        config.write_text(old + squad)
        self.assertEqual(registry(config)[1]["studio"].members, ["coder"])
        for invalid in (squad.replace("squads.studio", "squads.creator"),
                        squad.replace('"Studio"', '"Creator"'), squad.replace('["coder"]', '["unknown"]'),
                        squad.replace('["coder"]', '["coder","coder"]'),
                        squad.replace('["coder"]', '["studio"]'), squad + "max_handoffs=0"):
            with self.subTest(invalid=invalid):
                config.write_text(old + invalid)
                with self.assertRaises(ValueError):
                    registry(config)
