"""OKF v0.3 repository parser, validator, index builder, ranked search, and inbox helper."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback
    yaml = None

NON_CONCEPT_ROOT_FILES = frozenset({"AGENTS.md", "CLAUDE.md", "GEMINI.md", "HUMAN.md", "README.md", "CONTRIBUTING.md"})
RESERVED_FILES = frozenset({"index.md", "log.md"})
LOOSE_FOLDERS = frozenset({"inbox"})
# Any other `visibility:` value (private, secret, internal, a typo, ...) keeps a note out of exports.
EXPORTABLE_VISIBILITIES = frozenset({"normal", "public"})
VALID_STATUSES = frozenset({"draft", "stable", "deprecated"})
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
ACTOR_RE = re.compile(
    r"^(?:human(?::[a-z0-9._-]+)?|[a-z0-9]+(?:-[a-z0-9]+)*/(?!unknown$|model$|default$|none$|auto$)[a-z0-9][a-z0-9._:-]*)$"
)
LOG_HEADING_RE = re.compile(r"^## \d{4}-\d{2}-\d{2}\s*$")
LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)]+)\)")
WIKILINK_RE = re.compile(r"\[\[[^\]\n]+\]\]")
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufeff\ufffe\uffff]")


def fence_open(line: str) -> str | None:
    """Return the opening marker if line starts a fenced code block (CommonMark rules), else None."""
    m = FENCE_OPEN_RE.match(line)
    return m.group(1) if m else None


def fence_closes(line: str, marker: str) -> bool:
    """Return True if line closes the fence opened by marker."""
    s = line.strip()
    return len(s) >= len(marker) and s == marker[0] * len(s)


def read_note_text(path: Path) -> str:
    """Read UTF-8 text, tolerating a byte-order mark (which would otherwise hide the frontmatter)."""
    return path.read_text(encoding="utf-8-sig")


@dataclasses.dataclass(frozen=True)
class NoteRecord:
    rel_path: str
    bucket: str
    title: str
    description: str
    note_type: str
    tags: tuple[str, ...]
    status: str
    visibility: str
    author: str
    created: str
    updated: str
    reviewed: str
    sources: tuple[str, ...]
    frontmatter: dict
    body: str
    # Set when the note could not be trusted (bad YAML, bad encoding, escaping symlink). Never export these.
    load_error: str = ""


@dataclasses.dataclass(frozen=True)
class CheckReport:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


@dataclasses.dataclass(frozen=True)
class SearchHit:
    rel_path: str
    note_type: str
    title: str
    description: str
    tags: tuple[str, ...]
    score: int
    snippet: str = ""


def _unquote_scalar(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            return str(json.loads(raw))
        except ValueError:
            return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    without_comment = re.sub(r"\s+#.*$", "", raw)
    return _unquote_scalar(without_comment) if without_comment != raw else raw


def _fallback_parse_yaml(block: str) -> dict:
    """Flat YAML 1.2 frontmatter fallback used when PyYAML is unavailable."""
    data: dict = {}
    current_list_key: str | None = None
    for raw_line in block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            val = _unquote_scalar(stripped[2:].strip())
            data[current_list_key].append(val)
            continue
        current_list_key = None
        if ":" not in raw_line:
            raise ValueError(f"Invalid YAML line: {raw_line}")
        key, rest = raw_line.split(":", 1)
        key = _unquote_scalar(key.strip())
        rest = rest.strip()
        if rest.startswith("#"):
            rest = ""
        elif rest.startswith("["):
            rest = re.sub(r"\]\s+#.*$", "]", rest)
        if not rest:
            data[key] = []
            current_list_key = key
        elif rest.startswith("[") and rest.endswith("]"):
            inner = rest[1:-1].strip()
            data[key] = [_unquote_scalar(x.strip()) for x in inner.split(",") if x.strip()] if inner else []
        else:
            unquoted = _unquote_scalar(rest)
            if unquoted != rest:
                data[key] = unquoted
            elif rest.lower() == "true":
                data[key] = True
            elif rest.lower() == "false":
                data[key] = False
            else:
                data[key] = rest
    return data


def split_frontmatter(text: str) -> tuple[dict | None, str, str | None]:
    """Return (frontmatter_dict_or_None, body, error_or_None)."""
    text = text.removeprefix("\ufeff")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        return None, text, None
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, text, "Unclosed YAML frontmatter block (missing closing '---')"
    raw_yaml = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1 :])
    try:
        parsed = yaml.safe_load(raw_yaml) if yaml is not None else _fallback_parse_yaml(raw_yaml)
    except Exception as exc:
        return None, body, f"YAML parse error: {exc}"
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        return None, body, "Frontmatter must parse as a YAML mapping"
    return parsed, body, None


def strip_code_fences(body: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    in_fence: str | None = None
    for idx, line in enumerate(body.splitlines(), start=1):
        if in_fence is not None:
            if fence_closes(line, in_fence):
                in_fence = None
            continue
        in_fence = fence_open(line)
        if in_fence is None:
            out.append((idx, line))
    return out


def iter_bundle_dirs(root: Path) -> list[Path]:
    dirs = [root]
    for dirpath, dirnames, _ in os.walk(root):
        current = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            candidate = current / d
            if (candidate / ".mirror").exists():
                continue
            kept.append(d)
            dirs.append(candidate)
        dirnames[:] = kept
    return dirs


def _first_intro_sentence(index_path: Path) -> str:
    if not index_path.exists():
        return ""
    fm, body, _ = split_frontmatter(index_path.read_text(encoding="utf-8-sig", errors="replace"))
    if fm and fm.get("description"):
        return str(fm["description"]).strip()
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("* [") or s.startswith("- ["):
            continue
        return s
    return ""


def _index_heading(index_path: Path, fallback: str) -> str:
    if index_path.exists():
        _, body, _ = split_frontmatter(index_path.read_text(encoding="utf-8-sig", errors="replace"))
        for line in body.splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    return fallback.replace("-", " ").title()


def build_index_content(folder: Path, root: Path) -> str:
    idx_path = folder / "index.md"
    existing = idx_path.read_text(encoding="utf-8") if idx_path.exists() else f"# {folder.name.replace('-', ' ').title()}\n"
    lines = existing.splitlines()
    header_lines: list[str] = []
    existing_sub_lines: dict[str, str] = {}
    in_frontmatter = False
    list_started = False

    for i, line in enumerate(lines):
        if i == 0 and line.strip() == "---":
            in_frontmatter = True
            header_lines.append(line)
            continue
        if in_frontmatter:
            header_lines.append(line)
            if line.strip() == "---":
                in_frontmatter = False
            continue
        m = re.match(r"^[*-]\s+\[[^\]]+\]\(([^)]+)\)", line.strip())
        if m:
            list_started = True
            target = m.group(1)
            if target.endswith("/index.md"):
                sub_name = target[: -len("/index.md")]
                existing_sub_lines[sub_name] = line.strip()
            continue
        if not list_started:
            header_lines.append(line)

    while header_lines and header_lines[-1] == "":
        header_lines.pop()

    file_entries: list[str] = []
    is_root = folder == root
    top_bucket = folder.relative_to(root).parts[0] if not is_root else ""

    for child in sorted(folder.iterdir(), key=lambda p: p.name):
        if child.name.startswith(".") or not child.is_file() or child.suffix != ".md":
            continue
        if child.name in RESERVED_FILES:
            continue
        if is_root and child.name in NON_CONCEPT_ROOT_FILES:
            continue
        fm, _, err = split_frontmatter(child.read_text(encoding="utf-8-sig", errors="replace"))
        if err is None and fm and fm.get("type"):
            title = str(fm.get("title") or child.stem).strip()
            desc = str(fm.get("description") or "").strip()
            file_entries.append(f"* [{title}]({child.name}) - {desc}" if desc else f"* [{title}]({child.name})")
        elif top_bucket in LOOSE_FOLDERS or top_bucket == "references":
            file_entries.append(f"* [{child.stem}]({child.name})")

    sub_entries: list[str] = []
    subdirs = [d for d in sorted(folder.iterdir(), key=lambda p: p.name) if d.is_dir() and not d.name.startswith(".")]
    ordered_subs: list[Path] = []
    by_name = {d.name: d for d in subdirs}
    for name in existing_sub_lines:
        if name in by_name:
            ordered_subs.append(by_name.pop(name))
    for name in sorted(by_name):
        ordered_subs.append(by_name[name])

    for sub in ordered_subs:
        if sub.name in existing_sub_lines:
            line = existing_sub_lines[sub.name]
            if line.startswith("- "):
                line = "* " + line[2:]
            sub_entries.append(line)
        else:
            sub_idx = sub / "index.md"
            heading = _index_heading(sub_idx, sub.name)
            intro = _first_intro_sentence(sub_idx)
            sub_entries.append(
                f"* [{heading}]({sub.name}/index.md) - {intro}" if intro else f"* [{heading}]({sub.name}/index.md)"
            )

    all_entries = file_entries + sub_entries
    out = "\n".join(header_lines) + "\n"
    if all_entries:
        out += "\n" + "\n".join(all_entries) + "\n"
    return out


def write_folder_index(folder: Path, root: Path) -> bool:
    """Regenerate a single folder's index.md; return True if it changed."""
    idx_path = folder / "index.md"
    desired = build_index_content(folder, root)
    if idx_path.exists() and idx_path.read_text(encoding="utf-8") == desired:
        return False
    idx_path.write_text(desired, encoding="utf-8")
    return True


