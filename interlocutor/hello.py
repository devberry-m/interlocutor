"""What an agent hears when a new chat starts: how to use the knowledge base in this project, or to ask that.

Claude Code, Codex and Antigravity each run a `SessionStart` hook at that moment and pass its reply to the model.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from interlocutor.config import InterlocutorConfig
from interlocutor.files import read_object, write_object
from interlocutor.projects import choices_for, describe, project_folder

OUR_COMMAND_RE = re.compile(r" hello --agent [\w-]+$")
# Compacting a chat can drop what was said at its start. A resumed chat still has it.
CHAT_STARTS = "startup|clear|compact"
NOTHING = "{}"


@dataclasses.dataclass(frozen=True)
class Tool:
    name: str
    command: str
    # Where the tool keeps the user's own hooks.
    file: Callable[[], Path]
    # Puts a hook into those settings, or takes ours out when there is none.
    put: Callable[[dict, dict | None], None]
    # How the tool wants text for the model.
    reply: Callable[[str], dict]
    # What the user has to do before the hook runs.
    after: str = ""


def _home(variable: str, folder: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / folder)


def _put_grouped(settings: dict, handler: dict | None) -> None:
    """Claude Code and Codex keep hooks in groups, each with the kinds of start it is for."""
    hooks = settings.get("hooks") or {}
    ours = [{"matcher": CHAT_STARTS, "hooks": [handler]}] if handler else []
    groups: list[dict] = []
    found = False
    for group in hooks.get("SessionStart") or []:
        handlers = group.get("hooks") or []
        others = [h for h in handlers if not OUR_COMMAND_RE.search(h.get("command", ""))]
        if len(others) < len(handlers):
            # A new version of our hook takes the place of the old one.
            groups += ours
            ours, found = [], True
            if not others:
                continue
            group = {**group, "hooks": others}
        groups.append(group)
    groups += ours
    if not found and not ours:
        return
    settings["hooks"] = {**hooks, "SessionStart": groups}
    # Leave nothing empty behind.
    if not groups:
        del settings["hooks"]["SessionStart"]
    if not settings["hooks"]:
        del settings["hooks"]


def _put_named(settings: dict, handler: dict | None) -> None:
    """Antigravity keeps each hook under a name of its own."""
    if handler:
        settings["interlocutor"] = {"SessionStart": [handler]}
    else:
        settings.pop("interlocutor", None)


def _reply_grouped(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


TOOLS = {
    "claude-code": Tool(
        name="Claude Code",
        command="claude",
        file=lambda: _home("CLAUDE_CONFIG_DIR", ".claude") / "settings.json",
        put=_put_grouped,
        reply=_reply_grouped,
    ),
    "codex": Tool(
        name="Codex",
        command="codex",
        file=lambda: _home("CODEX_HOME", ".codex") / "hooks.json",
        put=_put_grouped,
        reply=_reply_grouped,
        after="Codex skips a new hook until you approve it: open Codex, type /hooks and trust the one from Interlocutor.",
    ),
    "antigravity": Tool(
        name="Antigravity",
        command="agy",
        file=lambda: Path.home() / ".gemini" / "config" / "hooks.json",
        put=_put_named,
        reply=lambda text: {"injectSteps": [{"systemMessage": {"systemMessage": text}}]},
    ),
}


def launcher() -> list[str]:
    """How to start this program from a hook, which may run with another PATH."""
    script = Path(sys.argv[0]).absolute().with_name("interlocutor")
    return [sys.executable, str(script)] if script.is_file() else [sys.executable, "-m", "interlocutor.cli"]


def _changed(tool: Tool, handler: dict | None) -> dict | None:
    """Return a tool's settings with the hook put in or taken out, or None when that changes nothing."""
    path = tool.file()
    settings = read_object(path)
    before = json.dumps(settings)
    try:
        tool.put(settings, handler)
    except (AttributeError, TypeError) as exc:
        raise ValueError(f"{path} has hooks in an unknown form, so it was left alone") from exc
    return settings if json.dumps(settings) != before else None


def is_on(tool: Tool) -> bool:
    return _changed(tool, None) is not None


