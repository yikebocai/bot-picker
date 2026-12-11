import asyncio
import json
import signal
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from mcp import types
from mcp.server.fastmcp import Context, FastMCP

from .config import registry
from .squad import member_roster, run_squad
from .runner import run, workspace


@dataclass
class HostRun:
    project: Path
    task: str
    context: str
    members: frozenset[str]
    remaining: int
    expires: float
    busy: bool = False


def handoff(config: Path, command: str, key: str, project: Path, task: str, context: str) -> dict:
    return {"status": "requires_host_execution", "cwd": str(project),
            "argv": [sys.executable, "-I", "-m", "bot_picker.cli", "--config", str(config),
                     command, key], "stdin": {"task": task, "context": context}}


async def project_path(cwd: str, ctx: Context, startup: Path) -> Path:
    session = ctx.session
    roots = [startup]
    if session.check_client_capability(types.ClientCapabilities(roots=types.RootsCapability())):
        async with asyncio.timeout(10):
            listed = await session.list_roots()
        roots = []
        for root in listed.roots:
            uri = urlsplit(str(root.uri))
            if uri.scheme == "file" and uri.netloc in ("", "localhost"):
                roots.append(Path(unquote(uri.path)))
    return workspace(cwd, roots)


async def serve(config: Path, key: str):
    server = FastMCP(f"Bot Picker / {key}")
    startup_directory = Path.cwd()
    host_runs: dict[str, HostRun] = {}
    suffix = key.replace("-", "_")

    @server.tool(name=f"run_{suffix}")
    async def delegate(task: str, cwd: str, ctx: Context, context: str = "") -> dict[str, object]:
        """Start the selected bot or squad in the active project. For host_leads,
        the current Codex session chooses members and calls the assignment tool."""
        project = await project_path(cwd, ctx, startup_directory)
        bots, squads = registry(config)
        squad = squads.get(key)
        if squad:
            if squad.leader is None:
                if not task.strip():
                    raise ValueError("Task must contain text.")
                run_id = str(uuid.uuid4())
                host_runs[run_id] = HostRun(project, task, context, frozenset(squad.members),
                                            squad.max_handoffs, time.monotonic() + 3600)
                asyncio.get_running_loop().call_later(3600, host_runs.pop, run_id, None)
                return {"status": "host_leads", "leader": "current Codex session", "squad": key,
                        "run_id": run_id, "roster": member_roster(squad, bots),
                        "instructions": squad.instructions, "remaining_handoffs": squad.max_handoffs,
                        "assignment_tool": f"assign_{suffix}"}
            if all(bots[member].sandbox == "read-only" for member in squad.members):
                return await run_squad(key, squad, bots, project, task, context)
            command = "run-squad"
            identity = {"squad": key}
        else:
            bot = bots.get(key)
            if not bot:
                raise ValueError(f"{key} has been removed from the configuration.")
            if bot.sandbox == "read-only":
                return await run(key, bot, project, task, context)
            command = "run-write"
            identity = {"bot": key}
        # Keep write-capable runs inside the host shell's permission boundary.
        return dict(handoff(config, command, key, project, task, context), **identity)

    if key in registry(config)[1]:
        @server.tool(name=f"assign_{suffix}")
        async def assign(run_id: str, member: str, task: str, ctx: Context,
                         context: str = "") -> dict[str, object]:
            """As the current squad leader, dispatch one assignment to a worker in the roster.
            Supply relevant previous reports in context. For a writer, finish its host handoff."""
            state = host_runs.get(run_id)
            if state is None or state.expires <= time.monotonic():
                raise ValueError("Unknown, expired or exhausted squad run.")
            project = await project_path(str(state.project), ctx, startup_directory)
            bots, squads = registry(config)
            squad = squads.get(key)
            if not squad or squad.leader is not None:
                raise ValueError("This squad is no longer led by the host.")
            if member not in state.members or member not in squad.members:
                raise ValueError(f"{member!r} is outside this squad's roster.")
            if not task.strip():
                raise ValueError("Assignment must contain text.")
            if state.busy or state.remaining < 1:
                raise ValueError("Assignment in progress or handoff budget exhausted.")
            state.busy = True
            state.remaining -= 1
            try:
                brief = json.dumps({"original_task": state.task, "original_context": state.context,
                                    "squad_instructions": squad.instructions, "handoff": context},
                                   ensure_ascii=False)
                bot = bots[member]
                if bot.sandbox == "workspace-write":
                    reply = dict(handoff(config, "run-write", member, project, task, brief), bot=member)
                else:
                    reply = await run(member, bot, project, task, brief)
                return dict(reply, squad=key, squad_run_id=run_id, remaining_handoffs=state.remaining)
            finally:
                state.busy = False
                if not state.remaining:
                    host_runs.pop(run_id, None)

    # Let the SDK unwind active requests and terminate CLI process groups on shutdown.
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        await server.run_stdio_async()
    except asyncio.CancelledError:
        pass