def index_bundle(bundle_dir: Path, *, check_only: bool = False) -> list[str]:
    root = bundle_dir.resolve()
    changed: list[str] = []
    for folder in iter_bundle_dirs(root):
        idx_path = folder / "index.md"
        desired = build_index_content(folder, root)
        current = idx_path.read_text(encoding="utf-8") if idx_path.exists() else None
        if current != desired:
            rel = str(idx_path.relative_to(root))
            changed.append(rel)
            if not check_only:
                write_folder_index(folder, root)
    return changed


def check_bundle(bundle_dir: Path) -> CheckReport:
    root = bundle_dir.resolve()
    errors: list[str] = []
    warnings: list[str] = []

    root_idx = root / "index.md"
    if not root_idx.exists():
        errors.append("index.md: missing bundle-root index.md")
    else:
        fm, _, err = split_frontmatter(root_idx.read_text(encoding="utf-8-sig", errors="replace"))
        if err:
            errors.append(f"index.md: {err}")
        elif not fm or str(fm.get("okf_version", "")) != "0.3":
            errors.append('index.md: root frontmatter must declare okf_version: "0.3"')

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not d.startswith(".") and not (current / d / ".mirror").exists()
        ]
        for fname in sorted(filenames):
            if fname.startswith(".") or not fname.endswith(".md"):
                continue
            fpath = current / fname
            rel = fpath.relative_to(root)
            top_bucket = rel.parts[0] if len(rel.parts) > 1 else ""
            try:
                text = read_note_text(fpath)
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{rel}: cannot read as UTF-8 text ({exc})")
                continue

            for line_no, line in strip_code_fences(text):
                if line.startswith(("<<<<<<<", ">>>>>>>", "|||||||")):
                    errors.append(f"{rel}:{line_no}: git merge conflict marker found")

            if fname == "log.md":
                fm, body, err = split_frontmatter(text)
                if err:
                    errors.append(f"{rel}: {err}")
                if fm is not None:
                    errors.append(f"{rel}: OKF v0.3 log.md must not have YAML frontmatter")
                for line_no, line in strip_code_fences(body):
                    if line.startswith("## ") and not LOG_HEADING_RE.match(line):
                        errors.append(f"{rel}:{line_no}: log.md H2 heading must be ISO date '## YYYY-MM-DD'")
                continue

            if fname == "index.md":
                if current != root:
                    fm, _, err = split_frontmatter(text)
                    if err:
                        errors.append(f"{rel}: {err}")
                    elif fm is not None:
                        errors.append(f"{rel}: subdirectory index.md should not carry frontmatter")
                continue

            if current == root and fname in NON_CONCEPT_ROOT_FILES:
                fm, _, _ = split_frontmatter(text)
                if fm is not None and fname in {"AGENTS.md", "GEMINI.md"}:
                    errors.append(f"{rel}: {fname} must not contain YAML frontmatter")
                continue

            if not KEBAB_RE.match(fname):
                errors.append(f"{rel}: filename must be lowercase kebab-case.md")

            fm, body, err = split_frontmatter(text)
            if err:
                errors.append(f"{rel}: {err}")
                continue

            if fm is None or not fm.get("type"):
                if top_bucket in LOOSE_FOLDERS or top_bucket == "references":
                    continue
                errors.append(f"{rel}: missing YAML frontmatter or required 'type' field")
                continue

            for req in ("type", "title", "description"):
                val = fm.get(req)
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"{rel}: frontmatter '{req}' must be a non-empty string")
            if "\n" in str(fm.get("description", "")).strip():
                errors.append(f"{rel}: 'description' must be a single line for index generation")

            status = fm.get("status")
            if status is not None and status not in VALID_STATUSES:
                errors.append(f"{rel}: invalid status '{status}' (expected draft, stable, or deprecated)")

            tags = fm.get("tags")
            if tags is not None:
                if not isinstance(tags, list) or not all(isinstance(t, str) and " " not in t for t in tags):
                    errors.append(f"{rel}: 'tags' must be a YAML list of space-free strings")

            author = fm.get("author")
            if author is None or not str(author).strip():
                warnings.append(f"{rel}: missing 'author' (expected '<tool>/<model-slug>' or 'human')")
            elif not isinstance(author, str) or not ACTOR_RE.match(author.strip()):
                errors.append(f"{rel}: invalid author '{author}' — use '<tool>/<model-slug>' or 'human'")

            updated = fm.get("updated")
            updated_by = fm.get("updated_by")
            if updated is not None and (updated_by is None or not str(updated_by).strip()):
                errors.append(f"{rel}: 'updated' is set without 'updated_by'")
            elif updated_by is not None:
                if updated is None or not str(updated).strip():
                    errors.append(f"{rel}: 'updated_by' is set without 'updated'")
                if not isinstance(updated_by, str) or not ACTOR_RE.match(updated_by.strip()):
                    errors.append(f"{rel}: invalid updated_by '{updated_by}' — use '<tool>/<model-slug>' or 'human'")

            fm_line_count = len(text.splitlines()) - len(body.splitlines())
            for body_line_no, line in strip_code_fences(body):
                actual_line = fm_line_count + body_line_no
                line = INLINE_CODE_RE.sub("", line)
                # inbox/ holds raw, never-exported captures: style slips there must not block a sync.
                style_issues = warnings if top_bucket in LOOSE_FOLDERS else errors
                if WIKILINK_RE.search(line):
                    style_issues.append(f"{rel}:{actual_line}: [[wikilinks]] are not allowed in OKF; use relative Markdown links")
                for _, raw_target in LINK_RE.findall(line):
                    target = link_target(raw_target)
                    if not target:
                        warnings.append(f"{rel}:{actual_line}: empty link target")
                        continue
                    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
                        continue
                    if target.startswith("/"):
                        style_issues.append(f"{rel}:{actual_line}: root-leading link '{target}' breaks portability; use a relative path")
                        continue
                    path_part = unquote(target.split("#", 1)[0])
                    if not path_part:
                        continue
                    resolved = (fpath.parent / path_part).resolve()
                    try:
                        resolved_rel = resolved.relative_to(root)
                    except ValueError:
                        warnings.append(f"{rel}:{actual_line}: link resolves outside bundle root: {target}")
                        continue
                    if top_bucket != "local" and resolved_rel.parts and resolved_rel.parts[0] == "local":
                        errors.append(f"{rel}:{actual_line}: curated note must not link to quarantined local/ note '{target}'")
                    if not resolved.exists():
                        warnings.append(f"{rel}:{actual_line}: broken relative link '{target}'")

            sources = fm.get("sources")
            if isinstance(sources, list) and top_bucket != "local":
                for src in sources:
                    src_str = src.get("resource", "") if isinstance(src, dict) else str(src)
                    if not src_str or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", src_str) or src_str.startswith("~"):
                        continue
                    resolved = (fpath.parent / unquote(src_str)).resolve()
                    try:
                        resolved_rel = resolved.relative_to(root)
                        if resolved_rel.parts and resolved_rel.parts[0] == "local":
                            errors.append(f"{rel}: frontmatter 'sources' must not cite quarantined local/ note '{src_str}'")
                    except ValueError:
                        pass

    return CheckReport(errors=tuple(errors), warnings=tuple(warnings))


