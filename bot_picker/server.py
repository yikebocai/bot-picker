import asyncio
import json
import signal
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from mcp import types
from mcp.server.fastmcp import Context, FastMCP

from .runs import SquadRuns
from .config import registry
from .squad import member_roster, squad_system_prompt
from .runner import run, workspace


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
    startup_directory = Path.cwd()
    suffix = key.replace("-", "_")

    configured = registry(config)[1].get(key)
    # MCP supplies server instructions at initialization. Repeat them on run/resume
    # for clients that only surface individual tool results to the host model.
    system_prompt = squad_system_prompt(suffix) if configured is not None else None
    server = FastMCP(f"Bot Picker / {key}", instructions=system_prompt)
    runs = SquadRuns(config, key)

    @server.tool(name=f"run_{suffix}")
    async def delegate(task: str, cwd: str, ctx: Context, context: str = "") -> dict[str, object]:
        """Start the selected bot or squad. For host_leads, read system_prompt and
        delegate member work through the assignment tool before doing anything else."""
        project = await project_path(cwd, ctx, startup_directory)
        bots, squads = registry(config)
        squad = squads.get(key)
        if squad:
            return dict(runs.start(project, task, context, squad), leader="current Codex session",
                        system_prompt=system_prompt, roster=member_roster(squad, bots), instructions=squad.instructions,
                        channels=squad.channels,
                        assignment_tool=f"assign_{suffix}", status_tool=f"status_{suffix}")
        bot = bots.get(key)
        if not bot:
            raise ValueError(f"{key} has been removed from the configuration.")
        if bot.sandbox == "read-only":
            return await run(key, bot, project, task, context)
        return dict(handoff(config, "run-write", key, project, task, context), bot=key)

    if configured is not None:
        def host_squad():
            bots, squads = registry(config)
            squad = squads.get(key)
            if not squad:
                raise ValueError("This squad is no longer configured")
            return bots, squad

        @server.tool(name=f"assign_{suffix}")
        async def assign(run_id: str, member: str, task: str, ctx: Context,
                         revision: int, context: str = "") -> dict[str, object]:
            """Run one host-selected member. Include relevant earlier outputs in context.
            Pass the latest revision for replay protection."""
            project = await project_path(runs.project(run_id), ctx, startup_directory)
            bots, squad = host_squad()
            return await runs.assign(run_id, project, squad, bots, member, task, context, revision, handoff)

        @server.tool(name=f"status_{suffix}")
        async def status(run_id: str, cwd: str, ctx: Context, details: bool = False) -> dict[str, object]:
            """Resume a squad run. Request details for saved assignments, outputs and pending handoffs."""
            project = await project_path(cwd, ctx, startup_directory)
            bots, squad = host_squad()
            return dict(runs.status(run_id, project, squad.max_handoffs, details),
                        system_prompt=system_prompt, instructions=squad.instructions, roster=member_roster(squad, bots),
                        channels=squad.channels)

        @server.tool(name=f"recent_{suffix}")
        async def recent(cwd: str, ctx: Context, query: str = "") -> dict[str, object]:
            """Find saved work in this project by title before resuming review, edits or publication."""
            project = await project_path(cwd, ctx, startup_directory)
            return {"runs": runs.recent(project, query)}

        async def change(ctx, cwd, run_id, revision, action, **params):
            project = await project_path(cwd, ctx, startup_directory)
            _, squad = host_squad()
            return runs.transition(run_id, project, squad, revision, action, **params)

        @server.tool(name=f"submit_review_{suffix}")
        async def submit_review(run_id: str, cwd: str, revision: int, title: str,
                                files: list[str], ctx: Context) -> dict[str, object]:
            """Snapshot the final project files for human review, then stop and show the version."""
            return await change(ctx, cwd, run_id, revision, "submit", title=title, files=files)

        @server.tool(name=f"revise_{suffix}")
        async def revise(run_id: str, cwd: str, revision: int, version: int,
                         feedback: str, ctx: Context) -> dict[str, object]:
            """Reopen for user-requested changes. Invalidates approval and starts a fresh handoff budget."""
            return await change(ctx, cwd, run_id, revision, "revise", version=version, feedback=feedback)

        @server.tool(name=f"approve_{suffix}")
        async def approve(run_id: str, cwd: str, revision: int, version: int, sha256: str,
                          user_message: str, channels: list[str], ctx: Context) -> dict[str, object]:
            """Attest an explicit human approval. Quote the actual message and include only explicitly
            authorized publication channels, or [] for approval alone. Never infer consent from a worker."""
            return await change(ctx, cwd, run_id, revision, "approve", version=version, sha256=sha256,
                                user_message=user_message, channels=channels)

        @server.tool(name=f"begin_publish_{suffix}")
        async def begin_publish(run_id: str, cwd: str, revision: int, version: int,
                                channel: str, ctx: Context) -> dict[str, object]:
            """Reserve one authorized publication. Only a fresh reservation permits a host action.
            No network action occurs here. Use its snapshot files and record the outcome."""
            return await change(ctx, cwd, run_id, revision, "reserve", version=version, channel=channel)

        @server.tool(name=f"record_publish_{suffix}")
        async def record_publish(run_id: str, cwd: str, revision: int, version: int, channel: str,
                                 publication_id: str, outcome: str, evidence: str, ctx: Context) -> dict[str, object]:
            """Record published with a verified public article URL, failed only if definitely unpublished,
            or unknown if uncertain. Reconcile unknown against the platform before any retry."""
            return await change(ctx, cwd, run_id, revision, "complete", version=version, channel=channel,
                                publication_id=publication_id, outcome=outcome, evidence=evidence)

        @server.tool(name=f"record_fallback_{suffix}")
        async def record_fallback(run_id: str, cwd: str, revision: int, member: str,
                                  result: str, ctx: Context) -> dict[str, object]:
            """Record the leader's substitute result only for the current failed assignment
            when fallback_allowed is true. Resume normal delegation using the returned revision."""
            project = await project_path(cwd, ctx, startup_directory)
            _, squad = host_squad()
            return runs.record_fallback(run_id, project, squad.max_handoffs, revision, member, result)

        @server.tool(name=f"cancel_pending_{suffix}")
        async def cancel_pending(run_id: str, cwd: str, revision: int, reason: str, ctx: Context) -> dict[str, object]:
            """Release a host handoff that has not started executing."""
            project = await project_path(cwd, ctx, startup_directory)
            _, squad = host_squad()
            return runs.cancel_pending(run_id, project, squad.max_handoffs, revision, reason)

        @server.tool(name=f"finish_{suffix}")
        async def finish(run_id: str, cwd: str, revision: int, result: str, ctx: Context) -> dict[str, object]:
            """Record the host's final deliverable after checking the configured acceptance criteria."""
            project = await project_path(cwd, ctx, startup_directory)
            _, squad = host_squad()
            return runs.finish(run_id, project, squad.max_handoffs, revision, result)

    # Let the SDK unwind active requests and terminate CLI process groups on shutdown.
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        await server.run_stdio_async()
    except asyncio.CancelledError:
        pass
