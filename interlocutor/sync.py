"""Git synchronization and rclone in-place Google Docs sync engine."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import os
import subprocess
from pathlib import Path

from interlocutor.compiler import CompilationResult, bucket_doc_names, compile_knowledge, markdown_to_docx_bytes
from interlocutor.config import InterlocutorConfig
from interlocutor.okf import check_bundle, write_folder_index


@dataclasses.dataclass(frozen=True)
class SyncedDocStatus:
    doc_stem: str
    bucket: str
    action: str  # "created" | "updated" | "unchanged" | "would-sync"
    note_count: int
    word_count: int
    sha256: str
    drive_id: str = ""


@dataclasses.dataclass(frozen=True)
class SyncReport:
    git_status: str
    documents: tuple[SyncedDocStatus, ...]
    synced_pdfs: tuple[str, ...]
    skipped_pdfs: tuple[str, ...]
    excluded_count: int
    remote_dir: str
    retired_docs: tuple[str, ...] = ()
    removed_pdfs: tuple[str, ...] = ()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        res = subprocess.run(["git", "-C", str(root), *args], text=True, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError("git is not installed or not on PATH") from exc
    if check and res.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed in {root}: {res.stderr.strip() or res.stdout.strip()}")
    return res


def _rebase_in_progress(root: Path) -> bool:
    paths = _git(root, "rev-parse", "--git-path", "rebase-merge", "--git-path", "rebase-apply").stdout.splitlines()
    return any((root / p).exists() for p in paths)


def _resolve_inbox_index_conflicts(root: Path) -> bool:
    """Finish a rebase whose only conflicts are in the generated inbox/index.md by regenerating it."""
    for _ in range(50):
        unmerged = [p for p in _git(root, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]
        if unmerged != ["inbox/index.md"]:
            return False
        if _git(root, "checkout", "--ours", "--", "inbox/index.md", check=False).returncode != 0:
            return False
        write_folder_index(root / "inbox", root)
        _git(root, "add", "--", "inbox/index.md")
        if _git(root, "-c", "core.editor=true", "rebase", "--continue", check=False).returncode == 0:
            return True
    return False


def _pull_rebase(root: Path) -> None:
    """Pull with rebase, never leaving the checkout stuck half-way through a rebase we started."""
    if _rebase_in_progress(root):
        raise RuntimeError(f"a git rebase is already in progress in {root}; finish or abort it first")
    pull = _git(root, "pull", "--rebase", "--no-autostash", check=False)
    if pull.returncode == 0:
        return
    if _rebase_in_progress(root):
        if _resolve_inbox_index_conflicts(root):
            return
        _git(root, "rebase", "--abort", check=False)
    raise RuntimeError(f"git pull failed in {root}: {pull.stderr.strip() or pull.stdout.strip()}")


def _has_remote(root: Path) -> bool:
    res = _git(root, "remote", check=False)
    return res.returncode == 0 and bool(res.stdout.strip())


def git_pull_clean(bundle_dir: Path) -> str:
    """Fast-forward/rebase pull bundle_dir if it is a clean git checkout with a configured remote."""
    if not (bundle_dir / ".git").exists():
        return "not-a-git-repo"
    if not _has_remote(bundle_dir):
        return "no-git-remote"
    dirty = _git(bundle_dir, "status", "--porcelain", check=False)
    if dirty.returncode != 0:
        return "git-status-error"
    if dirty.stdout.strip():
        return "skipped-dirty-worktree"
    _pull_rebase(bundle_dir)
    return "pulled"


def git_commit_and_push_inbox(bundle_dir: Path, created_note: Path, *, commit_prefix: str = "interlocutor") -> str:
    """Commit only the new inbox note and its index (never other staged work), then pull and push."""
    root = bundle_dir.resolve()
    if not (root / ".git").exists():
        return "not-a-git-repo"
    if _rebase_in_progress(root):
        raise RuntimeError(f"a git rebase is already in progress in {root}; finish or abort it first")
    paths = [created_note.resolve().relative_to(root).as_posix(), "inbox/index.md"]
    if not _git(root, "ls-files", "--", "inbox/index.md").stdout.strip() and (root / "index.md").exists():
        paths.append("index.md")  # a brand-new inbox/ is also listed in the bundle root index

    _git(root, "add", "--", *paths)
    _git(root, "commit", "-m", f"{commit_prefix}: capture inbox note {created_note.stem}", "--", *paths)
    if not _has_remote(root):
        return "committed-local-only"
    # Commit first, then rebase: a modified inbox/index.md would make git refuse to pull.
    # With other uncommitted edits a rebase is impossible, so just try the push.
    if not _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        _pull_rebase(root)
    _git(root, "push")
    return "committed-and-pushed"


def write_compiled_artifacts(compilation: CompilationResult, output_dir: Path) -> Path:
    """Write compiled `.md`, `.html`, `.docx`, and `manifest.json` files into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "documents": [
            {
                "bucket": d.bucket,
                "doc_stem": d.doc_stem,
                "title": d.title,
                "note_count": d.note_count,
                "word_count": d.word_count,
                "latest_date": d.latest_date,
                "sha256": d.content_sha256,
                "included_paths": list(d.included_paths),
            }
            for d in compilation.documents
        ],
        "excluded": [{"path": e.rel_path, "reason": e.reason} for e in compilation.excluded],
        "reference_pdfs": [p.name for p in compilation.reference_pdfs],
    }
    for doc in compilation.documents:
        (output_dir / f"{doc.doc_stem}.md").write_text(doc.markdown, encoding="utf-8")
        (output_dir / f"{doc.doc_stem}.html").write_text(doc.html_doc, encoding="utf-8")
        (output_dir / f"{doc.doc_stem}.docx").write_bytes(doc.docx_bytes)
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def _rclone_base_args(cfg: InterlocutorConfig) -> list[str]:
    args = [cfg.rclone_bin, "--tpslimit", "2"]
    if cfg.ipv4_only:
        args.extend(["--bind", "0.0.0.0"])
    return args


