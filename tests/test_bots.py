import asyncio
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from righty import cli
from righty.config import Bot, load
from righty.runner import answer, command, run, workspace


DEFAULTS = Path(cli.__file__).with_name("defaults.toml")


class BotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "bots.toml"
        cli.seed_instructions(self.config)
        self.config.write_text(DEFAULTS.read_text())
        self.bots = load(self.config)

    def test_registry_and_commands(self):
        for key, bot in self.bots.items():
            with self.subTest(bot=key):
                args, stdin = command(bot, self.root, "literal $(test)", self.root)
                self.assertEqual(args[0], bot.provider)
                if bot.model:
                    self.assertEqual(args[args.index("--model") + 1], bot.model)
                self.assertIsNone(bot.sandbox)
                self.assertNotIn("plan", args)
                if bot.provider == "agy":
                    self.assertIn("--dangerously-skip-permissions", args)
                    self.assertNotIn("--sandbox", args)
                if key == "tasker":
                    self.assertEqual(args[args.index("--permission-mode") + 1], "bypassPermissions")
                    self.assertEqual(args[args.index("--sandbox") + 1], "disabled")
                    self.assertEqual(args[args.index("--reasoning-effort") + 1], "high")
                    self.assertEqual(Path(args[-1]).read_text(), "literal $(test)")
                if key == "coder":
                    self.assertEqual(stdin, b"literal $(test)")
                    self.assertEqual(args[args.index("--model") + 1], "gpt-6.3-astra")
                    self.assertEqual(args[args.index("-c") + 1], 'model_reasoning_effort="high"')
                    self.assertIn("--dangerously-bypass-approvals-and-sandbox", args)
                    self.assertNotIn("--sandbox", args)
                    self.assertIn("plugins", args)

    def test_optional_model_effort_and_executable(self):
        for provider in ("agy", "grok", "codex"):
            with self.subTest(provider=provider):
                config = f'[bots.demo]\nname="Demo"\nprovider="{provider}"\ninstructions="Test"\n'
                self.config.write_text(config)
                args, _ = command(load(self.config)["demo"], self.root, "test", self.root)
                for flag in ("--model", "--effort", "--reasoning-effort", "-c"):
                    self.assertNotIn(flag, args)
                self.config.write_text(config + 'executable="/custom cli/bin/tool"\neffort="low"\n')
                args, _ = command(load(self.config)["demo"], self.root, "test", self.root)
                self.assertEqual(args[0], "/custom cli/bin/tool")
                if provider == "agy":
                    self.assertEqual(args[args.index("--effort") + 1], "low")
                for invalid in ('effort="invalid"', 'effort=1', 'executable="./tool"'):
                    self.config.write_text(config + invalid)
                    with self.assertRaises(ValueError):
                        load(self.config)

    def test_explicit_read_only_modes(self):
        for bot in self.bots.values():
            with self.subTest(provider=bot.provider):
                args, _ = command(replace(bot, sandbox="read-only"), self.root, "task", self.root)
                self.assertIn("--sandbox", args)
                self.assertIn("read-only" if bot.provider == "codex" else "plan", args)
                for bypass in ("--dangerously-bypass-approvals-and-sandbox",
                               "--dangerously-skip-permissions", "bypassPermissions"):
                    self.assertNotIn(bypass, args)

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
                markets.append({"name": "righty", "root": str(root)})
            elif args[0] == "list":
                return {"installed": list(installed.values())}
            elif args[0] == "add":
                key = args[1].split("@")[0]
                manifest = json.loads((root/"plugins"/key/".codex-plugin/plugin.json").read_text())
                additions.append(key)
                installed[key] = dict(name=key, version=manifest["version"], enabled=True,
                                      marketplaceName="righty")
            elif args[0] == "remove":
                del installed[args[1].split("@")[0]]
            else:
                self.fail(args)

        original = self.config.read_text()
        with patch.object(cli, "codex", side_effect=codex):
            cli.sync(self.config, root)
            cli.sync(self.config, root)
            marketplace = json.loads((root / ".agents/plugins/marketplace.json").read_text())
            self.assertEqual(marketplace["name"], "righty")
            self.assertEqual(marketplace["interface"]["displayName"], "Righty")
            servers = json.loads((root / "plugins/coder/.mcp.json").read_text())["mcpServers"]
            self.assertIn("righty.cli", servers["righty-coder"]["args"])
            self.assertCountEqual(additions, [*self.bots, "studio", "wechat-article"])
            initial = len(additions)
            self.config.write_text(original.replace('name = "Coder"', 'name = "Code Inspector"') +
                                   '\n[bots.writer]\nname="Writer"\nprovider="codex"\ninstructions="Write."')
            cli.sync(self.config, root)
            self.assertCountEqual(additions[initial:], ["coder", "writer"])
            self.config.write_text(original)
            cli.sync(self.config, root)
            self.assertNotIn("writer", installed)

    def test_upgrade_keeps_config_and_state_paths(self):
        old_config = self.root / ".config/bot-picker/bots.toml"
        old_config.parent.mkdir(parents=True)
        old_config.write_text("original")
        state_home = self.root / "state"
        old_run = state_home / "bot-picker/runs/example/state.json"
        old_run.parent.mkdir(parents=True)
        old_run.write_text("saved")
        with patch.object(Path, "home", return_value=self.root), patch.dict(
            os.environ, XDG_STATE_HOME=str(state_home), XDG_DATA_HOME=str(self.root / "data")
        ), patch.object(cli, "sync") as sync:
            for command in ("righty", "bots"):
                with patch.object(sys, "argv", [command, "sync"]):
                    cli.main()
                sync.assert_called_with(old_config, self.root / "data/righty")
        self.assertEqual((self.root / ".config/righty/bots.toml").read_text(), "original")
        self.assertEqual((state_home / "righty/runs/example/state.json").resolve(), old_run)

    def test_upgrade_respects_existing_righty_directory(self):
        (self.root / "bot-picker").mkdir()
        current = self.root / "righty"
        current.mkdir()
        cli.link_previous_install(self.root)
        self.assertFalse(current.is_symlink())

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
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=tmp.name))
        os.environ.pop("RIGHTY_CHILD", None)
        self.bot = Bot("Creator", "agy", "Write", "test-model")

    async def test_cli_failure_and_recursion(self):
        with patch("righty.runner.command", return_value=([sys.executable, "-c",
                   "import sys; print('invalid model',file=sys.stderr); sys.exit(2)"], b"")):
            result = await run("creator", self.bot, self.root, "hello", "")
            self.assertIn("invalid model", result["error"])
        with patch.dict(os.environ, RIGHTY_CHILD="1"):
            result = await run("creator", self.bot, self.root, "hello", "")
            self.assertIn("Nested", result["error"])

    async def test_agy_sends_large_multiline_prompt_as_one_stdin_message(self):
        binary = self.root / "agy"
        binary.write_text("#!" + sys.executable + """
import json, sys
assert "--dangerously-skip-permissions" in sys.argv and "-p" not in sys.argv
for flag in ("--input-format", "--output-format"):
    assert sys.argv[sys.argv.index(flag) + 1] == "stream-json"
message, = sys.stdin.readlines()
event = json.loads(message)
assert event["event"] == "user"
prompt = event["message"]["content"]
assert prompt.startswith("Write\\n\\nTask:\\n") and prompt.endswith("END")
print(json.dumps({"event": "init"}))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": str(len(prompt))}}))
""")
        binary.chmod(0o700)
        body = "中文\n" * 180_000 + "END"
        with patch.dict(os.environ, PATH=str(self.root)):
            result = await run("creator", self.bot, self.root, body, "")
        self.assertEqual(result["text"], str(len("Write\n\nTask:\n" + body)))

    async def test_agy_permission_diagnostics_on_clean_and_error_exits(self):
        envelope = {"status": "SUCCESS", "response": "", "denied_actions": [
            {"action": "command", "display_name": "example with private arguments"}]}
        for code in (0, 1):
            stdout = json.dumps({"event": "result", "result": envelope})
            cmd = [sys.executable, "-c", f"import sys;print({stdout!r});sys.exit({code})"]
            with self.subTest(code=code), patch("righty.runner.command", return_value=(cmd, b"")):
                result = await run("creator", self.bot, self.root, "review", "")
                self.assertEqual(result["error_kind"], "permission_denied")
                self.assertIn("command", result["error"])
                self.assertNotIn("private", result["error"])

    async def test_streamed_failures_preserve_cli_diagnostics(self):
        for provider in ("agy", "codex"):
            with self.subTest(provider=provider):
                script = "import sys;print('usage');print('invalid option',file=sys.stderr);sys.exit(2)"
                with patch("righty.runner.command", return_value=([sys.executable, "-c", script], b"")):
                    result = await run("worker", replace(self.bot, provider=provider), self.root, "check", "")
                self.assertIn("exited 2: invalid option", result["error"])
        for event in ({"type": "turn.failed", "error": {"message": "model unavailable"}},
                      {"type": "error", "message": "model unavailable"}):
            for code in (0, 1):
                with self.subTest(event=event, code=code):
                    cmd = [sys.executable, "-c", f"print({json.dumps(event)!r});exit({code})"]
                    with patch("righty.runner.command", return_value=(cmd, b"")):
                        result = await run("coder", replace(self.bot, provider="codex"), self.root, "check", "")
                    self.assertIn("model unavailable", result["error"])

    async def test_agy_keeps_final_result_through_cleanup_events(self):
        events = [{"event": "result", "result": {"status": "SUCCESS", "response": "done"}},
                  {"event": "cleanup", "status": "done"}]
        stdout = "\n".join(map(json.dumps, events))
        cmd = [sys.executable, "-c", f"print({stdout!r})"]
        with patch("righty.runner.command", return_value=(cmd, b"")):
            result = await run("creator", self.bot, self.root, "check", "")
        self.assertEqual(result["text"], "done")

    async def test_timeout_and_cancel_clean_up_group(self):
        script = ("import os, signal, time; from pathlib import Path; "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  "Path('pid').write_text(str(os.getpid())); time.sleep(20)")
        for cancel in (False, True):
            with self.subTest(cancel=cancel), patch("righty.runner.command",
                    return_value=([sys.executable, "-c", script], b"")):
                task = asyncio.create_task(run("creator", replace(self.bot, timeout=1),
                                               self.root, "hello", ""))
                pid_file = self.root / "pid"
                async with asyncio.timeout(2):
                    while not pid_file.exists() or not pid_file.read_text():
                        await asyncio.sleep(0.01)
                if cancel:
                    task.cancel()
                    await asyncio.sleep(.05)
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
