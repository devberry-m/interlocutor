"""How agents use the knowledge base in each project: look things up, record findings, and which note is its own.

The answers are kept in projects.json beside the default config file. Nothing is written to the project itself.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

from interlocutor.config import config_dir
from interlocutor.files import read_object, write_object
from interlocutor.okf import read_note_safe


@dataclasses.dataclass(frozen=True)
class Choices:
    lookup: bool = False
    record: bool = False
    # Path of the project's own note inside the knowledge base, or empty.
    note: str = ""


def projects_file() -> Path:
    return config_dir() / "projects.json"


def project_folder(folder: Path) -> Path:
    """Return the repository a folder is in, so one answer covers its subfolders and worktrees, or else the folder."""
    try:
        res = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return folder.resolve()
    if res.returncode != 0:
        return folder.resolve()
    shared, top = (Path(line) for line in res.stdout.splitlines()[:2])
    # A submodule or a bare repository keeps its git folder elsewhere.
    return (shared.parent if shared.name == ".git" else top).resolve()


def choices_for(project: Path) -> Choices | None:
    """Return the answer for a project, or None when there is none yet."""
    raw = read_object(projects_file()).get(str(project))
    if not isinstance(raw, dict):
        return None
    note = raw.get("note")
    return Choices(
        lookup=raw.get("lookup") is True,
        record=raw.get("record") is True,
        note=note if isinstance(note, str) else "",
    )


def save_choices(project: Path, **changes: bool | str) -> Choices:
    """Store an answer. What isn't passed stays as it was, which is off for a new project."""
    import fcntl  # Not on Windows, and nothing else needs it.

    path = projects_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Agents can answer for several projects at the same moment.
    lock = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        choices = dataclasses.replace(choices_for(project) or Choices(), **changes)
        write_object(path, {**read_object(path), str(project): dataclasses.asdict(choices)})
    finally:
        os.close(lock)
    return choices


def find_note(bundle_dir: Path, given: str) -> str:
    """Return a note's path inside the knowledge base, refusing one that is missing, hidden or in `local/`."""
    root = bundle_dir.resolve()
    note = (root / Path(given).expanduser()).resolve()
    if not note.is_relative_to(root):
        raise ValueError(f"{given} isn't in the knowledge base in {root}")
    rel = note.relative_to(root).as_posix()
    read_note_safe(root, rel)
    return rel


def describe(project: Path, choices: Choices, bundle_dir: Path) -> str:
    """Say what was chosen for a project, in words that work for an agent and for a person."""
    note = choices.note if choices.note and (bundle_dir / choices.note).is_file() else ""
    lines = [
        f"The user's knowledge base is in {bundle_dir}, and Interlocutor looks after it. For the project in {project} they chose:",
        "",
        "- Look things up there: "
        + (
            "yes. Search it before working something out from scratch (`interlocutor search <keywords>`), and open only the notes that match."
            if choices.lookup
            else "no, only when the user asks."
        ),
    ]
    if note:
        lines.append(f"- Project note: {note}." + (" Read it before the first change to the project." if choices.lookup else ""))
    lines += [
        "- Record findings and research there automatically: "
        + (
            "yes, without asking first, as the `interlocutor` skill describes." + (" Keep the project note up to date too." if note else "")
            if choices.record
            else "no. Add or change nothing there unless the user asks."
        ),
        "",
        "This goes before any general rule about the knowledge base. If the user wants it changed, run `interlocutor connect` "
        "in the project with --lookup, --no-lookup, --record, --no-record or --note <path>.",
    ]
    return "\n".join(lines)