def turn(on: bool, start: list[str]) -> list[Tool]:
    """Add the hook to every installed tool, or take it out of all of them. Returns the tools that changed."""
    changes: list[tuple[Tool, dict]] = []
    for tool_id, tool in TOOLS.items():
        if on and not shutil.which(tool.command):
            continue
        # Codex approves a hook by its exact text, so the command has to come out the same every time.
        command = shlex.join([*start, "hello", "--agent", tool_id])
        settings = _changed(tool, {"type": "command", "command": command, "timeout": 15} if on else None)
        if settings is not None:
            changes.append((tool, settings))
    # Nothing is written until every file has been read, so a broken one doesn't leave the job half done.
    for tool, settings in changes:
        write_object(tool.file(), settings)
    return [tool for tool, _ in changes]


def answer(tool_id: str, raw: bytes, load: Callable[[], InterlocutorConfig]) -> str:
    """Reply to a tool's hook. Whatever goes wrong here, the chat has to start as if there were no hook."""
    try:
        event = json.loads(raw)
        folder = event.get("cwd") or event["workspacePaths"][0]
        text = greeting(Path(folder), load().bundle_dir, can_ask=lambda: _is_new_chat_with_a_person(event))
        return json.dumps(TOOLS[tool_id].reply(text)) if text else NOTHING
    except Exception:
        return NOTHING


def greeting(folder: Path, bundle_dir: Path, *, can_ask: Callable[[], bool] = lambda: True) -> str:
    folder = folder.resolve()
    if not bundle_dir.is_dir() or folder.is_relative_to(bundle_dir):
        return ""
    project = project_folder(folder)
    choices = choices_for(project)
    if choices is not None:
        return describe(project, choices, bundle_dir)
    # Folders that hold everything else are no project themselves.
    general = {Path.home().resolve(), Path(tempfile.gettempdir()).resolve(), Path(project.anchor)}
    return offer(project, bundle_dir) if project not in general and can_ask() else ""


def offer(project: Path, bundle_dir: Path) -> str:
    return f"""The project in {project} isn't connected to the user's knowledge base in {bundle_dir} yet. Interlocutor shares that knowledge base between all their projects and agents, and new chats offer to connect a project because `interlocutor hello` is on.

In your first reply, before you work on what they asked for, ask the user which of these they want for this project. They can pick any number, so make it one question with several answers if your tool for asking questions allows that. If another tool also has questions for the start of this chat, ask everything together. Set nothing up without an answer, but don't ask what their message already answers.

1. Look things up: check the knowledge base before working something out from scratch.
2. Project note: write a page about this project in the knowledge base.
3. Automatic notes: record findings and research there without asking each time.
4. None of these, and don't ask again.

They can also say "not now". Then do nothing, and the next new chat asks again.

For anything else, first finish any other setup of this folder. Then run this where the project's work happens, with only the parts they want:

    interlocutor connect --lookup --note projects/<project-name>.md --record

- The note has to exist before you pass it. `interlocutor search <project name> --type project` finds one that is already there. If there is none, write it in {bundle_dir}/projects/ in the format the `interlocutor` skill describes: what the project is, where its code and docs are, where it stands, and any decisions and limits its own files leave out. Then run `interlocutor index` and `interlocutor check`.
- For none of these: interlocutor connect --never

It prints what applies from now on, in this chat too. Tell the user in a sentence what was set up, then carry on with what they asked for. Don't bring this up again in this chat."""


def _is_new_chat_with_a_person(event: dict) -> bool:
    helper = event.get("rootConversationId") not in (None, event.get("conversationId"))
    return event.get("source") in (None, "startup", "clear") and not helper and not is_scripted()


def is_scripted() -> bool:
    """Nobody is there to answer a question in a scripted run, and its output may be read by a program."""
    env = os.environ
    if env.get("CLAUDE_CODE_SESSION_ATTENDED") == "0" or env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk-"):
        return True
    # Codex and Antigravity don't say, but their command line does. A shell may sit between it and this process.
    pid = os.getppid()
    for _ in range(3):
        res = subprocess.run(["ps", "-o", "ppid=,args=", "-p", str(pid)], text=True, capture_output=True, check=False)
        parent, _, command = res.stdout.strip().partition(" ")
        if is_scripted_command(command.strip()):
            return True
        if not parent.isdigit() or int(parent) <= 1:
            return False
        pid = int(parent)
    return False


def is_scripted_command(command: str) -> bool:
    return bool(
        re.match(r"(\S*/)?codex (.* )?(exec|e|review)( |$)", command, re.DOTALL)
        or re.match(r"(\S*/)?agy (.* )?(-p|--print|--prompt)([ =]|$)", command, re.DOTALL)
    )