def list_remote_google_docs(cfg: InterlocutorConfig, remote_dir: str) -> dict[str, dict]:
    """Return mapping of `{doc_stem: lsjson_entry}` for native Google Docs in `remote_dir`."""
    cmd = [
        *_rclone_base_args(cfg),
        "lsjson",
        remote_dir,
        "--drive-export-formats",
        "docx",
    ]
    res = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if res.returncode != 0:
        # Remote directory may not exist yet before first sync
        if res.returncode == 3 or "directory not found" in (res.stderr or "").lower():
            return {}
        raise RuntimeError(f"rclone lsjson failed for {remote_dir}: {res.stderr.strip()}")
    entries = json.loads(res.stdout or "[]")
    by_stem: dict[str, dict] = {}
    for item in entries:
        if item.get("IsDir"):
            continue
        name = str(item.get("Name", ""))
        if name.endswith(".docx"):
            by_stem[name.removesuffix(".docx")] = item
    return by_stem


def _load_drive_state(state_file: Path) -> dict:
    if not state_file.is_file():
        return {"documents": {}, "pdfs": {}}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("documents", {})
            data.setdefault("pdfs", {})
            return data
    except Exception:
        pass
    return {"documents": {}, "pdfs": {}}


def _save_drive_state(state_file: Path, state: dict) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.write("\n")
    tmp.replace(state_file)


def _run_rclone(cfg: InterlocutorConfig, *args: str) -> None:
    res = subprocess.run([*_rclone_base_args(cfg), *args], text=True, capture_output=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"rclone {args[0]} failed for {args[-1]}: {res.stderr.strip()}")


def _upload_doc(cfg: InterlocutorConfig, docx_path: Path, remote_base: str) -> None:
    _run_rclone(
        cfg,
        "--drive-import-formats",
        "docx",
        "--drive-export-formats",
        "docx",
        "--drive-allow-import-name-change",
        "copyto",
        str(docx_path),
        f"{remote_base}/{docx_path.name}",
    )


def _list_remote_pdfs(cfg: InterlocutorConfig, remote_base: str) -> set[str]:
    res = subprocess.run(
        [*_rclone_base_args(cfg), "lsjson", f"{remote_base}/References"], text=True, capture_output=True, check=False
    )
    if res.returncode != 0:
        if res.returncode == 3 or "directory not found" in (res.stderr or "").lower():
            return set()
        raise RuntimeError(f"rclone lsjson failed for {remote_base}/References: {res.stderr.strip()}")
    return {str(item.get("Name", "")) for item in json.loads(res.stdout or "[]") if not item.get("IsDir")}