def link_target(raw_target: str) -> str:
    """Extract the destination from the parenthesised part of a Markdown link (drops any link title)."""
    raw = raw_target.strip()
    if raw.startswith("<") and ">" in raw:
        return raw[1 : raw.index(">")].strip()
    return raw.split()[0] if raw else ""


def _frontmatter_values(fm: dict, key: str) -> list:
    """Collect values for key case-insensitively so `Tags:` or `Visibility:` cannot dodge a privacy filter."""
    return [v for k, v in fm.items() if str(k).strip().lower() == key]


def parse_tags(fm: dict) -> tuple[str, ...]:
    """Return tags from a YAML list or a scalar (`tags: private` and `tags: a, private` both count)."""
    out: list[str] = []
    for raw in _frontmatter_values(fm, "tags") + _frontmatter_values(fm, "tag"):
        items = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw)) if raw is not None else []
        out.extend(str(t).strip().strip("#[]\"'") for t in items)
    return tuple(t for t in out if t)


def parse_visibility(fm: dict) -> str:
    if any(v is True or str(v).strip().lower() in {"true", "yes"} for v in _frontmatter_values(fm, "private")):
        return "private"
    values = [str(v).strip().lower() for v in _frontmatter_values(fm, "visibility") if v is not None]
    restricted = [v for v in values if v and v not in EXPORTABLE_VISIBILITIES]
    return restricted[0] if restricted else next((v for v in values if v), "normal")


