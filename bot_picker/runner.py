import asyncio
import json
import os
import signal
import tempfile
import uuid
from pathlib import Path

import anyio

from .config import Bot


def workspace(directory: str, roots: list[Path]) -> Path:
    path = Path(directory)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Pass the absolute path of the active project or worktree.")
    path = path.resolve()
    if not any(root != Path("/") and path.is_relative_to(root.resolve()) for root in roots):
        raise ValueError("Working directory is outside this MCP session's project roots.")
    return path


def command(bot: Bot, cwd: Path, prompt: str, temp: Path) -> tuple[list[str], bytes]:
    model = ["--model", bot.model] if bot.model else []
    if bot.provider == "agy":
        return ["agy", "--mode", "plan", "--sandbox",
                *model, "--output-format", "json", "-p", prompt], b""
    if bot.provider == "grok":
        prompt_file = temp / "prompt"
        prompt_file.write_text(prompt)
        effort = ["--reasoning-effort", bot.effort] if bot.effort else []
        return ["grok", "--permission-mode", "plan", "--sandbox", "enabled", "--no-subagents",
                *model, *effort, "--output-format", "json", "--prompt-file", str(prompt_file)], b""
    return ["codex", "exec", "-C", str(cwd), "--ephemeral", "--skip-git-repo-check",
            "--disable", "plugins", "--disable", "apps", "-c", 'approval_policy="never"',
            "--sandbox", bot.sandbox, *model, "--json", "-o", str(temp / "final"), "-"], prompt.encode()


def structured_command(args: list[str], provider: str, schema: dict, temp: Path) -> list[str]:
    if provider == "grok":
        # Cursor-managed inference rejects --json-schema. Research can still use tools.
        system = "Return exactly one JSON object matching this schema. " + json.dumps(schema)
        tools = ["--tools", ""] if "action" in schema.get("properties", {}) else []
        return [args[0], *tools, "--system-prompt", system, *args[1:]]
    if provider == "codex":
        file = temp / "schema.json"
        file.write_text(json.dumps(schema))
        return [*args[:-1], "--output-schema", str(file), args[-1]]
    return [args[0], "--json-schema", json.dumps(schema), *args[1:]]


def answer(provider: str, raw: bytes, temp: Path, *, structured: bool = False) -> tuple[str, str | None]:
    model = None
    if provider == "codex":
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if any(event.get("type") == "turn.failed" for event in events):
            raise ValueError("Codex reported a failed turn")
        if not any(event.get("type") == "turn.completed" for event in events):
            raise ValueError("Codex did not report a completed turn")
        final = temp / "final"
        text = final.read_text() if final.is_file() else ""
    else:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Unexpected CLI response")
        if provider == "agy":
            if data.get("status") != "SUCCESS":
                raise ValueError(str(data.get("error") or data.get("status") or "Antigravity failed"))
            text = data.get("response")
            if not text and not data.get("structured_output") and not data.get("structuredOutput") and data.get("denied_actions"):
                raise ValueError("Antigravity reported denied actions and returned no final answer. "
                                 "Narrow the task or supply the source material.")
        else:
            if data.get("is_error") or data.get("subtype") != "success":
                raise ValueError(str(data.get("result") or "Grok failed"))
            text = data.get("result")
            usage = data.get("modelUsage", {})
            if isinstance(usage, dict) and len(usage) == 1:
                model = next(iter(usage))
        if structured:
            payload = data.get("structured_output") or data.get("structuredOutput") or text
            text = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else payload
        model = data.get("model") or model
    if not isinstance(text, str) or not text.strip():
        raise ValueError("CLI returned no final answer")
    return text.strip(), model


async def stop_group(process: asyncio.subprocess.Process):
    # A child may outlive the group leader and keep a pipe open.
    try:
        os.killpg(process.pid, signal.SIGTERM)
        await asyncio.sleep(0.15)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.wait()


async def run(key: str, bot: Bot, cwd: Path, task: str, context: str,
              *, schema: dict | None = None) -> dict:
    result = {"run_id": str(uuid.uuid4()), "bot": key, "provider": bot.provider,
              "requested_model": bot.model or None}
    try:
        if os.environ.get("BOT_PICKER_CHILD"):
            raise ValueError("Nested Bot Picker calls are disabled.")
        if not task.strip():
            raise ValueError("Task must contain text.")
        prompt = f"{bot.instructions}\n\nTask:\n{task}"
        if context:
            prompt += f"\n\nContext from the current conversation:\n{context}"
        with tempfile.TemporaryDirectory(prefix="bot-picker-") as directory:
            temp = Path(directory)
            args, stdin = command(bot, cwd, prompt, temp)
            if schema is not None:
                args = structured_command(args, bot.provider, schema, temp)
            env = dict(os.environ, BOT_PICKER_CHILD="1")
            process = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd, start_new_session=True)
            try:
                async with asyncio.timeout(bot.timeout):
                    stdout, stderr = await process.communicate(stdin)
            finally:
                with anyio.CancelScope(shield=True):
                    await stop_group(process)
            if process.returncode:
                # Return the error diagnostic, never a full trace or provider event stream.
                lines = stderr.decode(errors="replace").strip().splitlines()
                diagnostic = lines[-1][:500] if lines else "no diagnostic from CLI"
                if stdout and bot.provider in {"agy", "grok"}:
                    try:
                        error = json.loads(stdout)
                        if isinstance(error, dict):
                            diagnostic = str(error.get("error") or error.get("result") or diagnostic)[:500]
                    except ValueError:
                        pass
                raise ValueError(f"{bot.provider} exited {process.returncode}: {diagnostic}")
            text, model = answer(bot.provider, stdout, temp, structured=schema is not None)
            return dict(result, status="completed", text=text, reported_model=model)
    except TimeoutError:
        return dict(result, status="error", error_kind="timeout", error=f"Timed out after {bot.timeout}s")
    except (ValueError, OSError) as exc:
        return dict(result, status="error", error=str(exc))
