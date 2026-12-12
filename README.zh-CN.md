# Righty

**Get the right agent for the job.**

[English](README.md) · **简体中文**

在 Codex 桌面输入框里输入 `@`，选一个有名字的机器人，把任务交给它绑定的本机 CLI。回复会回到发起任务的聊天。

| 选择 | 运行程序 | 初始配置 |
| --- | --- | --- |
| `@Creator` | Antigravity CLI (`agy`) | Gemini 4 Neon Medium，负责创作、改写和编辑 |
| `@Tasker` | Grok CLI (`grok`) | Grok 4.7，推理强度 high，负责轻量任务和事实核对 |
| `@Researcher` | Antigravity CLI (`agy`) | Gemini 4 Hydrogen High，负责调研 |
| `@Coder` | Codex CLI (`codex exec`) | 使用 `gpt-6.3-astra` 编码和审查，推理强度为 `high` |
| `@Reviewer` | Antigravity CLI (`agy`) | Gemini 4 Carbon Medium，独立审核质量和风险 |

## 安装

适用于 macOS 和 Linux 本地项目。需要 Python 3.11+、[uv](https://docs.astral.sh/uv/)、支持 `codex plugin` 的 Codex CLI，以及所选角色使用的已登录 CLI。可用 `agy models`、`grok models` 核对自己账号下的模型 ID。

```sh
git clone https://github.com/yikebocai/righty.git
cd righty
uv sync --locked
uv run --locked righty sync
```

在 Codex 桌面打开一个本地项目会话，输入 `@Coder` 并从候选中选中插件，再输入「审查当前 diff，重点看重试会不会重复发布」。已打开的 App 如尚未刷新插件列表，可重新启动。可用以下命令检查已安装的角色。

```sh
codex plugin list --marketplace righty
```

参见[配置示例](#配置示例)，查看一份完整的 `bots.toml` 和五个指令文件的写法。

## 配置角色

在 `[bots.<id>].instructions` 中写明角色的通用职责、工作方法和交付标准。单独点名和小队分派都会把这段指令传给成员的 CLI。业务流程、交接条件和验收要求写在 `[squads.<id>].instructions` 中，由 Codex 队长读取，分派时把相关要求和材料传给成员。例如，Reviewer 负责独立核实依据。WeChat-Article 则要求主编提供稿件和来源，让 Reviewer 在排版前明确给出审校结论。

首次同步会创建 `~/.config/righty/bots.toml`。每个角色有稳定的 ID、自定义显示名称、CLI、模型和指令。新安装使用仓库内的初始配置。[查看默认配置](righty/defaults.toml)

编辑已有角色的配置表可以调整其职责。要新增角色，请使用新的 ID 和显示名，保存后运行同步。

```toml
[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "依据任务目标独立审核，核实证据，按影响列出问题并说明待核实项。除非明确要求，否则不修改审核对象。"
timeout = 1800
idle_timeout = 600
```

用 `provider` 选择 `agy`、`grok` 或 `codex`。三者都可配置 `model` 和 `effort`，省略的字段由 CLI 自行决定。Righty 会原样传递模型 ID，包括 `gemini-4-neon-high` 这类带档位的名称。`effort` 分别对应 Antigravity 的 `--effort`、Grok 的 `--reasoning-effort` 和 Codex 的 `model_reasoning_effort`。

Coder 默认使用 `model = "gpt-6.3-astra"` 和 `effort = "high"`。模型是否可用取决于 CLI 版本和账号。如果本机安装了多个版本，可在该角色的配置表中用 `executable` 指定 CLI 可执行文件的绝对路径。省略时，Righty 按 `PATH` 查找对应的 CLI。

修改 CLI、模型、指令、推理强度或超时后，下次调用即会读取。新增、改名或删除角色后，在仓库目录重新运行 `uv run --locked righty sync`。也可以用 `righty --config /absolute/path/bots.toml sync` 选择配置文件。同步生成的 marketplace 默认位于 `~/.local/share/righty`，插件使用安装时的 Python 环境。移动仓库或重建环境后请再同步一次。

省略 `sandbox` 时，当前会话的 shell 默认以跳过工具确认、关闭 CLI 沙箱的方式启动成员。成员可修改宿主进程有权访问的文件。单独点名和小队分派都使用此设置。要单独限制某个成员，可给 Codex 设置 `read-only` 或 `workspace-write`；给 Antigravity 或 Grok 设置 `read-only` 会启用对应 CLI 的计划模式和沙箱。

Antigravity 通过标准输入接收一条 stream-json 消息。非交互调用遇到需要确认的工具且未产出答复时，Righty 返回 `permission_denied` 和被拒的操作类型。已有 diff 或源码片段时，可以随任务一起传给成员。

## 配置小队

在 Codex 输入框选择 `@Studio`，例如「请让 Researcher 比较这两个方案，再让 Creator 根据比较结果写一段建议」。所有小队均由当前 Codex 会话担任队长，读取成员职责和小队指令，选择成员并给出具体任务。成员返回后，队长可以把相关成果传给下一位成员、交付最终结果，或说明需要补充什么。

新安装默认包含 Studio 和 WeChat-Article。下面展示其配置结构。要创建另一支小队，复制此配置并修改小队 ID、显示名和成员列表。`members` 列出可接单的 Bot。每个 Bot 可参加多个小队。

```toml
[squads.studio]
name = "Studio"
members = ["creator", "researcher", "coder", "tasker"]
instructions = "按需选择成员，分派时明确任务、相关材料和验收条件。核对每次结果后再决定下一步或交付。"
max_handoffs = 3
```

新增、改名或删除小队后运行 `righty sync`，已有小队的指令和名单在下次调用时生效。旧配置中的 `leader` 字段会被忽略，只有 `members` 中列出的 Bot 才参与分派。

每个成员只与 Codex 队长交互。队长根据小队指令和实际结果决定下一步，负责传递材料、验收结果和执行明确交给队长的操作。成员职责范围内的工作和返修都要分派。插件通过 MCP 服务级指令下发通用调度规则，启动和恢复小队时还会在 `system_prompt` 字段中返回同一份规则。宿主自行管理原生系统消息。

成员执行报错后，队长先检查操作是否已部分生效，确认可以安全重试，再用最新修订号向同一成员重派原任务，可在上下文中补充纠正信息。同一轮小队运行中，只有同一成员执行相同任务文本连续报错两次，`fallback_allowed` 才会变为真。取消、中断和重复发送同一请求都不能获得代办资格。审核结论为需修改也属于正常交付。

代办只限当前失败的这一项。队长用 `record_fallback_<小队名>` 登记代办结果后继续分派。程序会校验资格、单独记录代办并清除本次资格，拒绝对空任务或尚未解决的分派直接结单。插件无法检查宿主在工具之外自行完成的工作。

小队串行分派，默认额度为 3 次成功的成员交付。失败、中断和队长代办都不占用额度。每个 Bot 沿用自己的 CLI、模型和超时，运行记录会保存任务、分派和交付物以便重启后继续。

每次分派必须携带运行 ID 和修订号。响应丢失时，用原修订号重发同一次请求；确认已有结果后，再用最新修订号发起下一次分派。选中可写成员时，由当前会话的 shell 执行该项任务。

## 配置示例

如果默认配置文件不存在，首次执行 `uv run --locked righty sync` 会创建以下目录和文件。下方示例定义了五个 Bot 和一个小队。包含 Studio 的完整配置见 [defaults.toml](righty/defaults.toml) 和 [instructions/](righty/instructions)。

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

将下面的 TOML 与后面的五份 Markdown 文件按上图保存，即可组成一套独立配置。已有配置请修改对应的表，避免重复定义同一个 ID。`members` 中填写 `coder` 这样的 Bot ID，`name` 则是 Codex 中显示的名称，例如 `Coder`。

```toml
[bots.researcher]
name = "Researcher"
provider = "agy"
model = "gemini-4-hydrogen-high"
instructions = "查找一手来源，列出日期、证据和信息缺口。"

[bots.tasker]
name = "Tasker"
provider = "grok"
model = "grok-4.7"
effort = "high"
instructions = "完成轻量任务，直接返回结论和待核实项。"

[bots.creator]
name = "Creator"
provider = "agy"
model = "gemini-4-neon-medium"
instructions = "面向目标读者撰写和修订内容，保留已核实的事实。"

[bots.reviewer]
name = "Reviewer"
provider = "agy"
model = "gemini-4-carbon-medium"
instructions = "对照目标独立审核，给出结论和每个问题的依据。"

[bots.coder]
name = "Coder"
provider = "codex"
model = "gpt-6.3-astra"
effort = "high"
instructions = "按要求实现变更，说明验证结果。"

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

### `instructions/` 下的文件

以下五个示例分别保存到对应文件中。点击文件名可查看内置完整版。Bot 和小队都可以混用内联文字与本地 `.md`、`.txt` 文件。每个 `@include` 单独占一行，按出现顺序加载。相对路径从 `bots.toml` 所在目录算起，也支持绝对路径和 `~/`。

Codex 队长读取小队的全部指令。用 `## @coder` 标记的段落还会在本小队分派任务时直接交给 Coder，范围到下一个二级标题或合并后的指令末尾为止。

#### [`instructions/wechat-article.md`](righty/instructions/wechat-article.md)

```markdown
## 创作与审核
Researcher 收集来源，Tasker 交叉核查关键事实。
Creator 撰写初稿，Reviewer 明确给出通过结论或必须修改的内容。
审校通过后，先让 Coder 生成微信版 article.html，再制作 Redig 页面和目录条目。
将文稿、微信封面、两份预览、目录条目和相关资源一起提交人工审核，等待用户反馈。
```

#### [`instructions/wechat-cover.md`](righty/instructions/wechat-cover.md)

```markdown
## 微信公众号封面
交付微信版时，Codex 主编根据审定稿用内置图像生成工具创作一张横版封面。
将主体放在中央，兼顾宽幅和方形裁切。保存为稿件目录下的 cover.png。
封面与 article.html 一起送审，换图后重新送审。只做网站时跳过。
```

#### [`instructions/wechat-redig.md`](righty/instructions/wechat-redig.md)

```markdown
## @coder
制作 Redig 版时，参照 my-website/articles/ 下已有文章的结构。
生成 my-website/articles/<slug>/index.html，复用 /brand.css 和 /articles/article.css。
在稿件目录的 redig-entry.html 中保存一条完整的列表项，保留网站原目录不动。
去掉微信复制按钮和内联样式。不要提交或推送。
```

#### [`instructions/wechat-publish.md`](righty/instructions/wechat-publish.md)

```markdown
## Codex 队长负责发布
微信端由 Codex 用内置 Computer Use 操作默认浏览器。核对账号，填写指定作者。
从 article.html 复制富文本并粘贴到编辑器，单独上传同一版 cover.png 并核对裁切。
保存草稿，确认封面已保留，返回核验过的读者预览链接。
微信预览不正式发表。用户授权网站发布时，仅为 redig 登记发布操作。
将审定条目合入 articles/index.html，更新 sitemap.xml，只提交本篇变更。
推送网站仓库的 main 分支触发 Vercel 自动部署，核验线上文章后记录正式链接。
结果不明时先核实，避免重复发布。
```

#### [`instructions/wechat-style.md`](righty/instructions/wechat-style.md)

```markdown
## @coder
仅用于微信公众号 HTML。正文 16px，行高 1.88，文字颜色 #273439。
小标题 20px，左侧边线颜色 #13776e。将样式写入元素的 style 属性。
分别提供复制标题、摘要和正文的按钮。
复制正文时从摘要开始，排除标题和工具栏。
```

### 让配置生效

只引用可信的本地文件。修改指令文件后，下次调用自动读取，无需同步。文件缺失、内容为空或嵌套引用都会报错。新增、改名或删除 Bot 或小队后，在仓库目录运行 `uv run --locked righty sync`。

同步会保留已有配置。升级时，从 [instructions/](righty/instructions) 补齐缺少的文件，按需合并对应的 TOML 配置表。使用前请核对网站目录、渠道地址和发布步骤。

## 人工审核与发布

可以从包含稿件和 `my-website` 的共同工作区启动，也可以直接打开 `my-website` 并将稿件放入 `drafts/`。默认先生成微信版 `article.html`，再生成网站版 `my-website/articles/<slug>/index.html`。网站目录条目 `redig-entry.html` 先保存在稿件目录。Codex 主编用内置图像生成工具制作一张微信封面 `cover.png`，与两份预览一起交给用户审核。仅换封面时复用正文，单独发布网站时无需微信封面。可选的 `required_files` 按渠道指定要纳入审核的文件，每个相对路径模式都要匹配至少一个项目内的送审文件。授权与开始发布时都会检查。仅有微信稿的旧版本需要补做网站版并送审后才能发布到网站。

可在本机 `instructions/wechat-publish.md` 或本次请求中指定公众号作者。用户要微信预览时，Codex 用内置 Computer Use 操作默认浏览器，粘贴富文本、单独上传封面、保存草稿并返回核验过的官方预览链接。若平台无法提供链接，说明具体原因。正式发表需要另行明确授权。

微信预览和 redig.ai 正式发布同时进行时，只给 `redig` 正式发布授权。Codex 更新文章目录和站点地图，只提交本篇变更，推送网站仓库的 `main` 分支。Vercel 自动部署后，Codex 核对线上文章，分开报告两个渠道的结果。

1. 点名 `@WeChat-Article` 创作。审校和排版完成后，主编通过 `submit_review_wechat_article` 登记项目内的交付文件，保存版本快照和 SHA-256，停在 `awaiting_review`。默认交付本地预览。
2. 在原对话提意见，或在同一项目点名小队并给出文章标题和版本。主编通过 `recent_wechat_article` 和 `status_wechat_article` 恢复原任务。每轮人工修改都有独立分派额度。调整排版只调用 Coder，内容修改重新经过创作、审校和排版。新版本需要重新人审。
3. 只说“审核通过”不会授权发布。可以说“@WeChat-Article，Multica 文章 v2 审核通过，只发布到 redig.ai”。之后可追加“把同一版也发布到微信公众号”，无需重新创作。

主编记录用户原话、版本、哈希和选定渠道。用户身份和真实意图由宿主判断。Python 校验源文件与快照、渠道及发布记录后，才为单一渠道登记一次发布操作。Codex 主编通过 Computer Use 操作微信公众号，通过网站仓库和部署流程发布网站。工具只管理本地状态，不会自行发文或推送代码。

各渠道分别记录核实过的正式 URL。仅确认未发出时才登记 `failed` 并重试。结果不明时登记 `unknown`，先核实该渠道再继续，其他已授权渠道仍可独立处理。请求丢失时先查状态，每次操作使用最新修订号。同一版本已成功的渠道禁止重复发布，新版本会提示更新原地址。请沿用同一运行 ID。

运行记录和版本文件位于 `~/.local/state/righty/runs` 或对应的 `$XDG_STATE_HOME` 目录。旧文章任务仍可按 ID 恢复。其他小队也可用 `[publishing.<小队ID>]` 设置渠道 ID 和以斜杠结尾的 HTTPS 地址前缀，为新任务启用人审。

## 工作方式

每个角色安装为独立的 Codex 插件，包含一条委派指令和一个绑定角色的 stdio MCP 工具。主会话将本次任务、实际工作目录和必要的前文交给工具。运行器校验目录属于 MCP 客户端声明的项目范围；客户端未声明根目录时，使用 MCP 进程的启动目录。运行器从配置读取模型，用参数数组启动 CLI，并返回本次运行的 ID、状态、模型信息和最终答复。

每次调用都是独立任务。需要引用前文时，主会话会提取相关内容。默认总时限为 1800 秒，连续无标准输出的时限为 600 秒，分别用 `timeout` 和 `idle_timeout` 配置，范围均为 1 至 3600 秒。已有显式 `timeout` 配置继续表示总时限。收到标准输出会重置无活动计时，stderr 单独输出不会重置。Grok 的 JSON 输出可能一直等到最终答复才出现，其无活动时限需要覆盖这段等待。CLI 失败、超时和缺少最终输出都会返回错误。调用取消时，运行器会结束本次 CLI 进程组。子 Codex 禁用插件加载以避免重复点名。

## 开发验证

```sh
uv run --locked python -m unittest discover -s tests -v
```

测试覆盖默认路由、模型参数、工作目录、配置更新、插件同步、CLI 错误、超时和取消。上述测试在本机运行，无需向模型发起请求。

运行诊断保存在 `~/.local/state/righty/workers/<run_id>/`，设置 `XDG_STATE_HOME` 时使用该目录下的 `righty/workers/`。运行 `righty status` 查看最近更新的 20 次运行，或用 `righty status <run_id>` 查看指定运行。状态文件记录耗时、最后活动时间、事件数、工具步骤及 agy 会话 ID。Antigravity 的独立日志为同目录的 `agy.log`。调用结果携带 `progress_path`、agy 的 `log_path`，超时时包含 `timeout_kind`（`total` 或 `idle`），小队检查点也保留诊断链接。状态快照省略响应增量和工具参数，CLI 自身的日志可能包含任务细节。这些本地文件保留到手动清理。升级后重新连接插件以加载新版运行器。
