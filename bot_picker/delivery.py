"""Versioned deliverables. The host performs external actions after reserving a channel."""
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_bytes(path, root):
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise ValueError("Deliverable files must be regular files inside the project")
    data = resolved.read_bytes()
    if not data.strip():
        raise ValueError("Empty deliverable")
    return data


def submit(state, folder, title, files):
    if state["status"] not in ("ready", "revising") or not state["attempts"]:
        raise ValueError("Complete the work or open a revision before submitting for review")
    if not title.strip() or not files:
        raise ValueError("Supply a title and at least one deliverable file")
    project = Path(state["project"])
    versions = state.setdefault("versions", [])
    artifacts = []
    for name in files:
        source = (project / name).absolute()
        data = file_bytes(source, project)
        checksum = digest(data)
        directory = folder / "artifacts" / checksum
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        frozen = directory / source.name
        if not frozen.exists():
            with frozen.open("xb") as out:
                out.write(data)
            frozen.chmod(0o400)
        if frozen.is_symlink() or digest(file_bytes(frozen, folder)) != checksum:
            raise ValueError("Stored snapshot does not match its digest")
        artifacts.append(dict(path=str(source), sha256=checksum, snapshot=str(frozen)))
    identity = [title, [(a["path"], a["sha256"]) for a in artifacts]]
    version = dict(version=len(versions) + 1, title=title, files=artifacts,
                   sha256=digest(json.dumps(identity).encode()), submitted_at=now(),
                   approvals=[], publications={})
    versions.append(version)
    state["status"] = "awaiting_review"
    state.pop("feedback", None)


def verify_files(state, folder, version):
    for artifact in version["files"]:
        for key, root in [("path", Path(state["project"])), ("snapshot", folder)]:
            if digest(file_bytes(Path(artifact[key]), root)) != artifact["sha256"]:
                raise ValueError("Files changed. Open a revision and submit a new version for human review.")


def current(state, number):
    versions = state.get("versions", [])
    if not versions or versions[-1]["version"] != number or state.get("feedback"):
        raise ValueError("Use the latest submitted version")
    return versions[-1]


def revise(state, version, feedback):
    current(state, version)
    if not feedback.strip() or state["status"] == "publishing":
        raise ValueError("Resolve any pending publication and supply user feedback")
    state.update(status="revising", feedback=feedback, round_start=len(state["attempts"]))
    state["versions"][-1]["revision_request"] = dict(feedback=feedback, at=now())


def refresh(state, version):
    states = [p["status"] for p in version["publications"].values()]
    if "publishing" in states or "unknown" in states:
        status = "publishing"
    elif "published" in states:
        status = "published" if all(s == "published" for s in states) else "partially_published"
    else:
        status = "approved"
    state["status"] = status


def verify_required_files(state, item, squad, channels):
    project = Path(state["project"]).resolve()
    paths = [Path(f["path"]).resolve().relative_to(project) for f in item["files"]]
    for channel in channels:
        for pattern in squad.required_files.get(channel, []):
            if not any(path.match(pattern) for path in paths):
                raise ValueError(f"{channel}: missing reviewed file matching {pattern}. Submit a new version.")


def approve(state, folder, squad, version, sha256, user_message, channels):
    targets = squad.channels
    item = current(state, version)
    if state["status"] == "publishing" or not user_message.strip() or item["sha256"] != sha256:
        raise ValueError("Supply the user's explicit approval and the exact version digest before publishing")
    if set(channels) - targets.keys() or len(channels) != len(set(channels)):
        raise ValueError("Select distinct configured channels")
    verify_files(state, folder, item)
    verify_required_files(state, item, squad, channels)
    item["approvals"].append(dict(at=now(), user_message=user_message, channels=channels))
    for channel in channels:
        pub = item["publications"].setdefault(channel, dict(status="pending", attempts=[]))
        if pub["status"] != "published":
            pub["target"] = targets[channel]
    refresh(state, item)


def reserve(state, folder, squad, version, channel):
    targets = squad.channels
    item = current(state, version)
    pub = item["publications"].get(channel)
    if (not item["approvals"] or not pub or pub["target"] != targets.get(channel)
            or pub["status"] not in ("pending", "failed")
            or any(p["status"] == "publishing" for p in item["publications"].values())):
        raise ValueError("Channel not authorized, already published, changed or awaiting reconciliation")
    verify_files(state, folder, item)
    verify_required_files(state, item, squad, [channel])
    previous = next((v["publications"][channel]["url"] for v in reversed(state["versions"][:-1])
                     if v["publications"].get(channel, {}).get("status") == "published"), None)
    attempt = dict(id=str(uuid.uuid4()), started_at=now(), target=pub["target"], previous_url=previous)
    pub["attempts"].append(attempt)
    pub["status"] = "publishing"
    refresh(state, item)
    return dict(action="update" if previous else "publish", channel=channel, **attempt)


def complete(state, version, channel, publication_id, outcome, evidence):
    item = current(state, version)
    pub = item["publications"].get(channel)
    if (not pub or pub["status"] not in ("publishing", "unknown") or pub["attempts"][-1]["id"] != publication_id
            or outcome not in ("published", "failed", "unknown") or not evidence.strip()):
        raise ValueError("Expected an outstanding publication ID and verified outcome or diagnostic")
    attempt = pub["attempts"][-1]
    if outcome == "published":
        url = urlsplit(evidence)
        if (not evidence.startswith(attempt["target"]) or not url.path.rstrip("/")
                or url.path == urlsplit(attempt["target"]).path or ".." in unquote(url.path).split("/")
                or any(c.isspace() for c in evidence) or "\\" in evidence):
            raise ValueError("Expected a verified public article URL under the authorized channel prefix")
        pub["url"] = evidence
    pub["status"] = outcome
    # Unknown outcomes stay locked until the host checks the external service.
    attempt.update(outcome=outcome, evidence=evidence, checked_at=now())
    refresh(state, item)
