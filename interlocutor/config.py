"""Configuration loader for Interlocutor (TOML + environment overrides, zero hardcoded personal paths)."""

from __future__ import annotations

import dataclasses
import os
import tomllib
from pathlib import Path

MANDATORY_EXCLUDED_BUCKETS = frozenset({"local"})
MANDATORY_EXCLUDED_TAGS = frozenset({"private"})
DEFAULT_INCLUDE_BUCKETS = ("human", "systems", "topics", "research", "projects")
DEFAULT_EXCLUDE_BUCKETS = ("local", "inbox")
DEFAULT_EXCLUDE_TAGS = ("private", "secret", "local-only")


def config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "interlocutor"


def default_config_path() -> Path:
    env_cfg = os.environ.get("INTERLOCUTOR_CONFIG", "").strip()
    return Path(env_cfg).expanduser() if env_cfg else config_dir() / "config.toml"


def default_state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "interlocutor"


def default_bundle_dir() -> Path:
    for env_key in ("INTERLOCUTOR_BUNDLE_DIR", "OKF_KNOWLEDGE_DIR"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            return Path(raw).expanduser()
    return Path.home() / "knowledge"


@dataclasses.dataclass(frozen=True)
class InterlocutorConfig:
    bundle_dir: Path
    doc_prefix: str = "Interlocutor"
    default_author: str = "human"
    include_buckets: tuple[str, ...] = DEFAULT_INCLUDE_BUCKETS
    exclude_buckets: frozenset[str] = frozenset(DEFAULT_EXCLUDE_BUCKETS)
    exclude_tags: frozenset[str] = frozenset(DEFAULT_EXCLUDE_TAGS)
    include_drafts: bool = True
    include_deprecated: bool = False
    remote_dir: str = ""
    state_dir: Path = dataclasses.field(default_factory=default_state_dir)
    sync_reference_pdfs: bool = True
    rclone_bin: str = "rclone"
    ipv4_only: bool = True
    pull_before_sync: bool = True
    config_path: Path | None = None


def _bool_setting(section: dict, name: str, key: str, default: bool) -> bool:
    """Reject `"false"` and friends: a truthy string silently flipping a privacy switch is a leak."""
    value = section.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{name}.{key} must be true or false (unquoted)")
    return value


def load_config(
    config_path: Path | str | None = None,
    *,
    bundle_dir_override: Path | str | None = None,
    remote_dir_override: str | None = None,
) -> InterlocutorConfig:
    """Load config from TOML file (if present) and apply environment/CLI overrides.

    Safety invariants `local` in `exclude_buckets` and `private` in `exclude_tags`
    are unconditionally enforced even if omitted from user configuration.
    """
    resolved_cfg_path = Path(config_path).expanduser() if config_path else default_config_path()
    raw: dict = {}
    if resolved_cfg_path.is_file():
        with resolved_cfg_path.open("rb") as fh:
            parsed = tomllib.load(fh)
            if isinstance(parsed, dict):
                raw = parsed
    elif config_path is not None:
        raise FileNotFoundError(f"Configuration file not found: {resolved_cfg_path}")

    k_sec = raw.get("knowledge", {}) if isinstance(raw.get("knowledge"), dict) else {}
    p_sec = raw.get("privacy", {}) if isinstance(raw.get("privacy"), dict) else {}
    d_sec = raw.get("drive", {}) if isinstance(raw.get("drive"), dict) else {}
    g_sec = raw.get("git", {}) if isinstance(raw.get("git"), dict) else {}

    if bundle_dir_override:
        bundle_dir = Path(bundle_dir_override).expanduser()
    elif os.environ.get("INTERLOCUTOR_BUNDLE_DIR", "").strip():
        bundle_dir = Path(os.environ["INTERLOCUTOR_BUNDLE_DIR"].strip()).expanduser()
    elif k_sec.get("bundle_dir"):
        bundle_dir = Path(str(k_sec["bundle_dir"])).expanduser()
    else:
        bundle_dir = default_bundle_dir()

    raw_include = p_sec.get("include_buckets", list(DEFAULT_INCLUDE_BUCKETS))
    if not isinstance(raw_include, list) or not all(isinstance(x, str) for x in raw_include):
        raise ValueError("privacy.include_buckets must be a list of folder names")

    raw_exclude_buckets = p_sec.get("exclude_buckets", list(DEFAULT_EXCLUDE_BUCKETS))
    if not isinstance(raw_exclude_buckets, list) or not all(isinstance(x, str) for x in raw_exclude_buckets):
        raise ValueError("privacy.exclude_buckets must be a list of folder names")
    exclude_buckets = frozenset(x.strip().strip("/") for x in raw_exclude_buckets if x.strip()) | MANDATORY_EXCLUDED_BUCKETS

    # Never allow an excluded bucket (especially `local`) inside include_buckets
    cleaned = (b.strip().strip("/") for b in raw_include)
    include_buckets = tuple(dict.fromkeys(b for b in cleaned if b and b not in exclude_buckets))

    raw_exclude_tags = p_sec.get("exclude_tags", list(DEFAULT_EXCLUDE_TAGS))
    if not isinstance(raw_exclude_tags, list) or not all(isinstance(x, str) for x in raw_exclude_tags):
        raise ValueError("privacy.exclude_tags must be a list of tag strings")
    exclude_tags = frozenset(t.strip().lower() for t in raw_exclude_tags if t.strip()) | MANDATORY_EXCLUDED_TAGS

    if remote_dir_override is not None:
        remote_dir = remote_dir_override.strip()
    elif os.environ.get("INTERLOCUTOR_DRIVE_REMOTE", "").strip():
        remote_dir = os.environ["INTERLOCUTOR_DRIVE_REMOTE"].strip()
    else:
        remote_dir = str(d_sec.get("remote_dir", "")).strip()

    state_raw = str(d_sec.get("state_dir", "")).strip()
    state_dir = Path(state_raw).expanduser() if state_raw else default_state_dir()

    doc_prefix = str(k_sec.get("doc_prefix", "Interlocutor")).strip() or "Interlocutor"
    if "/" in doc_prefix or doc_prefix.startswith("."):
        raise ValueError("knowledge.doc_prefix must be a plain name without '/' or a leading '.'")
    default_author = str(k_sec.get("default_author", "human")).strip() or "human"
    rclone_bin = str(d_sec.get("rclone_bin", "rclone")).strip() or "rclone"

    return InterlocutorConfig(
        bundle_dir=bundle_dir.resolve(),
        doc_prefix=doc_prefix,
        default_author=default_author,
        include_buckets=include_buckets,
        exclude_buckets=exclude_buckets,
        exclude_tags=exclude_tags,
        include_drafts=_bool_setting(p_sec, "privacy", "include_drafts", True),
        include_deprecated=_bool_setting(p_sec, "privacy", "include_deprecated", False),
        remote_dir=remote_dir,
        state_dir=state_dir.expanduser().resolve(),
        sync_reference_pdfs=_bool_setting(d_sec, "drive", "sync_reference_pdfs", True),
        rclone_bin=rclone_bin,
        ipv4_only=_bool_setting(d_sec, "drive", "ipv4_only", True),
        pull_before_sync=_bool_setting(g_sec, "git", "pull_before_sync", True),
        config_path=resolved_cfg_path if resolved_cfg_path.is_file() else None,
    )