def sync_to_drive(
    cfg: InterlocutorConfig,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> SyncReport:
    """Validate the OKF bundle, compile sanitized documents, and update changed Google Docs in-place via rclone.

    Content that stops being exportable is withdrawn first: a bucket with no exportable notes left has its
    Google Doc overwritten with a placeholder (keeping the Drive File ID), and reference PDFs this tool
    uploaded are deleted from the remote. State is saved after each step so an interrupted run resumes cleanly.
    """
    remote_base = cfg.remote_dir.rstrip("/")
    if not remote_base and not dry_run:
        raise ValueError("drive.remote_dir is not configured (set in config.toml or pass --remote)")

    git_state = "skipped"
    if cfg.pull_before_sync and not dry_run:
        git_state = git_pull_clean(cfg.bundle_dir)

    report = check_bundle(cfg.bundle_dir)
    if not report.ok:
        joined = "; ".join(report.errors[:5])
        raise RuntimeError(f"Refusing Drive sync because OKF check failed ({len(report.errors)} error(s)): {joined}")

    compilation = compile_knowledge(cfg)

    if dry_run:
        return SyncReport(
            git_status="dry-run",
            documents=tuple(
                SyncedDocStatus(d.doc_stem, d.bucket, "would-sync", d.note_count, d.word_count, d.content_sha256)
                for d in compilation.documents
            ),
            synced_pdfs=tuple(p.name for p in compilation.reference_pdfs),
            skipped_pdfs=(),
            excluded_count=len(compilation.excluded),
            remote_dir=remote_base or "(dry-run)",
        )

    compiled_dir = cfg.state_dir / "compiled"
    write_compiled_artifacts(compilation, compiled_dir)
    compiled_dir.chmod(0o700)

    state_file = cfg.state_dir / "drive_state.json"
    state = _load_drive_state(state_file)
    # Hashes recorded for one Drive folder say nothing about another (e.g. after `--remote` changes).
    if state.get("remote_dir", remote_base) != remote_base:
        state = {"documents": {}, "pdfs": {}}
    state["remote_dir"] = remote_base
    docs_state: dict[str, dict] = state["documents"]
    pdfs_state: dict[str, dict] = state["pdfs"]
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()

    remote_docs = list_remote_google_docs(cfg, remote_base)

    # 1. Withdraw documents whose bucket no longer has anything exportable.
    current_stems = {d.doc_stem for d in compilation.documents}
    known_stems = set(docs_state) | {bucket_doc_names(cfg, b)[0] for b in cfg.include_buckets}
    retired_docs: list[str] = []
    for stem in sorted((known_stems - current_stems) & set(remote_docs)):
        placeholder = markdown_to_docx_bytes(stem, f"# {stem}\n\nNo notes are currently published here.\n")
        digest = hashlib.sha256(placeholder).hexdigest()
        if not force and docs_state.get(stem, {}).get("sha256") == digest:
            continue
        for stale in (".md", ".html"):
            (compiled_dir / f"{stem}{stale}").unlink(missing_ok=True)
        (compiled_dir / f"{stem}.docx").write_bytes(placeholder)
        _upload_doc(cfg, compiled_dir / f"{stem}.docx", remote_base)
        docs_state[stem] = {"sha256": digest, "drive_id": str(remote_docs[stem].get("ID", "")), "updated_at": now_iso}
        retired_docs.append(stem)
        _save_drive_state(state_file, state)

    # 2. Withdraw PDFs we uploaded earlier that are now private, or gone from a bundle we still mirror.
    wanted_pdfs = {p.name for p in compilation.reference_pdfs}
    withdrawn = {
        n for n in pdfs_state if n in compilation.withheld_pdfs or (cfg.sync_reference_pdfs and n not in wanted_pdfs)
    }
    remote_pdfs = _list_remote_pdfs(cfg, remote_base) if wanted_pdfs or withdrawn else set()
    removed_pdfs: list[str] = []
    for name in sorted(withdrawn):
        if name in remote_pdfs:
            _run_rclone(cfg, "deletefile", f"{remote_base}/References/{name}")
            removed_pdfs.append(name)
        del pdfs_state[name]
        _save_drive_state(state_file, state)

    # 3. Upload new and changed documents.
    actions: dict[str, str] = {}
    for doc in compilation.documents:
        exists = doc.doc_stem in remote_docs
        if not force and exists and docs_state.get(doc.doc_stem, {}).get("sha256") == doc.content_sha256:
            actions[doc.doc_stem] = "unchanged"
            continue
        _upload_doc(cfg, compiled_dir / f"{doc.doc_stem}.docx", remote_base)
        actions[doc.doc_stem] = "updated" if exists else "created"
        docs_state[doc.doc_stem] = {"sha256": doc.content_sha256, "updated_at": now_iso}
        _save_drive_state(state_file, state)
    if any(a != "unchanged" for a in actions.values()):
        remote_docs = list_remote_google_docs(cfg, remote_base)

    doc_statuses: list[SyncedDocStatus] = []
    for doc in compilation.documents:
        drive_id = str(remote_docs.get(doc.doc_stem, {}).get("ID", ""))
        docs_state[doc.doc_stem].update(
            bucket=doc.bucket, drive_id=drive_id, note_count=doc.note_count, word_count=doc.word_count
        )
        doc_statuses.append(
            SyncedDocStatus(
                doc_stem=doc.doc_stem,
                bucket=doc.bucket,
                action=actions[doc.doc_stem],
                note_count=doc.note_count,
                word_count=doc.word_count,
                sha256=doc.content_sha256,
                drive_id=drive_id,
            )
        )
    _save_drive_state(state_file, state)

    # 4. Mirror new and changed reference PDFs.
    synced_pdfs: list[str] = []
    skipped_pdfs: list[str] = []
    for pdf in compilation.reference_pdfs:
        digest = _file_sha256(pdf)
        if not force and pdf.name in remote_pdfs and pdfs_state.get(pdf.name, {}).get("sha256") == digest:
            skipped_pdfs.append(pdf.name)
            continue
        _run_rclone(cfg, "copyto", str(pdf), f"{remote_base}/References/{pdf.name}")
        synced_pdfs.append(pdf.name)
        pdfs_state[pdf.name] = {"sha256": digest, "updated_at": now_iso}
        _save_drive_state(state_file, state)

    return SyncReport(
        git_status=git_state,
        documents=tuple(doc_statuses),
        synced_pdfs=tuple(synced_pdfs),
        skipped_pdfs=tuple(skipped_pdfs),
        excluded_count=len(compilation.excluded),
        remote_dir=remote_base,
        retired_docs=tuple(retired_docs),
        removed_pdfs=tuple(removed_pdfs),
    )
