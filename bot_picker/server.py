import asyncio
import signal
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from mcp import types
from mcp.server.fastmcp import Context, FastMCP

from .config import load
from .runner import run, workspace


async def serve(config: Path, key: str):
    server = FastMCP(f"Bot Picker / {key}")
    startup_directory = Path.cwd()

    @server.tool(name=f"run_{key.replace('-', '_')}")
    async def delegate(task: str, cwd: str, ctx: Context, context: str = "") -> dict[str, object]:
        """Run the selected bot and return its final answer. Supply the active project
        directory, the user's task, and any referenced text from the conversation."""
        session = ctx.session
        roots = [startup_directory]
        if session.check_client_capability(types.ClientCapabilities(roots=types.RootsCapability())):
            async with asyncio.timeout(10):
                listed = await session.list_roots()
            roots = []
            for root in listed.roots:
                uri = urlsplit(str(root.uri))
                if uri.scheme == "file" and uri.netloc in ("", "localhost"):
                    roots.append(Path(unquote(uri.path)))
        project = workspace(cwd, roots)
        bot = load(config).get(key)
        if not bot:
            raise ValueError(f"Bot {key} has been removed from the configuration.")
        if bot.sandbox == "workspace-write":
            # The host shell enforces the parent session's actual filesystem policy.
            # A plugin's stdio process may run outside that sandbox.
            return {"status": "requires_host_execution", "bot": key, "cwd": str(project),
                    "argv": [sys.executable, "-I", "-m", "bot_picker.cli", "--config",
                             str(config), "run-write", key],
                    "stdin": {"task": task, "context": context}}
        return await run(key, bot, project, task, context)

    # Let the SDK unwind active requests and terminate CLI process groups on shutdown.
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        await server.run_stdio_async()
    except asyncio.CancelledError:
        pass
