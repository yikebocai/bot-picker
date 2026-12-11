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


def load(path: Path) -> dict[str, Bot]:
    records = tomllib.loads(path.read_text()).get("bots")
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