def _symlink_error(path: Path, root: Path, bucket: str) -> str:
    """Reject files whose real location is outside their own top-level folder (e.g. a link into `local/`)."""
    try:
        parts = path.resolve().relative_to(root).parts
    except (ValueError, OSError, RuntimeError):
        return "symlink leaves the knowledge bundle"
    real_bucket = parts[0] if len(parts) > 1 else ""
    return "" if real_bucket == bucket else f"symlink crosses folders into {real_bucket or 'the bundle root'}"


def load_notes(bundle_dir: Path, *, include_local: bool = False, include_invalid: bool = False) -> list[NoteRecord]:
    """Load all OKF notes from bundle_dir (mechanically skipping `local/` unless explicitly requested).

    Notes that cannot be parsed are skipped, or returned with `load_error` set when include_invalid is True.
    """
    root = bundle_dir.resolve()
    notes: list[NoteRecord] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not d.startswith(".") and not (current / d / ".mirror").exists()
        ]
        for fname in sorted(filenames):
            if fname.startswith(".") or not fname.endswith(".md") or fname in RESERVED_FILES:
                continue
            fpath = current / fname
            rel_obj = fpath.relative_to(root)
            if len(rel_obj.parts) == 1 and fname in NON_CONCEPT_ROOT_FILES:
                continue
            bucket = rel_obj.parts[0] if len(rel_obj.parts) > 1 else ""
            if bucket == "local" and not include_local:
                continue
            fm, body = None, ""
            err: str | None = _symlink_error(fpath, root, bucket) or None
            if err is None:
                try:
                    fm, body, err = split_frontmatter(read_note_text(fpath))
                except (OSError, UnicodeDecodeError) as exc:
                    err = f"unreadable ({type(exc).__name__})"
            if err is not None and not include_invalid:
                continue
            fm = fm or {}
            tags = parse_tags(fm)
            raw_sources = fm.get("sources", [])
            sources = (
                tuple(str(s.get("resource", "") if isinstance(s, dict) else s).strip() for s in raw_sources)
                if isinstance(raw_sources, list)
                else ()
            )
            notes.append(
                NoteRecord(
                    rel_path=rel_obj.as_posix(),
                    bucket=bucket,
                    title=" ".join(str(fm.get("title") or fpath.stem).split()),
                    description=" ".join(str(fm.get("description") or "").split()),
                    note_type=str(fm.get("type") or bucket or "note").strip(),
                    tags=tags,
                    status=str(fm.get("status") or "stable").strip().lower(),
                    visibility=parse_visibility(fm),
                    author=str(fm.get("author") or "").strip(),
                    created=str(fm.get("created") or "").strip(),
                    updated=str(fm.get("updated") or "").strip(),
                    reviewed=str(fm.get("reviewed") or "").strip(),
                    sources=tuple(s for s in sources if s),
                    frontmatter=fm,
                    body=body.lstrip("\r\n"),
                    load_error=err or "",
                )
            )
    return notes


