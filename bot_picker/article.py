"""Checkpointed editorial workflow for a Codex-led WeChat article squad."""
import asyncio
import fcntl
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .runner import run


WORKERS = {"research": "researcher", "check": "tasker", "draft": "coder",
           "review": "reviewer", "html": "coder"}
PROMPTS = {
    "research": "你是资料员。直接返回 JSON 的 report 字段。先整理用户提供的材料，给出最关键的证据和对应来源；只在需要时核验少量官方资料。无法联网时注明待核实项，使用已有证据。如只提供测试资料，仅引用该资料。",
    "check": "只核对资料中一项最重要的数据或事实，返回来源、口径及差异。",
    "draft": "本环节你担任公众号作者。以原稿、research、check 为依据直接撰写给读者的完整文章。文件路径、工具状态、审稿过程属于工作记录，正文只写文章本身。若有退修意见，修订上一版。按 schema 返回标题、摘要和按顺序排列的纯文本段落（包括小标题、来源链接），不使用 Markdown 标记。",
    "review": "直接在回复中给出审校结论：对照输入里的 draft、research 和 check；本阶段仅评审这些已有材料，不需要访问文件、创建计划或调用外部工具。按 JSON schema 返回 verdict（approve 或 revise）和 notes（审核依据和必要的修改意见）。证据不足请返回 revise。",
    "html": "仅为已通过的正文段落生成 HTML 排版片段。按原顺序逐字保留所有段落及来源 URL，每段使用一个 p 或 h2 或 h3 元素，可在段内使用 strong、em、br。不要重复标题和摘要，不加属性。按 schema 返回 html。",
}


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


STRING = {"type": "string"}
SCHEMAS = {
    "research": object_schema(report=STRING),
    "draft": object_schema(title=STRING, summary=STRING, paragraphs={"type": "array", "items": STRING}),
    "review": object_schema(verdict={"type": "string", "enum": ["approve", "revise"]}, notes=STRING),
    "html": object_schema(html=STRING),
}


class ArticleHTML(HTMLParser):
    """Read text per block while allowing a small rich-text vocabulary."""
    def __init__(self):
        super().__init__()
        self.stack = []
        self.blocks = []
        self.markup = []

    def handle_starttag(self, tag, attrs):
        if attrs:
            raise ValueError("HTML contains unsupported attributes")
        if not self.stack and tag in {"p", "h2", "h3"}:
            self.blocks.append("")
        elif self.stack and tag == "br":
            self.blocks[-1] += "\n"
            self.markup.append("<br>")
            return
        elif not self.stack or tag not in {"strong", "em"}:
            raise ValueError(f"Unexpected HTML element: {tag}")
        self.stack.append(tag)
        self.markup.append(f"<{tag}>")

    def handle_startendtag(self, tag, attrs):
        if tag != "br":
            raise ValueError("Only br may be self-closing")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("Unbalanced HTML tags")
        self.markup.append(f"</{tag}>")

    def handle_data(self, data):
        if self.stack:
            self.blocks[-1] += data
            self.markup.append(escape(data, quote=False))
        elif data.strip():
            raise ValueError("Text outside an HTML block")


def artifact(stage, text, previous):
    if stage not in SCHEMAS:
        if not text.strip():
            raise ValueError("Missing worker output")
        return text
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("Expected a structured member response")
    fields = SCHEMAS[stage]["properties"]
    if any(not isinstance(value.get(k), str) or not value[k].strip() for k in fields if k != "paragraphs"):
        raise ValueError(f"Missing {stage} fields")
    if stage == "research":
        return value["report"]
    if stage == "draft":
        parts = value.get("paragraphs")
        if not isinstance(parts, list) or not parts or not all(isinstance(p, str) and p.strip() for p in parts):
            raise ValueError("Missing article paragraphs")
    elif stage == "review" and value["verdict"] not in ("approve", "revise"):
        raise ValueError("Missing explicit approve/revise verdict")
    elif stage == "html":
        parser = ArticleHTML()
        parser.feed(value["html"])
        parser.close()
        def normalized(blocks):
            return [" ".join(x.split()) for x in blocks]
        if parser.stack or normalized(parser.blocks) != normalized(previous["draft"]["paragraphs"]):
            raise ValueError("HTML text differs from the reviewed draft")
        value["html"] = "".join(parser.markup)
    return {k: value[k] for k in fields}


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


def snapshot(state, *, details=False):
    result = {k: state[k] for k in ("run_id", "stage", "status", "attempts")}
    result["revision"] = len(state["attempts"])
    result["saved"] = list(state["outputs"])
    if details:
        result["outputs"] = state["outputs"]
        result["superseded"] = state.get("superseded", [])
    if state["stage"] in ("preview", "done"):
        draft = state["outputs"]["draft"]
        result["article"] = {"title": draft["title"], "summary": draft["summary"],
                             "html": state["outputs"]["html"]["html"]}
    if state.get("error"):
        result["error"] = state["error"]
    if state["status"] == "blocked" and not result.get("error") and state["attempts"]:
        result["error"] = state["attempts"][-1].get("error", "Article is blocked")
    if state.get("preview_url"):
        result["preview_url"] = state["preview_url"]
    return result


