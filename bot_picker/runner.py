import asyncio
import json
import os
import re
import signal
import tempfile
import uuid
from pathlib import Path

import anyio

from .config import Bot
from .progress import IdleTimeout, Progress, agy_payload, collect


def workspace(directory: str, roots: list[Path]) -> Path:
    path = Path(directory)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Pass the absolute path of the active project or worktree.")
    path = path.resolve()
    if not any(root != Path("/") and path.is_relative_to(root.resolve()) for root in roots):
        raise ValueError("Working directory is outside this MCP session's project roots.")
    return path


def command(bot: Bot, cwd: Path, prompt: str, temp: Path) -> tuple[list[str], bytes]:
    executable = bot.executable or bot.provider
    model = ["--model", bot.model] if bot.model else []
    if bot.provider == "agy":
        effort = ["--effort", bot.effort] if bot.effort else []
        message = {"event": "user", "message": {"content": prompt}}
        stdin = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        permissions = ["--mode", "plan", "--sandbox"] if bot.sandbox else ["--dangerously-skip-permissions"]
        return [executable, *permissions,
                *model, *effort, "--input-format", "stream-json", "--output-format", "stream-json"], stdin
    if bot.provider == "grok":
        prompt_file = temp / "prompt"
        prompt_file.write_text(prompt)
        effort = ["--reasoning-effort", bot.effort] if bot.effort else []
        permissions = (["--permission-mode", "plan", "--sandbox", "enabled"] if bot.sandbox else
                       ["--permission-mode", "bypassPermissions", "--sandbox", "disabled"])
        return [executable, *permissions, "--no-subagents",
                *model, *effort, "--output-format", "json", "--prompt-file", str(prompt_file)], b""
    effort = ["-c", f'model_reasoning_effort="{bot.effort}"'] if bot.effort else []
    permissions = (["-c", 'approval_policy="never"', "--sandbox", bot.sandbox] if bot.sandbox else
                   ["--dangerously-bypass-approvals-and-sandbox"])
    return [executable, "exec", "-C", str(cwd), "--ephemeral", "--skip-git-repo-check",
            "--disable", "plugins", "--disable", "apps", *permissions,
            *model, *effort, "--json", "-o", str(temp / "final"), "-"], prompt.encode()


def structured_command(args: list[str], provider: str, schema: dict, temp: Path,
                       *, grok_disable_tools: bool = False) -> list[str]:
    if provider == "grok":
        # Cursor-managed inference rejects --json-schema. Research can still use tools.
        system = "Return exactly one JSON object matching this schema. " + json.dumps(schema)
        tools = ["--tools", ""] if grok_disable_tools else []
        return [args[0], *tools, "--system-prompt", system, *args[1:]]
    if provider == "codex":
        file = temp / "schema.json"
        file.write_text(json.dumps(schema))
        return [*args[:-1], "--output-schema", str(file), args[-1]]
    return [args[0], "--json-schema", json.dumps(schema), *args[1:]]


class AgyPermissionDenied(ValueError):
    pass


def agy_result(raw: bytes) -> dict:
    for line in reversed(raw.splitlines()):
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Unexpected Antigravity event")
        payload = agy_payload(event)
        if payload is not None:
            return payload
    raise ValueError("Antigravity exited without a final result event")


def check_agy_permissions(data: dict):
    denied = data.get("denied_actions")
    if not denied:
        return
    # display_name may include the entire shell command. Only return action identifiers.
    actions = set()
    if isinstance(denied, list):
        for item in denied:
            action = item.get("action") if isinstance(item, dict) else None
            if isinstance(action, str) and re.fullmatch(r"[\w.-]{1,64}", action):
                actions.add(action)
    names = ", ".join(sorted(actions)) or "tool"
    raise AgyPermissionDenied(f"Antigravity denied {names} in non-interactive mode. "
                              "Check the project's tool permissions or supply the required material.")


def codex_error(events):
    # A transient error can be followed by a successful turn. Only use these
    # messages when the exit code or the terminal events establish failure.
    for kind in ("turn.failed", "error"):
        for event in reversed(events):
            if event.get("type") != kind:
                continue
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            message = message or event.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()[:500]
    return None


def answer(provider: str, raw: bytes, temp: Path, *, structured: bool = False) -> tuple[str, str | None]:
    model = None
    if provider == "codex":
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if any(event.get("type") == "turn.failed" for event in events):
            raise ValueError(codex_error(events) or "Codex reported a failed turn")
        if not any(event.get("type") == "turn.completed" for event in events):
            raise ValueError(codex_error(events) or "Codex did not report a completed turn")
        final = temp / "final"
        text = final.read_text() if final.is_file() else ""
    else:
        data = agy_result(raw) if provider == "agy" else json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Unexpected CLI response")
        if provider == "agy":
            text = data.get("response")
            payload = (data.get("structured_output") or data.get("structuredOutput")) if structured else None
            if data.get("status") != "SUCCESS" or not (payload or (isinstance(text, str) and text.strip())):
                check_agy_permissions(data)
            if data.get("status") != "SUCCESS":
                raise ValueError(str(data.get("error") or data.get("status") or "Antigravity failed"))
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


