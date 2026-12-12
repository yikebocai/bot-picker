# Righty

**Get the right agent for the job.**

**English** · [简体中文](README.zh-CN.md)

Pick a bot with `@` in the Codex desktop app to delegate a task to a local CLI. The answer comes back to the same conversation. Pick a squad when you want Codex to coordinate several bots.

| Mention | Local CLI | Default role and model |
| --- | --- | --- |
| `@Creator` | Antigravity (`agy`) | Create, adapt and edit content with Gemini 4 Neon Medium |
| `@Tasker` | Grok (`grok`) | Handle lightweight tasks and fact checks with Grok 4.7 and high reasoning effort |
| `@Researcher` | Antigravity (`agy`) | Research and check sources with Gemini 4 Hydrogen High |
| `@Coder` | Codex (`codex exec`) | Implement or review code with `gpt-6.3-astra` and high reasoning effort |
| `@Reviewer` | Antigravity (`agy`) | Assess quality and risks independently with Gemini 4 Carbon Medium |

## Install and try a bot

Use a local project on macOS or Linux. You'll need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), a Codex CLI with the `codex plugin` command, and the CLI for each bot you intend to use. Sign in to those CLIs. Run `agy models` or `grok models` to check the model IDs available to your account.

```sh
git clone https://github.com/yikebocai/righty.git
cd righty
uv sync --locked
uv run --locked righty sync
```

Open a local project in the Codex desktop app. Type `@Coder`, select the plugin from the menu, and ask “Review the current diff. Could a retry publish the same item twice?” If the menu hasn't refreshed, restart the app. Use this command to check which plugins are installed.

```sh
codex plugin list --marketplace righty
```