class ArticleRuns:
    def __init__(self, config, key, directory=None):
        self.config = config
        self.key = key
        state_home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        self.directory = directory or state_home / "bot-picker/articles"

    def start(self, project, task, context):
        if not task.strip():
            raise ValueError("Article task must contain text")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        run_id = str(uuid.uuid4())
        folder = self.directory / run_id
        folder.mkdir(mode=0o700)
        state = dict(run_id=run_id, project=str(project), squad=self.key, config=str(self.config),
                     task=task, context=context, stage="research", status="ready", attempts=[], outputs={})
        save(folder / "state.json", state)
        return snapshot(state)

    def folder(self, run_id):
        if str(uuid.UUID(run_id)) != run_id:
            raise ValueError("Invalid run ID")
        folder = self.directory / run_id
        if not folder.is_dir():
            raise ValueError("Unknown article run")
        return folder

    def read(self, path, project):
        state = json.loads(path.read_text())
        if (state["project"], state["squad"], state["config"]) != (str(project), self.key, str(self.config)):
            raise ValueError("Article run belongs to another project or squad")
        return state

    def status(self, run_id, project, details=False):
        try:
            with self.locked(run_id, project) as (_, state):
                return snapshot(state, details=details)
        except BlockingIOError:
            # Atomic checkpoint replacement lets readers inspect an active worker.
            return snapshot(self.read(self.folder(run_id) / "state.json", project), details=details)

    @contextmanager
    def locked(self, run_id, project):
        folder = self.folder(run_id)
        with (folder / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = folder / "state.json"
            state = self.read(path, project)
            if state["status"] == "running":
                state["attempts"][-1].update(status="interrupted", error="Worker was interrupted")
                state["status"] = "blocked"
                save(path, state)
            yield path, state

    async def advance(self, run_id, project, revision, squad, bots, focus="", *, through=False):
        try:
            with self.locked(run_id, project) as (path, state):
                attempts = state["attempts"]
                if revision != len(attempts) or state["stage"] not in WORKERS:
                    return snapshot(state)
                deadline = time.monotonic() + 3600
                while state["stage"] in WORKERS:
                    if len(attempts) >= squad.max_handoffs:
                        state.update(status="blocked", error="Handoff budget exhausted")
                        save(path, state)
                        break
                    if len(attempts) > revision:
                        next_timeout = bots[WORKERS[state["stage"]]].timeout
                        if next_timeout >= deadline - time.monotonic():
                            break  # Leave a completed checkpoint for the next MCP call.
                    await self.step(path, state, project, bots, focus)
                    focus = ""
                    if (len(attempts) == 1 and state["stage"] == "research"
                            and attempts[-1].get("error_kind") == "timeout"
                            and squad.max_handoffs > 5
                            and bots["researcher"].timeout < deadline - time.monotonic()):
                        await self.step(path, state, project, bots, focus)
                    if state["status"] == "blocked" or not through:
                        break
                return snapshot(state)
        except BlockingIOError:
            return self.status(run_id, project)

    async def step(self, path, state, project, bots, focus):
        stage = state["stage"]
        attempts = state["attempts"]
        member = WORKERS[stage]
        out = state["outputs"]
        brief = {"article_request": state["task"], "source_material": state["context"]}
        for k in {"research": (), "check": ("research",), "draft": ("research","check","draft","review"),
                  "review": ("research","check","draft"), "html": ("draft",)}[stage]:
            if k in out:
                brief[k] = out[k]
        prompt = PROMPTS[stage]
        if focus:
            prompt += "\n本次聚焦：" + focus
        if stage == "research" and attempts:
            prompt += "\n上次未完成。只核验最关键的一项事实，交回来源和仍待核验的清单。"
        if attempts and attempts[-1].get("error"):
            brief["previous_attempt_error"] = attempts[-1]["error"]
        attempt = {"stage": stage, "bot": member, "status": "running",
                   "started_at": datetime.now(timezone.utc).isoformat()}
        attempts.append(attempt)
        state["status"] = "running"
        state.pop("error", None)
        save(path, state)
        try:
            # All editorial work is returned as text. This path never grants filesystem writes.
            reply = await run(member, replace(bots[member], sandbox="read-only"), project, prompt,
                              json.dumps(brief, ensure_ascii=False), schema=SCHEMAS.get(stage))
            attempt["worker_run_id"] = reply["run_id"]
            if reply["status"] != "completed":
                attempt["error_kind"] = reply.get("error_kind", "worker_error")
                raise ValueError(reply["error"])
            product = artifact(stage, reply["text"], out)
            if stage in out:
                state.setdefault("superseded", []).append({"stage": stage, "artifact": out[stage]})
            out[stage] = product
            attempt["status"] = "completed"
            if stage == "review":
                attempt["verdict"] = product["verdict"]
                state["stage"] = "html" if product["verdict"] == "approve" else "draft"
            else:
                state["stage"] = {"research":"check","check":"draft","draft":"review","html":"preview"}[stage]
            state["status"] = "awaiting_preview" if state["stage"] == "preview" else "ready"
        except asyncio.CancelledError:
            attempt.update(status="interrupted", error="Worker was cancelled")
            state["status"] = "blocked"
            raise
        except (ValueError, OSError) as exc:
            attempt.update(status="error", error=str(exc))
            state["status"] = "blocked"
        finally:
            save(path, state)

    def preview(self, run_id, project, url):
        with self.locked(run_id, project) as (path, state):
            if state["stage"] == "done" and state.get("preview_url") == url:
                return snapshot(state)
            if state["stage"] != "preview":
                raise ValueError("Preview requires reviewed, validated HTML")
            parts = urlsplit(url)
            query = parse_qs(parts.query, keep_blank_values=True)
            short_link = (parts.path.startswith("/s/") and bool(parts.path[3:])
                          and "/" not in parts.path[3:] and parts.path[3:] not in (".", ".."))
            long_link = parts.path == "/s" and all(query.get(k, [""])[0] for k in ("__biz", "mid", "idx"))
            if (parts.scheme != "https" or parts.netloc != "mp.weixin.qq.com"
                    or "token" in query or not (short_link or long_link)):
                raise ValueError("Expected an official WeChat article reader URL")
            state.update(stage="done", status="completed", preview_url=url)
            save(path, state)
            return snapshot(state)
