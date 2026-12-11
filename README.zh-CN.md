# Bot Picker

[English](README.md) · **简体中文**

在 Codex 桌面输入框里输入 `@`，选一个有名字的机器人，把任务交给它绑定的本机 CLI。回复会回到发起任务的聊天。

| 选择 | 运行程序 | 初始配置 |
| --- | --- | --- |
| `@Creator` | Antigravity CLI (`agy`) | Gemini 4 Neon Medium，负责写作 |
| `@Tasker` | Grok CLI (`grok`) | Grok 4.7，推理强度 high，负责拆解任务 |
| `@Researcher` | Antigravity CLI (`agy`) | Gemini 4 Hydrogen High，负责调研 |
| `@Coder` | Codex CLI (`codex exec`) | 沿用 CLI 默认模型，只读代码审查 |

## 安装

适用于 macOS 和 Linux 本地项目。需要 Python 3.11+、[uv](https://docs.astral.sh/uv/)、支持 `codex plugin` 的 Codex CLI，以及所选角色使用的已登录 CLI。可用 `agy models`、`grok models` 核对自己账号下的模型 ID。

```sh
git clone https://github.com/yikebocai/bot-picker.git
cd bot-picker
uv sync --locked
uv run --locked bots sync
```

在 Codex 桌面打开一个本地项目会话，输入 `@Coder` 并从候选中选中插件，再输入「审查当前 diff，重点看重试会不会重复发布」。已打开的 App 如尚未刷新插件列表，可重新启动。可用以下命令检查已安装的角色。

```sh
codex plugin list --marketplace bot-picker
```

## 配置角色

首次同步会创建 `~/.config/bot-picker/bots.toml`。每个角色有稳定的 ID、自定义显示名称、CLI、模型和指令。新安装使用仓库内的初始配置。[查看默认配置](bot_picker/defaults.toml)

例如，要新增一个可审核代码和文章的 Reviewer，把下面这段加到配置文件末尾，再运行一次同步。

```toml
[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "审核提交的材料。审代码时给出缺陷的位置和影响，审文章时核对事实与来源。"
sandbox = "read-only"
timeout = 180
```

用 `provider` 选择 `agy`、`grok` 或 `codex`。`agy` 和 `grok` 需要完整模型 ID，`codex` 可省略 `model` 以沿用本机默认设置。Grok 的 `effort` 可填 `low`、`medium` 或 `high`；Antigravity 的档位包含在模型 ID 中，例如 `gemini-4-neon-high`。

修改 CLI、模型、指令、推理强度或超时后，下次调用即会读取。新增、改名或删除角色后，在仓库目录重新运行 `uv run --locked bots sync`。也可以用 `bots --config /absolute/path/bots.toml sync` 选择配置文件。同步生成的 marketplace 默认位于 `~/.local/share/bot-picker`，插件使用安装时的 Python 环境。移动仓库或重建环境后请再同步一次。

如果某个 Codex 角色需要写代码，可单独设置 `sandbox = "workspace-write"`。它会把执行交回当前会话的 shell，在宿主权限范围内启动子 Codex。默认 Coder 使用只读沙箱，Antigravity 和 Grok 使用各自的 plan 模式及沙箱。

## 配置小队

在 Codex 输入框选择 `@Studio`，例如「请让 Researcher 比较这两个方案，再让 Creator 根据比较结果写一段建议」。当前 Codex 会话默认担任队长，读取成员职责和小队指令，选择成员并给出具体任务。成员返回后，队长可以安排下一位成员、交付最终结果，或说明需要补充什么。前一位成员的交付物会随下一次分派传递，最终结果附带实际调用顺序。

新安装默认包含 Studio。下面展示其配置结构。要创建另一支小队，复制此配置并修改小队 ID、显示名和成员列表。`members` 列出可接单的 Bot。每个 Bot 可参加多个小队。

```toml
[squads.studio]
name = "Studio"
members = ["creator", "researcher", "coder", "tasker"]
instructions = "按需分派写作、调研和代码审查，交付前核对成员结果。"
max_handoffs = 3
```

新增、改名或删除小队后运行 `bots sync`，已有小队的指令和名单在下次调用时生效。省略 `leader` 即由当前 Codex 会话直接分派和汇总，无需启动队长 CLI。若希望固定由某个 Bot 协调，可以设置 `leader = "tasker"` 并将 `tasker` 从成员列表移除。一次点名对应一次串行协作，默认最多分派 3 次。队长可以提前交付。成员运行失败或超过分派上限时，会报告错误和已有交付物。每个 Bot 沿用自己的 CLI、模型和超时，宿主协调的分派凭据有效期为一小时，显式队长运行的总超时为一小时。

默认模式下，Codex 在对话里分派成员，只有选中可写成员时才把该任务交给宿主 shell。显式配置的 Bot 队长使用只读模式协调；这种小队包含可写成员时，整个运行交给宿主 shell。

## 公众号文章流程

对于由当前 Codex 带队、包含 `researcher`、`tasker`、`coder` 和 `reviewer` 的小队，在对应的小队配置中设置 `workflow = "wechat-article"` 和 `max_handoffs = 9`。变更流程类型后运行 `bots sync`，再重新连接插件。

程序依次执行调研、轻量核对、撰稿、独立审核和 HTML 排版。退修会将稿件交回 Coder，再次提交 Reviewer。排版后的正文须与审核通过的段落一致。当前 Codex 使用 Computer Use 打开官方草稿预览，核对内容后记录读者链接。如果用户只要文稿，可以停在审核通过的 HTML。

可以对 Codex 说“查看这次运行的分派记录”，或“继续运行 `<run_id>`，调研先聚焦这一个问题”。每次运行有独立的 ID 和修订号。在同一项目中凭运行 ID 可以查看进度、读取已保存的产物，或在重启后接着执行。重复提交旧修订号只返回已有进度。推荐的 9 次分派额度给调研超时后的一次聚焦重试和稿件退修留出空间。额度或单次工具时限不足以自动重试时，失败记录会保留。选题、素材及工作稿保存在本机 `~/.local/state/bot-picker/articles`（或 `$XDG_STATE_HOME/bot-picker/articles`）；删除某次已结束运行的目录即可清理对应记录。

## 工作方式

每个角色安装为独立的 Codex 插件，包含一条委派指令和一个绑定角色的 stdio MCP 工具。主会话将本次任务、实际工作目录和必要的前文交给工具。运行器校验目录属于 MCP 客户端声明的项目范围；客户端未声明根目录时，使用 MCP 进程的启动目录。运行器从配置读取模型，用参数数组启动 CLI，并返回本次运行的 ID、状态、模型信息和最终答复。

每次调用都是独立任务。需要引用前文时，主会话会提取相关内容。默认超时为 300 秒，可按角色设置为 1 至 3600 秒。CLI 失败、超时和缺少最终输出都会返回错误。调用取消时，运行器会结束本次 CLI 进程组。子 Codex 禁用插件加载以避免重复点名。

## 开发验证

```sh
uv run --locked python -m unittest discover -s tests -v
```

测试覆盖默认路由、模型参数、工作目录、配置更新、插件同步、CLI 错误、超时和取消。上述测试在本机运行，无需向模型发起请求。