def search_bundle(
    bundle_dir: Path,
    words: list[str],
    *,
    note_type: str | None = None,
    tag: str | None = None,
    include_local: bool = False,
    include_body: bool = True,
    limit: int = 25,
) -> list[SearchHit]:
    """Ranked progressive-disclosure search across OKF frontmatter and optional Markdown body."""
    terms = [w.strip().lower() for w in words if w.strip()]
    hits: list[SearchHit] = []
    for note in load_notes(bundle_dir, include_local=include_local):
        if note_type and note.note_type.lower() != note_type.lower():
            continue
        if tag and tag.lower() not in {t.lower() for t in note.tags}:
            continue
        title_l = note.title.lower()
        desc_l = note.description.lower()
        tags_l = " ".join(note.tags).lower()
        path_l = note.rel_path.lower()
        body_l = note.body.lower() if include_body else ""

        hay_all = " ".join((title_l, desc_l, tags_l, path_l, body_l))
        if terms and not all(t in hay_all for t in terms):
            continue

        score = 0
        snippet = ""
        for t in terms:
            if t in title_l:
                score += 10
            if t in tags_l:
                score += 8
            if t in path_l:
                score += 6
            if t in desc_l:
                score += 4
            if include_body and t in body_l:
                score += 2
                if not snippet:
                    for line in note.body.splitlines():
                        if t in line.lower() and not line.strip().startswith("#"):
                            snippet = line.strip()[:180]
                            break
        if not terms:
            score = 1
        hits.append(
            SearchHit(
                rel_path=note.rel_path,
                note_type=note.note_type,
                title=note.title,
                description=note.description,
                tags=note.tags,
                score=score,
                snippet=snippet,
            )
        )
    hits.sort(key=lambda h: (-h.score, h.rel_path))
    return hits[: max(1, limit)]