async def stop_group(launch):
    # Cancellation can arrive between fork and the subprocess transport
    # becoming ready. Keep ownership until we have its process group ID.
    process = await launch
    # A child may outlive the group leader and keep a pipe open.
    try:
        os.killpg(process.pid, signal.SIGTERM)
        await asyncio.sleep(0.15)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    # Cancelled collectors may leave a paused pipe with buffered data. Drain
    # it so the subprocess transport can close and wake process.wait().
    try:
        async with asyncio.timeout(1):
            for stream in (process.stdout, process.stderr):
                while await stream.read(65536):
                    pass
    except TimeoutError:
        # A detached descendant can retain the pipe after this group exits.
        pass
    await process.wait()


async def cleanup_group(launch):
    # MCP cancellation uses AnyIO scopes. Host signals and repeated Task.cancel()
    # can also interrupt an await directly, including during the TERM grace period.
    with anyio.CancelScope(shield=True):
        cleanup = asyncio.create_task(stop_group(launch))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError


async def run(key: str, bot: Bot, cwd: Path, task: str, context: str,
              *, schema: dict | None = None, grok_disable_tools: bool = False) -> dict:
    result = {"run_id": str(uuid.uuid4()), "bot": key, "provider": bot.provider,
              "requested_model": bot.model or None, "requested_effort": bot.effort or None}
    progress = None
    try:
        if os.environ.get("BOT_PICKER_CHILD"):
            raise ValueError("Nested Bot Picker calls are disabled.")
        if not task.strip():
            raise ValueError("Task must contain text.")
        prompt = f"{bot.instructions}\n\nTask:\n{task}"
        if context:
            prompt += f"\n\nContext from the current conversation:\n{context}"
        progress = Progress(result, cwd, bot)
        with tempfile.TemporaryDirectory(prefix="bot-picker-") as directory:
            temp = Path(directory)
            args, stdin = command(bot, cwd, prompt, temp)
            if bot.provider == "agy":
                args += ["--log-file", progress.data["log_path"], "--add-dir", str(cwd),
                         "--print-timeout", f"{bot.timeout}s"]
            if schema is not None:
                args = structured_command(args, bot.provider, schema, temp, grok_disable_tools=grok_disable_tools)
            env = dict(os.environ, BOT_PICKER_CHILD="1")
            launch = asyncio.create_task(asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd, start_new_session=True))
            try:
                process = await asyncio.shield(launch)
                async with asyncio.timeout(bot.timeout):
                    stdout, stderr = await collect(process, stdin, bot.provider, progress, bot.idle_timeout)
            finally:
                await cleanup_group(launch)
            if process.returncode:
                # Return the error diagnostic, never a full trace or provider event stream.
                lines = stderr.decode(errors="replace").strip().splitlines()
                diagnostic = lines[-1][:500] if lines else "no diagnostic from CLI"
                if bot.provider == "codex":
                    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
                    diagnostic = codex_error(events) or diagnostic
                if stdout and bot.provider in {"agy", "grok"}:
                    try:
                        error = agy_result(stdout) if bot.provider == "agy" else json.loads(stdout)
                        if isinstance(error, dict):
                            diagnostic = str(error.get("error") or error.get("result") or diagnostic)[:500]
                    except ValueError:
                        pass
                    else:
                        if bot.provider == "agy":
                            check_agy_permissions(error)
                raise ValueError(f"{bot.provider} exited {process.returncode}: {diagnostic}")
            text, model = answer(bot.provider, stdout, temp, structured=schema is not None)
            result.update(status="completed", text=text,
                          reported_model=model or progress.data.get("reported_model"))
    except AgyPermissionDenied as exc:
        result.update(status="error", error_kind="permission_denied", error=str(exc))
    except IdleTimeout as exc:
        result.update(status="error", error_kind="timeout", timeout_kind="idle", error=str(exc))
    except TimeoutError:
        result.update(status="error", error_kind="timeout", timeout_kind="total",
                      error=f"Timed out after {bot.timeout}s (total execution limit)")
    except (ValueError, OSError) as exc:
        result.update(status="error", error=str(exc))
    except asyncio.CancelledError:
        result.update(status="interrupted")
        raise
    finally:
        if progress is not None:
            progress.finish(result)
            result.update(progress.diagnostics())
    return result