See the [configuration example](#configuration-example) for a complete `bots.toml` and five instruction files.

## Configure a bot

Use `[bots.<id>].instructions` for general responsibilities, methods and output standards. The CLI receives these instructions on direct mentions and squad assignments. Put workflow steps, handoffs and acceptance criteria in `[squads.<id>].instructions`. Codex reads them as the leader and includes relevant requirements and materials in each assignment. For example, Reviewer checks evidence independently. WeChat-Article tells Codex to provide the draft and sources and request an explicit review decision before formatting.

The first sync creates `~/.config/righty/bots.toml` from the [bundled defaults](righty/defaults.toml). Each bot has a stable ID, a display name, a provider and instructions. Edit an existing bot table to customize its role. To add a bot, use a new ID and display name, then run sync.

```toml
[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "Review the work against its goals. Verify evidence, rank findings by impact and state what remains uncertain. Leave the work unchanged unless asked to edit it."
timeout = 1800
idle_timeout = 600
```

Use `provider` to select `agy`, `grok` or `codex`. All three accept optional `model` and `effort` fields. Omit either field to leave that choice to the CLI. Righty passes model IDs unchanged, including Antigravity IDs such as `gemini-4-neon-high`. It maps `effort` to `--effort` for Antigravity, `--reasoning-effort` for Grok and `model_reasoning_effort` for Codex.

Coder defaults to `model = "gpt-6.3-astra"` and `effort = "high"`. Model availability depends on your CLI version and account. If you have multiple installations, set `executable` to the absolute path of the CLI binary in that bot's table. Otherwise Righty looks up the provider on `PATH`.

Changes to the provider, model, effort, instructions or timeout take effect on the next call. After adding, renaming or removing a bot, run `uv run --locked righty sync` from the repository. To use a different configuration file, run `uv run --locked righty --config /absolute/path/bots.toml sync`. The generated marketplace lives in `~/.local/share/righty` by default. Sync again after moving the checkout or rebuilding its Python environment.

By default, the host shell launches each worker with tool confirmations skipped and no CLI sandbox. Workers can modify files accessible to the host process. This applies to direct mentions and squad assignments. Omit `sandbox` to use this default. Explicit sandbox settings still apply to individual bots. Codex supports `read-only` and `workspace-write`. For Antigravity and Grok, `read-only` selects their sandboxed plan mode.

Antigravity receives one user message over standard input using its stream-json protocol. When a tool needs confirmation in a non-interactive run and the CLI returns no answer, Righty reports `permission_denied` and the action type. Include the relevant diff or source excerpts in the assignment when available.

## Use a squad

Select `@Studio` and ask “Have Researcher compare these two proposals, then have Creator write a recommendation.” The current Codex session leads every squad. It chooses a member, passes the assignment and relevant context, then uses the member's result to decide the next step or deliver the answer.

Studio and WeChat-Article are included on a fresh install. To create a second squad, copy this structure and choose a new ID, display name and roster. A bot can belong to several squads.

```toml
[squads.studio]
name = "Studio"
members = ["creator", "researcher", "coder", "tasker"]
instructions = "Choose members as needed. Give each one a concrete task, relevant materials and acceptance criteria. Verify each result before the next handoff or final delivery."
max_handoffs = 3
```

Run `righty sync` after adding, renaming or removing a squad. Changes to an existing squad's instructions and roster apply on the next run. Older configuration files can keep their `leader` field during migration. Codex ignores it and dispatches only bots listed in `members`.

Codex coordinates the squad. Each member reports only to Codex, which passes relevant outputs to the next member. Codex uses the squad instructions and actual results to choose each step. It handles actions explicitly assigned to the leader and delegates member work, including revisions. The plugin provides this policy through MCP server instructions and repeats it in the `system_prompt` field on start and resume. The host controls its own system messages.

After an execution error, Codex checks for partial effects before retrying the same member and task with the latest revision. It can add corrective context. Two consecutive errors for the same member and identical task in one run set `fallback_allowed` to true. Cancellation, interruption and delivery replays cannot grant this permission. A successful response requesting changes counts as completed work.

Codex may then cover that assignment alone and must record the output with `record_fallback_<squad>` before continuing. Righty checks eligibility, records the leader separately and clears the permission. It rejects finishing an empty run or an unresolved assignment. It cannot inspect work the host does outside the plugin.

Assignments run one at a time. The default budget is three completed member assignments. Failed attempts, interruptions and leader substitutions do not spend that budget. Each member uses its own CLI, model and timeout. Runs save their brief, assignments and results across restarts.

Each assignment requires its run ID and revision. Resend the same revision when retrying a request after a lost response. Check the saved outcome before using the latest revision for another assignment. When Codex selects a write-capable member, the current session’s shell executes that assignment.

## Configuration example

The first `uv run --locked righty sync` creates this layout when the default configuration is missing. The example defines five bots and one squad. For the full defaults, including Studio, see [defaults.toml](righty/defaults.toml) and [instructions/](righty/instructions).

```text
~/.config/righty/
├── bots.toml
└── instructions/
    ├── wechat-article.md
    ├── wechat-cover.md
    ├── wechat-redig.md
    ├── wechat-publish.md
    └── wechat-style.md
```

### `bots.toml`

Save this TOML together with the five Markdown files below for a standalone configuration. In an existing file, edit the matching tables to avoid duplicate IDs. Each `members` entry refers to a bot ID such as `coder`. The display name `Coder` is what you see in Codex.

```toml
[bots.researcher]
name = "Researcher"
provider = "agy"
model = "gemini-4-hydrogen-high"
instructions = "Find primary sources and report dates, evidence and gaps."

[bots.tasker]
name = "Tasker"
provider = "grok"
model = "grok-4.7"
effort = "high"
instructions = "Handle small tasks and return findings and unresolved questions."

[bots.creator]
name = "Creator"
provider = "agy"
model = "gemini-4-neon-medium"
instructions = "Write and revise for the intended reader. Preserve verified facts."

[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "Check the work against its goals. Cite evidence for each finding."

[bots.coder]
name = "Coder"
provider = "codex"
model = "gpt-6.3-astra"
effort = "high"
instructions = "Implement the requested changes and report what you verified."

[squads.wechat-article]
name = "WeChat-Article"
members = ["researcher", "tasker", "creator", "reviewer", "coder"]
max_handoffs = 9
instructions = """
@include instructions/wechat-article.md
@include instructions/wechat-cover.md
@include instructions/wechat-redig.md
@include instructions/wechat-publish.md
@include instructions/wechat-style.md
"""

[squads.wechat-article.required_files]
wechat = ["article.html", "cover.png"]
redig = ["articles/*/index.html", "redig-entry.html"]

[publishing.wechat-article]
wechat = "https://mp.weixin.qq.com/s/"
redig = "https://redig.ai/articles/"
```

### Files in `instructions/`

Each block below is a short example. Follow its filename to see the full bundled file. Both bots and squads can mix inline instructions with local `.md` or `.txt` files. Put each `@include` on its own line. Files load in order. Relative paths start in the directory containing `bots.toml`. Absolute paths and `~/` also work.

Codex reads the full squad brief. A heading such as `## @coder` also sends that section directly to Coder on assignments from this squad. The section ends at the next level-two heading or the end of the combined instructions.

#### [`instructions/wechat-article.md`](righty/instructions/wechat-article.md)

```markdown
## Editorial workflow
Ask Researcher to gather sources and Tasker to check the key claims.
Creator drafts the article. Reviewer flags required changes or approves the draft.
After review, ask Coder for article.html first, then the Redig page and index entry.
Submit the draft, the WeChat cover, both previews, the entry and any assets for human review. Stop here.
```

#### [`instructions/wechat-cover.md`](righty/instructions/wechat-cover.md)

```markdown
## WeChat cover
For WeChat, the Codex leader uses built-in image generation to create one cover
from the reviewed article. Center the subject for landscape and square crops.
Save cover.png beside article.html and submit both for review. Review replacements
as a new version. Skip the cover for website-only requests.
```

#### [`instructions/wechat-redig.md`](righty/instructions/wechat-redig.md)

```markdown
## @coder
For Redig, follow the existing layout in my-website/articles/.
Build my-website/articles/<slug>/index.html using /brand.css and /articles/article.css.
Save one list item in redig-entry.html beside the draft. Leave the site index untouched.
Omit WeChat controls and inline styles. Do not commit or push.
```

#### [`instructions/wechat-publish.md`](righty/instructions/wechat-publish.md)

```markdown
## Publication by the Codex leader
For WeChat, use Codex Computer Use in the default browser. Verify the account,
set the requested author and paste the rendered rich text copied from article.html.
Upload the reviewed cover.png separately and check the crops. Save the draft,
verify its cover and return the reader preview link. Stop before publication.
For an approved Redig release, reserve only redig. Merge the entry into articles/index.html,
update sitemap.xml and commit only this article's changes. Push main to trigger Vercel.
Verify the live article and record its URL. Check uncertain outcomes before retrying.
```

#### [`instructions/wechat-style.md`](righty/instructions/wechat-style.md)

```markdown
## @coder
For WeChat HTML only, use 16px body text, line height 1.88 and color #273439.
Use 20px section headings with a #13776e left border. Apply styles inline.
Provide separate copy buttons for the title, summary and body.
Copy the body from the summary onward. Exclude the title and toolbar.
```

### Apply changes

Edit trusted instruction files locally. Changes take effect on the next call without syncing. Missing files, empty files and nested includes cause a configuration error. After adding, renaming or removing a bot or squad, run `uv run --locked righty sync` from the repository.

Sync preserves existing configurations. To upgrade, copy any missing files from [instructions/](righty/instructions) beside your TOML and merge the relevant tables. Check the website path, channel URLs and publication steps before using them.

## Review and publication

Start from a workspace containing the drafts and `my-website`, or open `my-website` directly and keep drafts under `drafts/`. Coder creates the WeChat preview in `article.html`, then builds `my-website/articles/<slug>/index.html` and a separate `redig-entry.html` in the draft folder. The Codex leader uses built-in image generation to create one WeChat cover, `cover.png`. Review it alongside both previews. Replacing only the cover reuses the article. Website-only releases do not require a WeChat cover. The optional `required_files` table lists relative path patterns per channel. Each pattern must match at least one reviewed project file at authorization and again before publication. For older WeChat-only drafts, add the site preview and submit a new version before publishing to Redig.

For a WeChat preview, specify the author in your local `instructions/wechat-publish.md` or your request. Codex uses Computer Use in the default browser to paste the formatted article, upload the cover separately, save a draft and return a verified preview link when available. Public WeChat publication requires a separate explicit request.

For a WeChat preview plus an authorized redig.ai release, only `redig` receives publication authorization. Codex updates the article index and sitemap, commits only the article's changes and pushes the website's `main` branch. Vercel deploys automatically. Codex checks the live article and reports both outcomes separately.

1. Ask `@WeChat-Article` for a draft. After editorial review and formatting, Codex calls `submit_review_wechat_article` with project files. This saves versioned snapshots and SHA-256 checksums and stops at `awaiting_review`. The default preview is local.
2. Give feedback in the same conversation, or mention the squad with the article title and version in the same project. Codex uses `recent_wechat_article` and `status_wechat_article` to resume. Each revision reopens the handoff budget. Layout changes go to Coder. Content changes go through writing, review and formatting. A new version needs new approval.
3. Human approval alone authorizes no channels. Example request: “@WeChat-Article I approve v2 of the Multica article. Publish it to redig.ai only.” A later request can add WeChat without rewriting the article.

The host records the human message, version, digest and selected channels. Python trusts the host to identify an authentic user instruction. It checks the files and channel before issuing an exclusive reservation. Codex performs the external steps using Computer Use for WeChat or the site's repository and deployment workflow. The tools themselves store state locally and do not send posts or push commits.

Record verified public URLs individually. `failed` permits a retry only after confirming nothing went live. `unknown` locks that channel until reconciliation. After a lost response, inspect status before continuing. Use the latest revision for each change. Repeating a successful channel in the same version is blocked. A newer version points to the existing publication for an update. Retain the same run ID for these protections.

Runs and version files are under `~/.local/state/righty/runs` or the corresponding `$XDG_STATE_HOME` path. Old article runs remain accessible by ID. Review and publication tools are generic. Configure `[publishing.<squad-id>]` with channel IDs and HTTPS URL prefixes ending in a slash to enable the review gate for new runs.

## How it works

Each bot gets a Codex plugin backed by a local Python MCP server. Codex passes the task, working directory and relevant conversation context to the plugin. The runner checks the directory against the project's MCP roots, using its startup directory when the client doesn't advertise roots. It reads the bot configuration, launches the CLI and returns the run ID, status, model information and final answer.

Each call starts a fresh task. The default total timeout is 1800 seconds and the default stdout inactivity timeout is 600 seconds. Set `timeout` and `idle_timeout` per bot, each from 1 to 3600 seconds. Existing explicit `timeout` values retain their total-limit meaning. Active output resets the inactivity timer. stderr alone does not reset it. Grok JSON output may stay silent until the final reply, so its inactivity budget must cover that wait. The runner reports CLI errors, timeouts and missing answers. Cancellation stops the CLI process group. Child Codex processes run with plugin loading disabled to prevent recursive delegation.

## Run the tests

```sh
uv run --locked python -m unittest discover -s tests -v
```

The suite runs locally with test doubles and covers routing, model arguments, project roots, configuration changes, plugin sync, squads, CLI failures, timeouts and cancellation.

Worker diagnostics are saved under `~/.local/state/righty/workers/<run_id>/` (or `$XDG_STATE_HOME/righty/workers/`). Run `righty status` to inspect the 20 most recently updated workers, or `righty status <run_id>` for one worker. Status snapshots contain timings, event counts, tool step identifiers and the agy conversation ID. Antigravity also writes its own `agy.log` there. Returned results include `progress_path`, `log_path` for agy, and `timeout_kind` (`total` or `idle`) on timeout. Squad checkpoints retain the diagnostic links. Snapshots exclude response deltas and tool arguments. CLI logs may contain task details. These local files persist until removed. Reconnect plugins after upgrading to load the updated runner.
