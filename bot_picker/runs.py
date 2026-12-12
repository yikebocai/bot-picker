"""Checkpoints for single assignments chosen by the host Codex session."""
import fcntl
import json
import os
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import delivery
from .runner import run
from .squad import MEMBER_INSTRUCTIONS, squad_member


def save(path, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(state, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(path)


def recovery(state):
    """Only adjacent, distinct worker errors on one assignment permit a substitution."""
    attempts = state["attempts"]
    ids = set()
    fields = {}
    if state["status"] == "blocked" and attempts:
        last = attempts[-1]
        member, task = last.get("bot"), last.get("task")
        if member and task:
            for attempt in reversed(attempts):
                worker_id = attempt.get("worker_run_id")
                if (attempt["status"] != "error" or not worker_id or worker_id in ids
                        or attempt.get("bot") != member or attempt.get("task") != task):
                    break
                ids.add(worker_id)
            if ids:
                fields["failed_assignment"] = {"member": member, "task": task}
    return dict(fields, consecutive_failures=len(ids), fallback_allowed=len(ids) >= 2)


def revision_of(state):
    return len(state["attempts"]) + state.get("delivery_changes", 0)


def snapshot(state, limit, details=False):
    attempts = state["attempts"]
    used = sum(a["status"] == "completed" for a in attempts)
    round_used = sum(a["status"] == "completed" for a in attempts[state.get("round_start", 0):])
    result = dict(run_id=state["run_id"], revision=revision_of(state), status=state["status"],
                  completed_handoffs=used, remaining_handoffs=max(0, limit - round_used),
                  failed_attempts=sum(a["status"] in ("error", "interrupted") for a in attempts),
                  leader_fallbacks=sum(a["status"] == "leader_fallback" for a in attempts),
                  **recovery(state))
    if state.get("versions"):
        result["latest"] = state["versions"][-1]
        if details:
            result["versions"] = state["versions"]
        if state.get("feedback"):
            result["feedback"] = state["feedback"]
    if result["status"] == "blocked" and state.get("error") == "Handoff budget exhausted" and round_used < limit:
        result["status"] = "ready"
    if result["status"] == "blocked":
        result["error"] = state.get("error") or (attempts[-1].get("error") if attempts else None)
    if details:
        result.update(task=state["task"], context=state["context"], attempts=attempts)
        # Legacy article checkpoints kept deliverables separately by stage.
        for field in ("outputs", "superseded", "preview_url"):
            if field in state:
                result[field] = state[field]
        if "stage" in state:
            result["legacy_stage"] = state["stage"]
    if "result" in state:
        result["result"] = state["result"]
    return result


def require_revision(state, revision):
    current = revision_of(state)
    if type(revision) is not int or revision != current:
        raise ValueError(f"Invalid squad revision {revision}, expected {current}. Check the run status.")


def pending_reply(state, remaining):
    attempt = state["attempts"][-1]
    return dict(attempt["handoff"], bot=attempt["bot"], squad_run_id=state["run_id"],
                revision=revision_of(state), remaining_handoffs=remaining)


class SquadRuns:
    def __init__(self, config, key, directory=None):
        self.config = config
        self.key = key
        home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        self.directory = directory or home / "bot-picker"

    def start(self, project, task, context, squad):
        if not task.strip():
            raise ValueError("Squad task must contain text")
        run_id = str(uuid.uuid4())
        folder = self.directory / "runs" / run_id
        folder.mkdir(mode=0o700, parents=True)
        state = dict(run_id=run_id, project=str(project), squad=self.key, config=str(self.config),
                     members=squad.members, status="host_leads", task=task, context=context, attempts=[])
        if squad.channels:
            state["review_required"] = True
        save(folder / "state.json", state)
        return snapshot(state, squad.max_handoffs)

    def path(self, run_id):
        if str(uuid.UUID(run_id)) != run_id:
            raise ValueError("Invalid run ID")
        for subdir in ("runs", "articles"):
            path = self.directory / subdir / run_id / "state.json"
            if path.is_file():
                return path
        raise ValueError("Unknown squad run")

    def read(self, path):
        state = json.loads(path.read_text())
        if (state["squad"], state["config"]) != (self.key, str(self.config)):
            raise ValueError("Run belongs to another squad or configuration")
        return state

    def project(self, run_id):
        return self.read(self.path(run_id))["project"]

    def checked(self, path, project):
        state = self.read(path)
        if state["project"] != str(project):
            raise ValueError("Run belongs to another project")
        return state

    @contextmanager
    def locked(self, run_id, project):
        path = self.path(run_id)
        with (path.parent / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.checked(path, project)
            if state["status"] == "running":
                state["attempts"][-1].update(status="interrupted", error="Worker was interrupted")
                state["status"] = "blocked"
                save(path, state)
            yield path, state

    def status(self, run_id, project, limit, details=False):
        try:
            with self.locked(run_id, project) as (_, state):
                return snapshot(state, limit, details)
        except BlockingIOError:
            return snapshot(self.checked(self.path(run_id), project), limit, details)

    def recent(self, project, query=""):
        matches = []
        paths = (self.directory / "runs").glob("*/state.json")
        for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                state = self.checked(path, project)
            except ValueError:
                continue
            version = state.get("versions", [{}])[-1]
            title = version.get("title") or state["task"][:140]
            if query.casefold() in title.casefold():
                matches.append(dict(run_id=state["run_id"], title=title, status=state["status"],
                                    version=version.get("version"), revision=revision_of(state)))
            if len(matches) >= 20:
                break
        return matches

    def transition(self, run_id, project, squad, revision, action, **params):
        if os.environ.get("BOT_PICKER_CHILD"):
            raise ValueError("Only the host may manage review or publication")
        with self.locked(run_id, project) as (path, state):
            require_revision(state, revision)
            if state["status"] in ("completed", "awaiting_host"):
                raise ValueError("Run closed or awaiting host execution")
            if action == "submit":
                delivery.submit(state, path.parent, **params)
            elif action == "revise":
                delivery.revise(state, **params)
            elif action == "approve":
                delivery.approve(state, path.parent, squad, **params)
            elif action == "reserve":
                reservation = delivery.reserve(state, path.parent, squad, **params)
            elif action == "complete":
                delivery.complete(state, **params)
            else:
                raise ValueError("Unknown delivery action")
            state["delivery_changes"] = state.get("delivery_changes", 0) + 1
            save(path, state)
            result = snapshot(state, squad.max_handoffs)
            if action == "reserve":
                result["reservation"] = reservation
            return result

    async def assign(self, run_id, project, squad, bots, member, task, context, revision, handoff):
        if type(revision) is not int or revision < 0:
            raise ValueError("Pass the nonnegative revision from the squad run")
        try:
            with self.locked(run_id, project) as (path, state):
                current = snapshot(state, squad.max_handoffs)
                if revision < current["revision"]:
                    if state["status"] == "awaiting_host" and revision == current["revision"] - 1:
                        pending = state["attempts"][-1]
                        brief = json.loads(pending["handoff"]["stdin"]["context"])
                        if (member, task, context) != (pending["bot"], pending["task"], brief["handoff"]):
                            raise ValueError("Request differs from the pending assignment. Check the run status.")
                        return pending_reply(state, current["remaining_handoffs"])
                    return current
                require_revision(state, revision)
                if member not in squad.members or not task.strip():
                    raise ValueError("Choose a roster member and supply a concrete assignment")
                if state.get("versions") and not state.get("feedback"):
                    raise ValueError("Open a revision with user feedback before assigning work")
                if state["status"] in ("completed", "awaiting_host") or not current["remaining_handoffs"]:
                    raise ValueError("Run is completed, awaiting host execution, or out of handoffs")
                if member not in state.get("members", squad.members):
                    raise ValueError("Member is outside the run's original roster")
                inputs = dict(original_task=state["task"], original_context=state["context"], handoff=context)
                if state.get("feedback"):
                    inputs.update(feedback=state["feedback"], previous_files=state["versions"][-1]["files"])
                brief = json.dumps(inputs, ensure_ascii=False)
                attempt = dict(bot=member, task=task, context=context,
                               started_at=datetime.now(timezone.utc).isoformat())
                state["attempts"].append(attempt)
                state.pop("error", None)
                if bots[member].sandbox != "read-only":
                    reply = handoff(self.config, "run-write", member, project, task, brief)
                    # Save the exact command so a disconnected host can recover it.
                    reply["stdin"]["assignment"] = dict(squad=self.key, run_id=run_id, revision=revision_of(state))
                    attempt.update(status="awaiting_host", handoff=reply)
                    state["status"] = "awaiting_host"
                    save(path, state)
                    return pending_reply(state, current["remaining_handoffs"])
                return await self.execute(path, state, project, squad, bots[member], task, brief)
        except BlockingIOError:
            current = self.status(run_id, project, squad.max_handoffs)
            if revision < current["revision"]:
                return current
            raise ValueError("An assignment is already running") from None

    async def execute(self, path, state, project, squad, bot, task, brief):
        attempt = state["attempts"][-1]
        attempt["status"] = state["status"] = "running"
        save(path, state)
        try:
            member = attempt["bot"]
            reply = await run(member, squad_member(squad, member, bot), project,
                              f"{MEMBER_INSTRUCTIONS}\n\n{task}", brief)
            attempt.update(status=reply["status"], worker_run_id=reply["run_id"])
            for key in ("text", "error", "error_kind", "timeout_kind", "progress_path", "log_path",
                        "conversation_id", "last_activity_at", "elapsed_seconds", "idle_seconds"):
                if key in reply:
                    attempt[key] = reply[key]
            state["status"] = "blocked"
            if reply["status"] == "completed":
                state["status"] = "revising" if state.get("feedback") else "ready"
        except BaseException:
            attempt.update(status="interrupted", error="Worker was interrupted")
            state["status"] = "blocked"
            raise
        finally:
            save(path, state)
        current = snapshot(state, squad.max_handoffs)
        return dict(reply, squad=self.key, squad_run_id=state["run_id"], revision=current["revision"],
                    remaining_handoffs=current["remaining_handoffs"], **recovery(state))

    async def execute_host(self, ref, member, project, squad, bot):
        with self.locked(ref["run_id"], project) as (path, state):
            if ref["revision"] != revision_of(state) or not state["attempts"]:
                raise ValueError("Stale host assignment")
            attempt = state["attempts"][-1]
            if attempt["bot"] != member or member not in squad.members:
                raise ValueError("Host assignment no longer matches its roster")
            if attempt["status"] != "awaiting_host":
                raise ValueError("Host assignment already executed or interrupted; inspect its saved result")
            request = attempt.pop("handoff")["stdin"]
            return await self.execute(path, state, project, squad, bot, request["task"], request["context"])

    def cancel_pending(self, run_id, project, limit, revision, reason):
        with self.locked(run_id, project) as (path, state):
            require_revision(state, revision)
            if state["status"] != "awaiting_host":
                if state["attempts"] and state["attempts"][-1].get("cancel_reason") == reason:
                    return snapshot(state, limit)
                raise ValueError("No pending host assignment to cancel. Check the run status.")
            if not reason.strip():
                raise ValueError("Explain why the host assignment could not execute")
            attempt = state["attempts"][-1]
            attempt.pop("handoff")
            attempt.update(status="interrupted", error=reason, cancel_reason=reason)
            state["status"] = "blocked"
            save(path, state)
            return snapshot(state, limit)

    def record_fallback(self, run_id, project, limit, revision, member, result):
        with self.locked(run_id, project) as (path, state):
            attempts = state["attempts"]
            # An identical replay after a lost response must not record a second substitute.
            if (type(revision) is int and attempts and revision == revision_of(state) - 1
                    and attempts[-1]["status"] == "leader_fallback"
                    and attempts[-1]["bot"] == member and attempts[-1]["text"] == result):
                return snapshot(state, limit)
            require_revision(state, revision)
            if not recovery(state)["fallback_allowed"] or attempts[-1]["bot"] != member:
                raise ValueError("Leader substitution requires two consecutive errors for this member and task")
            if not result.strip():
                raise ValueError("Supply the substitute result")
            attempts.append(dict(status="leader_fallback", actor="leader", bot=member,
                                 task=attempts[-1]["task"], text=result,
                                 recorded_at=datetime.now(timezone.utc).isoformat()))
            state["status"] = "revising" if state.get("feedback") else "ready"
            state.pop("error", None)
            save(path, state)
            return snapshot(state, limit)

    def finish(self, run_id, project, limit, revision, result):
        with self.locked(run_id, project) as (path, state):
            require_revision(state, revision)
            if state.get("versions") or state.get("review_required"):
                raise ValueError("Review workflows use submit_review and per-channel results instead of finish")
            if state["status"] == "completed":
                if state.get("result") != result:
                    raise ValueError("Run already completed with a different result. Check the run status.")
                return snapshot(state, limit)
            if (not state["attempts"] or state["attempts"][-1]["status"] not in ("completed", "leader_fallback")
                    or not result.strip()):
                raise ValueError("Complete the assignment or record an eligible fallback before finishing")
            state.update(status="completed", result=result)
            state.pop("error", None)
            save(path, state)
            return snapshot(state, limit)
