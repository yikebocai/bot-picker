# Bot Picker

**English** · [简体中文](README.zh-CN.md)

Pick a bot with `@` in the Codex desktop app to delegate a task to a local CLI. The answer comes back to the same conversation. Pick a squad when you want Codex to coordinate several bots.

| Mention | Local CLI | Default role and model |
| --- | --- | --- |
| `@Creator` | Antigravity (`agy`) | Draft copy with Gemini 4 Neon Medium |
| `@Tasker` | Grok (`grok`) | Break work into tasks with Grok 4.7 and high reasoning effort |
| `@Researcher` | Antigravity (`agy`) | Research and check sources with Gemini 4 Hydrogen High |
| `@Coder` | Codex (`codex exec`) | Review code in a read-only sandbox using your CLI's default model |

## Install and try a bot

Use a local project on macOS or Linux. You'll need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), a Codex CLI with the `codex plugin` command, and the CLI for each bot you intend to use. Sign in to those CLIs. Run `agy models` or `grok models` to check the model IDs available to your account.

```sh
git clone https://github.com/yikebocai/bot-picker.git
cd bot-picker
uv sync --locked
uv run --locked bots sync
```

Open a local project in the Codex desktop app. Type `@Coder`, select the plugin from the menu, and ask “Review the current diff. Could a retry publish the same item twice?” If the menu hasn't refreshed, restart the app. Use this command to check which plugins are installed.

```sh
codex plugin list --marketplace bot-picker
```

## Configure a bot

The first sync creates `~/.config/bot-picker/bots.toml` from the [bundled defaults](bot_picker/defaults.toml). Each bot has a stable ID, a display name, a provider and instructions. To add a reviewer, append the following entry and run sync again.

```toml
[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "Review the submitted material. For code, identify the location and impact of defects. For articles, check claims and sources."
sandbox = "read-only"
timeout = 180
```

Use `provider` to select `agy`, `grok` or `codex`. Antigravity and Grok require a model ID. Omit `model` for Codex to use the local CLI default. Grok accepts `low`, `medium` or `high` in the `effort` field. Antigravity includes effort in the model ID, for example `gemini-4-neon-high`.

Changes to the provider, model, effort, instructions or timeout take effect on the next call. After adding, renaming or removing a bot, run `uv run --locked bots sync` from the repository. To use a different configuration file, run `uv run --locked bots --config /absolute/path/bots.toml sync`. The generated marketplace lives in `~/.local/share/bot-picker` by default. Sync again after moving the checkout or rebuilding its Python environment.

To let a Codex bot edit files, set `sandbox = "workspace-write"` for that bot. Its task runs through the host session's shell under that session's permissions. The bundled Coder uses a read-only sandbox. Antigravity and Grok workers use their CLI's plan mode and sandbox.

## Use a squad

Select `@Studio` and ask “Have Researcher compare these two proposals, then have Creator write a recommendation.” By default, the current Codex session leads. It chooses a member, passes the assignment and relevant context, then uses the member's result to decide the next step or deliver the answer.

Studio is included on a fresh install. To create a second squad, copy this structure and choose a new ID, display name and roster. A bot can belong to several squads.

```toml
[squads.studio]
name = "Studio"
members = ["creator", "researcher", "coder", "tasker"]
instructions = "Route writing, research and code review to the appropriate member. Check the result before delivery."
max_handoffs = 3
```

Run `bots sync` after adding, renaming or removing a squad. Changes to an existing squad's instructions and roster apply on the next run. Omit `leader` to have the current session coordinate directly. To use a specific bot as leader, set `leader = "tasker"` and remove `tasker` from `members`.

Assignments run one at a time. The default budget is three assignments. The leader can finish earlier, and failures are reported with the work completed so far. Each member uses its own CLI, model and timeout. Host-led runs accept assignments for one hour. Runs with an explicit bot leader have a one-hour overall timeout.

A host-led squad hands a write-capable assignment to the current session's shell when that member is selected. An explicit bot leader coordinates in read-only mode. If its roster contains a write-capable member, the entire squad runs through the host shell.

## WeChat article workflow

For a Codex-led squad containing the bot IDs `researcher`, `tasker`, `coder` and `reviewer`, set `workflow = "wechat-article"` and `max_handoffs = 9` in its squad table. Run `bots sync` and reconnect the plugin after changing workflow type.

The plugin dispatches research, a lightweight fact check, drafting, independent review and HTML formatting in order. A revision request returns the draft to Coder and requires a new review. The formatted paragraphs must match the approved text. Codex handles the official draft preview through Computer Use and records its reader URL after checking it. A draft-only request can stop at the approved HTML.

Ask Codex to “show the assignment history” or “resume `<run_id>` and focus research on this one question.” Each run has an ID and a revision. With the same project directory and run ID, Codex can inspect the active stage, read saved outputs or resume the next assignment after a restart. Replaying an old revision does not rerun the worker. The default nine-call budget allows one narrower retry after a research timeout and room for revision. When the budget or per-call time limit precludes an automatic retry, the failed attempt stays available for inspection. Checkpoints include the brief and working drafts and live under `~/.local/state/bot-picker/articles` (or `$XDG_STATE_HOME/bot-picker/articles`). Remove a finished run's directory to delete its local record.

## How it works

Each bot gets a Codex plugin backed by a local Python MCP server. Codex passes the task, working directory and relevant conversation context to the plugin. The runner checks the directory against the project's MCP roots, using its startup directory when the client doesn't advertise roots. It reads the bot configuration, launches the CLI and returns the run ID, status, model information and final answer.

Each call starts a fresh task. The default per-bot timeout is 300 seconds, configurable from 1 to 3600. The runner reports CLI errors, timeouts and missing answers. Cancellation stops the CLI process group. Child Codex processes run with plugin loading disabled to prevent recursive delegation.

## Run the tests

```sh
uv run --locked python -m unittest discover -s tests -v
```

The suite runs locally with test doubles and covers routing, model arguments, project roots, configuration changes, plugin sync, squads, CLI failures, timeouts and cancellation.
