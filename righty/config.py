import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit


EFFORTS = {
    "agy": ("none", "low", "medium", "high", "xhigh", "max"),
    "grok": ("low", "medium", "high"),
    "codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
}


@dataclass(frozen=True)
class Bot:
    name: str
    provider: str
    instructions: str
    model: str = ""
    effort: str = ""
    sandbox: str | None = None
    timeout: int = 1800
    idle_timeout: int = 600
    executable: str = ""


def parse_bots(records) -> dict[str, Bot]:
    if not isinstance(records, dict) or not records:
        raise ValueError("Define at least one [bots.id] in bots.toml.")
    result = {}
    for key, row in records.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", key):
            raise ValueError(f"Invalid bot ID: {key}")
        try:
            bot = Bot(**row)
        except TypeError as exc:
            raise ValueError(f"{key}: {exc}") from exc
        for value in (bot.name, bot.provider, bot.instructions):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key}: name, provider and instructions must contain text")
        if any(c in bot.name for c in "\r\n") or len(bot.name) > 64:
            raise ValueError(f"{key}: use a single-line name of at most 64 characters")
        if bot.provider not in EFFORTS:
            raise ValueError(f"{key}: unsupported provider {bot.provider}")
        if not isinstance(bot.executable, str) or (bot.executable and not Path(bot.executable).is_absolute()):
            raise ValueError(f"{key}: executable must be an absolute path")
        if not isinstance(bot.model, str) or bot.model != bot.model.strip():
            raise ValueError(f"{key}: specify a model ID")
        if bot.sandbox not in (None, "read-only") and (bot.provider, bot.sandbox) != ("codex", "workspace-write"):
            raise ValueError(f"{key}: workspace-write is supported only for Codex bots")
        if bot.effort != "" and bot.effort not in EFFORTS[bot.provider]:
            raise ValueError(f"{key}: {bot.provider} effort must be one of {', '.join(EFFORTS[bot.provider])}")
        if type(bot.timeout) is not int or not 1 <= bot.timeout <= 3600:
            raise ValueError(f"{key}: timeout must be 1 to 3600 seconds")
        if type(bot.idle_timeout) is not int or not 1 <= bot.idle_timeout <= 3600:
            raise ValueError(f"{key}: idle_timeout must be 1 to 3600 seconds")
        if any(previous.name.casefold() == bot.name.casefold() for previous in result.values()):
            raise ValueError(f"Duplicate bot name: {bot.name}")
        result[key] = bot
    return result


@dataclass(frozen=True)
class Squad:
    name: str
    members: list[str]
    instructions: str = ""
    max_handoffs: int = 3
    channels: dict[str, str] = field(default_factory=dict)
    required_files: dict[str, list[str]] = field(default_factory=dict)


def expand_instructions(text: str, config: Path) -> str:
    """Expand explicit whole-line references from the trusted local configuration once."""
    def read(match):
        name = (match[1] or "").strip()
        file = config.parent / Path(name).expanduser()
        if file.suffix.lower() not in (".md", ".txt") or not file.is_file():
            raise ValueError(f"{config}: expected a local .md or .txt instruction file: {file}")
        content = file.read_text(encoding="utf-8").strip()
        if not content or re.search(r"(?m)^[ \t]*@include[ \t]", content):
            raise ValueError(f"{file}: instruction files must be nonempty and cannot nest includes")
        return content

    return re.sub(r"(?m)^[ \t]*@include(?:[ \t]+(.*))?$", read, text)


def registry(path: Path) -> tuple[dict[str, Bot], dict[str, Squad]]:
    config = tomllib.loads(path.read_text())
    bots = {k: replace(b, instructions=expand_instructions(b.instructions, path))
            for k, b in parse_bots(config.get("bots")).items()}
    records = config.get("squads", {})
    if not isinstance(records, dict):
        raise ValueError("Define squads as [squads.id] tables.")
    publishing = config.get("publishing", {})
    if not isinstance(publishing, dict) or publishing.keys() - records.keys():
        raise ValueError("Each [publishing.id] must refer to a configured squad.")
    squads = {}
    names = {bot.name.casefold() for bot in bots.values()}
    for key, row in records.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", key) or key in bots:
            raise ValueError(f"Invalid or duplicate squad ID: {key}")
        try:
            # Older configs selected an editorial engine. The host now interprets the instructions.
            if isinstance(row, dict) and row.get("workflow") in ("", "wechat-article"):
                row = {field: value for field, value in row.items() if field != "workflow"}
            if isinstance(row, dict) and "leader" in row:
                # Legacy bot leaders no longer participate unless explicitly listed in members.
                row = {field: value for field, value in row.items() if field != "leader"}
            squad = Squad(**row, channels=publishing.get(key, {}))
        except TypeError as exc:
            raise ValueError(f"{key}: {exc}") from exc
        if (not isinstance(squad.name, str) or not squad.name.strip() or len(squad.name) > 64
                or len(squad.name.splitlines()) != 1 or squad.name != squad.name.strip()
                or squad.name.casefold() in names):
            raise ValueError(f"{key}: choose a unique, single-line squad name")
        if (not isinstance(squad.members, list) or not squad.members
                or any(not isinstance(m, str) or m not in bots for m in squad.members)
                or len(set(squad.members)) != len(squad.members)):
            raise ValueError(f"{key}: list distinct configured worker bots")
        if not isinstance(squad.instructions, str):
            raise ValueError(f"{key}: squad instructions must be text")
        if type(squad.max_handoffs) is not int or not 1 <= squad.max_handoffs <= 12:
            raise ValueError(f"{key}: max_handoffs must be 1 to 12")
        names.add(squad.name.casefold())
        if not isinstance(squad.channels, dict):
            raise ValueError(f"{key}: expected a table of channel URL prefixes")
        for channel, prefix in squad.channels.items():
            url = urlsplit(prefix) if isinstance(prefix, str) else None
            if (not re.fullmatch(r"[a-z][a-z0-9-]*", channel) or not url or url.scheme != "https"
                    or not url.hostname or url.username or url.query or url.fragment or not url.path.endswith("/")):
                raise ValueError(f"{key}: invalid publishing channel or HTTPS URL prefix: {channel}")
        if not isinstance(squad.required_files, dict) or squad.required_files.keys() - squad.channels.keys():
            raise ValueError(f"{key}: required_files must refer to configured publication channels")
        for channel, patterns in squad.required_files.items():
            if (not isinstance(patterns, list) or not patterns
                    or any(not isinstance(p, str) or not p.strip() or not Path(p).parts
                           or Path(p).is_absolute() or ".." in Path(p).parts for p in patterns)):
                raise ValueError(f"{key}: specify relative file patterns for {channel}")
        squads[key] = replace(squad, instructions=expand_instructions(squad.instructions, path))
    return bots, squads


def load(path: Path) -> dict[str, Bot]:
    return registry(path)[0]
