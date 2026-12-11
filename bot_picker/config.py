import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Bot:
    name: str
    provider: str
    instructions: str
    model: str = ""
    effort: str = ""
    sandbox: str = "read-only"
    timeout: int = 300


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
        if bot.provider not in {"agy", "grok", "codex"}:
            raise ValueError(f"{key}: unsupported provider {bot.provider}")
        if not isinstance(bot.model, str) or (not bot.model and bot.provider != "codex"):
            raise ValueError(f"{key}: specify a model ID")
        if bot.sandbox != "read-only" and (bot.provider, bot.sandbox) != ("codex", "workspace-write"):
            raise ValueError(f"{key}: workspace-write is supported only for Codex bots")
        if bot.effort and (bot.provider != "grok" or bot.effort not in ("low", "medium", "high")):
            raise ValueError(f"{key}: effort must be a supported Grok effort")
        if type(bot.timeout) is not int or not 1 <= bot.timeout <= 3600:
            raise ValueError(f"{key}: timeout must be 1 to 3600 seconds")
        if any(previous.name.casefold() == bot.name.casefold() for previous in result.values()):
            raise ValueError(f"Duplicate bot name: {bot.name}")
        result[key] = bot
    return result


@dataclass(frozen=True)
class Squad:
    name: str
    members: list[str]
    leader: str | None = None
    instructions: str = ""
    max_handoffs: int = 3
    workflow: str = ""


def registry(path: Path) -> tuple[dict[str, Bot], dict[str, Squad]]:
    config = tomllib.loads(path.read_text())
    bots = parse_bots(config.get("bots"))
    records = config.get("squads", {})
    if not isinstance(records, dict):
        raise ValueError("Define squads as [squads.id] tables.")
    squads = {}
    names = {bot.name.casefold() for bot in bots.values()}
    for key, row in records.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", key) or key in bots:
            raise ValueError(f"Invalid or duplicate squad ID: {key}")
        try:
            squad = Squad(**row)
        except TypeError as exc:
            raise ValueError(f"{key}: {exc}") from exc
        if (not isinstance(squad.name, str) or not squad.name.strip() or len(squad.name) > 64
                or len(squad.name.splitlines()) != 1 or squad.name != squad.name.strip()
                or squad.name.casefold() in names):
            raise ValueError(f"{key}: choose a unique, single-line squad name")
        if squad.leader is not None and (not isinstance(squad.leader, str) or squad.leader not in bots):
            raise ValueError(f"{key}: leader must be a configured bot")
        if (not isinstance(squad.members, list) or not squad.members
                or any(not isinstance(m, str) or m not in bots for m in squad.members)
                or len(set(squad.members)) != len(squad.members) or squad.leader in squad.members):
            raise ValueError(f"{key}: list distinct configured worker bots separately from the leader")
        if not isinstance(squad.instructions, str):
            raise ValueError(f"{key}: squad instructions must be text")
        if type(squad.max_handoffs) is not int or not 1 <= squad.max_handoffs <= 12:
            raise ValueError(f"{key}: max_handoffs must be 1 to 12")
        if squad.workflow not in ("", "wechat-article"):
            raise ValueError(f"{key}: unknown workflow")
        if squad.workflow == "wechat-article":
            if (squad.leader is not None or squad.max_handoffs < 5
                    or not {"researcher", "tasker", "coder", "reviewer"}.issubset(squad.members)):
                raise ValueError(f"{key}: wechat-article needs a host leader, its four editorial bots "
                                 "and at least five handoffs")
        names.add(squad.name.casefold())
        squads[key] = squad
    return bots, squads


def load(path: Path) -> dict[str, Bot]:
    return registry(path)[0]