def read_note_safe(bundle_dir: Path, rel_path: str, *, allow_local: bool = False) -> str:
    """Safely read a note inside bundle_dir, rejecting path traversal and quarantined `local/` by default."""
    root = bundle_dir.resolve()
    candidate = (root / rel_path.lstrip("/")).resolve()
    try:
        rel_obj = candidate.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"Refusing path outside knowledge bundle: {rel_path}") from exc
    if any(p.startswith(".") for p in rel_obj.parts):
        raise PermissionError(f"Refusing hidden path inside knowledge bundle: {rel_path}")
    if rel_obj.parts and rel_obj.parts[0] == "local" and not allow_local:
        raise PermissionError("Refusing to read quarantined local/ draft without explicit --include-local")
    if not candidate.is_file():
        raise FileNotFoundError(f"Note not found: {rel_obj.as_posix()}")
    try:
        return read_note_text(candidate)
    except UnicodeDecodeError as exc:
        raise ValueError(f"Not a UTF-8 text file: {rel_obj.as_posix()} (open it directly instead)") from exc


def slugify_kebab(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:64].strip("-") or "note"


def add_inbox_note(
    bundle_dir: Path,
    content: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    author: str = "human",
    today: dt.date | None = None,
) -> Path:
    """Create a conformant timestamped note in `inbox/` and regenerate `inbox/index.md`."""
    root = bundle_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Knowledge bundle directory not found: {root}")
    content = _CONTROL_RE.sub("", content).strip()
    if not content:
        raise ValueError("Refusing to capture an empty inbox note")
    author = author.strip()
    if not ACTOR_RE.match(author):
        raise ValueError(f"Invalid author '{author}' — use '<tool>/<model-slug>' or 'human'")
    inbox_dir = root / "inbox"
    is_new_inbox = not (inbox_dir / "index.md").exists()
    inbox_dir.mkdir(parents=True, exist_ok=True)
    day = (today or dt.date.today()).isoformat()
    effective_title = " ".join(_CONTROL_RE.sub("", title or "").split())
    if not effective_title:
        first_line = next((ln.strip("# ").strip() for ln in content.splitlines() if ln.strip()), "Quick inbox drop")
        effective_title = first_line[:72].strip() or "Quick inbox drop"
    slug = f"{day}-{slugify_kebab(effective_title)}"
    target = inbox_dir / f"{slug}.md"
    suffix = 2
    while target.exists():
        target = inbox_dir / f"{slug}-{suffix}.md"
        suffix += 1

    clean_tags = [re.sub(r"[^a-z0-9-]+", "-", t.strip().lower()).strip("-") for t in (tags or []) if t.strip()]
    clean_tags = [t for t in clean_tags if t]
    desc_one_line = " ".join(content.split())[:140].strip()

    fm_lines = [
        "---",
        'type: inbox',
        # JSON strings are valid YAML double-quoted scalars, so quotes and backslashes stay intact.
        f"title: {json.dumps(effective_title, ensure_ascii=False)}",
        f"description: {json.dumps(desc_one_line, ensure_ascii=False)}",
    ]
    if clean_tags:
        fm_lines.append("tags: [" + ", ".join(json.dumps(t) for t in clean_tags) + "]")
    fm_lines.extend([
        "status: draft",
        f'created: "{day}"',
        f"author: {author}",
        "---",
        f"# {effective_title}",
        "",
        content,
        "",
    ])
    with target.open("x", encoding="utf-8") as fh:
        fh.write("\n".join(fm_lines))
    write_folder_index(inbox_dir, root)
    if is_new_inbox:
        write_folder_index(root, root)
    return target
