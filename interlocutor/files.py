"""Read and replace small JSON files, such as another tool's settings, without losing what is in them."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path


def read_object(path: Path) -> dict:
    """Return the JSON object in a file, or an empty one when the file is missing or blank."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{path} isn't a JSON object, so it was left alone. Fix it and try again")
    return data


def write_object(path: Path, data: dict) -> None:
    """Replace a file in one step. Its permissions stay, and a link to a dotfiles folder stays a link."""
    real = path.resolve()
    real.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(real.stat().st_mode) if real.exists() else 0o600
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = real.with_name(f"{real.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        os.fchmod(fh.fileno(), mode)
        fh.write(text)
    tmp.replace(real)
