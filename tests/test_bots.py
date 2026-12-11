import asyncio
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bot_picker import cli
from bot_picker.config import Bot, load
from bot_picker.runner import answer, command, run, workspace


DEFAULTS = Path(cli.__file__).with_name("defaults.toml")


class BotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "bots.toml"
        self.config.write_text(DEFAULTS.read_text())
        self.bots = load(self.config)

    def test_registry_and_commands(self):
        for key, bot in self.bots.items():
            with self.subTest(bot=key):
                args, stdin = command(bot, self.root, "literal $(test)", self.root)
                self.assertEqual(args[0], bot.provider)
                if bot.model:
                    self.assertEqual(args[args.index("--model") + 1], bot.model)
                if key == "tasker":
                    self.assertEqual(args[args.index("--reasoning-effort") + 1], "high")
                    self.assertEqual(Path(args[-1]).read_text(), "literal $(test)")
                if key == "coder":
                    self.assertEqual(stdin, b"literal $(test)")
                    self.assertIn("read-only", args)
                    self.assertIn("plugins", args)

    def test_worktree_roots_and_symlink_escape(self):
        for name in ["worktree-a", "worktree-b"]:
            root = self.root / name
            root.mkdir()
            self.assertEqual(workspace(str(root), [root]), root)
        (root / "link").symlink_to(self.root)
        with self.assertRaises(ValueError):
            workspace(str(root / "link"), [root])
        with self.assertRaises(ValueError):
            workspace(str(root), [])

    def test_changed_model_and_invalid_provider(self):
        self.config.write_text(self.config.read_text().replace("neon-medium", "neon-low"))
        self.assertEqual(load(self.config)["creator"].model, "gemini-4-neon-low")
        self.config.write_text(self.config.read_text().replace('"agy"', '"unknown"'))
        with self.assertRaises(ValueError):
            load(self.config)

    def test_sync_install_retry_rename_remove(self):
        installed = {}
        markets = []
        root = self.root / "market"
        additions = []

        def codex(*args):
            if args == ("marketplace", "list"):
                return {"marketplaces": markets}
            if args[:2] == ("marketplace", "add"):
                markets.append({"name": "bot-picker", "root": str(root)})
            elif args[0] == "list":
                return {"installed": list(installed.values())}
            elif args[0] == "add":
                key = args[1].split("@")[0]
                manifest = json.loads((root/"plugins"/key/".codex-plugin/plugin.json").read_text())
                additions.append(key)
                installed[key] = dict(name=key, version=manifest["version"], enabled=True,
                                      marketplaceName="bot-picker")
            elif args[0] == "remove":
                del installed[args[1].split("@")[0]]
            else:
                self.fail(args)

        original = self.config.read_text()
        with patch.object(cli, "codex", side_effect=codex):
            cli.sync(self.config, root)
            cli.sync(self.config, root)
            self.assertCountEqual(additions, [*self.bots, "studio"])
            initial = len(additions)
            self.config.write_text(original.replace('name = "Coder"', 'name = "Reviewer"') +
                                   '\n[bots.writer]\nname="Writer"\nprovider="codex"\ninstructions="Write."')
            cli.sync(self.config, root)
            self.assertCountEqual(additions[initial:], ["coder", "writer"])
            self.config.write_text(original)
            cli.sync(self.config, root)
            self.assertNotIn("writer", installed)

    def test_results_and_errors(self):
        self.assertEqual(answer("agy", b'{"status":"SUCCESS","response":"ok"}', self.root)[0], "ok")
        self.assertEqual(answer("grok", b'{"subtype":"success","result":"ok","modelUsage":{"m":{}}}',
                                self.root), ("ok", "m"))
        for provider, raw in [("agy", b"garbage"), ("agy", b'{"status":"ERROR"}'),
                              ("grok", b'{"is_error":true,"result":"model unavailable"}'),
                              ("codex", b'{"type":"turn.failed"}'),
                              ("codex", b'{"type":"turn.completed"}')]:
            with self.subTest(provider=provider, raw=raw), self.assertRaises(ValueError):
                answer(provider, raw, self.root)


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bot = Bot("Creator", "agy", "Write", "test-model")

    async def test_cli_failure_and_recursion(self):
        with patch("bot_picker.runner.command", return_value=([sys.executable, "-c",
                   "import sys; print('invalid model',file=sys.stderr); sys.exit(2)"], b"")):
            result = await run("creator", self.bot, self.root, "hello", "")
            self.assertIn("invalid model", result["error"])
        with patch.dict(os.environ, BOT_PICKER_CHILD="1"):
            result = await run("creator", self.bot, self.root, "hello", "")
            self.assertIn("Nested", result["error"])

    async def test_timeout_and_cancel_clean_up_group(self):
        script = ("import os, signal, time; from pathlib import Path; "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  "Path('pid').write_text(str(os.getpid())); time.sleep(20)")
        for cancel in (False, True):
            with self.subTest(cancel=cancel), patch("bot_picker.runner.command",
                    return_value=([sys.executable, "-c", script], b"")):
                task = asyncio.create_task(run("creator", replace(self.bot, timeout=1),
                                               self.root, "hello", ""))
                pid_file = self.root / "pid"
                async with asyncio.timeout(2):
                    while not pid_file.exists() or not pid_file.read_text():
                        await asyncio.sleep(0.01)
                if cancel:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    self.assertIn("Timed out", (await task)["error"])
                with self.assertRaises(ProcessLookupError):
                    os.killpg(int(pid_file.read_text()), 0)
                pid_file.unlink()


if __name__ == "__main__":
    unittest.main()
