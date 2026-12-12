"""Bounded CLI streaming and persistent, content-free execution diagnostics."""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


MAX_OUTPUT = 16 * 1024 * 1024


class IdleTimeout(TimeoutError):
    pass


def agy_payload(event):
    """Accept a stream result or the legacy, unwrapped response."""
    if event.get("event") == "result" and isinstance(event.get("result"), dict):
        return event["result"]
    if "event" not in event and "status" in event:
        return event
    return None


class Progress:
    def __init__(self, result, cwd, bot):
        home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        self.folder = home / "bot-picker/workers" / result["run_id"]
        self.folder.mkdir(parents=True, mode=0o700)
        self.path = self.folder / "status.json"
        self.started = self.last_activity = time.monotonic()
        self.saved = 0
        self.data = dict(result, cwd=str(cwd), status="running", pid=os.getpid(),
                         timeout=bot.timeout, idle_timeout=bot.idle_timeout,
                         started_at=self.now(), last_activity_at=None, stdout_bytes=0, events=0)
        self.data["progress_path"] = str(self.path)
        if bot.provider == "agy":
            self.data["log_path"] = str(self.folder / "agy.log")
        self.save(force=True)

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def save(self, *, force=False):
        now = time.monotonic()
        if force or now - self.saved >= 1:
            self.data["elapsed_seconds"] = round(now - self.started, 2)
            self.data["idle_seconds"] = round(now - self.last_activity, 2)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.data, ensure_ascii=False) + "\n")
            temp.replace(self.path)
            self.saved = now

    def received(self, size):
        self.last_activity = time.monotonic()
        self.data["last_activity_at"] = self.now()
        self.data["stdout_bytes"] += size

    def event(self, event):
        if not isinstance(event, dict):
            return
        self.data["events"] += 1
        kind = event.get("event") or event.get("type")
        # Provider identifiers only. Never persist text deltas or tool arguments.
        if isinstance(kind, str):
            self.data["last_event"] = kind[:80]
        step = event.get("step_update")
        if isinstance(step, dict):
            for key in ("step_index", "step_type", "state", "tool_name"):
                value = step.get(key)
                if isinstance(value, (str, int)):
                    self.data[key] = value[:120] if isinstance(value, str) else value
        result = event.get("result")
        source = step if isinstance(step, dict) else result if isinstance(result, dict) else event
        conversation = source.get("conversation_id")
        if isinstance(conversation, str):
            self.data["conversation_id"] = conversation[:128]
        init = event.get("init")
        if isinstance(init, dict) and isinstance(init.get("model"), str):
            self.data["reported_model"] = init["model"][:128]

    def finish(self, result):
        for key in ("status", "error_kind", "timeout_kind"):
            if key in result:
                self.data[key] = result[key]
        self.data["finished_at"] = self.now()
        self.save(force=True)

    def diagnostics(self):
        return {key: self.data[key] for key in (
            "progress_path", "log_path", "conversation_id", "reported_model",
            "last_activity_at", "last_event", "step_index", "step_type", "state",
            "tool_name", "events", "stdout_bytes", "elapsed_seconds", "idle_seconds"
        ) if key in self.data}


async def collect(process, stdin, provider, progress, idle_timeout):
    output = bytearray()
    stderr = bytearray()
    protocol_error = None

    def consume(line):
        nonlocal protocol_error
        if not line.strip():
            return
        try:
            event = json.loads(line)
        except ValueError:
            # Drain both pipes first. A failing CLI can print usage on stdout
            # before explaining the failure on stderr.
            protocol_error = "CLI emitted invalid JSON on stdout"
            return
        if not isinstance(event, dict):
            protocol_error = "CLI emitted an unexpected JSON value"
            return
        progress.event(event)
        if provider == "agy":
            if agy_payload(event) is not None:
                output.clear()
                output.extend(line)
        elif event.get("type") in ("error", "turn.failed", "turn.completed"):
            output.extend(line + b"\n")
        if len(output) > MAX_OUTPUT:
            raise ValueError("CLI result exceeds 16 MiB")

    async def read_stdout():
        pending = bytearray()
        while chunk := await process.stdout.read(65536):
            progress.received(len(chunk))
            pending.extend(chunk)
            if provider != "grok":
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending = bytearray(rest)
                    if len(line) > MAX_OUTPUT:
                        raise ValueError("CLI event exceeds 16 MiB")
                    consume(line)
            if len(pending) > MAX_OUTPUT:
                raise ValueError("CLI output exceeds 16 MiB")
            progress.save()
        if provider == "grok":
            output.extend(pending)
        elif pending.strip():
            consume(pending)

    async def read_stderr():
        while chunk := await process.stderr.read(65536):
            stderr.extend(chunk)
            del stderr[:-65536]

    async def write_stdin():
        try:
            process.stdin.write(stdin)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    tasks = [asyncio.create_task(operation()) for operation in
             (read_stdout, read_stderr, write_stdin, process.wait)]
    finished = asyncio.gather(*tasks)
    try:
        while not finished.done():
            remaining = progress.last_activity + idle_timeout - time.monotonic()
            if remaining <= 0:
                raise IdleTimeout(f"No CLI stdout activity for {idle_timeout}s")
            await asyncio.wait([finished], timeout=remaining)
        await finished
        if protocol_error and process.returncode == 0:
            raise ValueError(protocol_error)
        return bytes(output), bytes(stderr)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Retrieve gather's exception as well when cancellation interrupted a pipe.
        if not finished.done():
            finished.cancel()
        await asyncio.gather(finished, return_exceptions=True)


def worker_status(run_id=None):
    home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    root = home / "bot-picker/workers"
    if run_id is not None:
        if str(uuid.UUID(run_id)) != run_id:
            raise ValueError("Invalid worker run ID")
        paths = [root / run_id / "status.json"]
    else:
        paths = sorted(root.glob("*/status.json"), key=lambda p: p.stat().st_mtime,
                       reverse=True)[:20]
    records = []
    now = datetime.now(timezone.utc)
    for path in paths:
        data = json.loads(path.read_text())
        if data["status"] == "running":
            data["elapsed_seconds"] = round((now - datetime.fromisoformat(data["started_at"])).total_seconds(), 2)
            last = data["last_activity_at"] or data["started_at"]
            data["idle_seconds"] = round((now - datetime.fromisoformat(last)).total_seconds(), 2)
        records.append(data)
    return records[0] if run_id is not None else records
