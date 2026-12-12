import json
import tempfile
import unittest
from pathlib import Path

from bot_picker.config import registry
from bot_picker.runner import answer, command, structured_command
from bot_picker.squad import squad_member


DEFAULTS = Path(__file__).resolve().parents[1] / "bot_picker/defaults.toml"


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
