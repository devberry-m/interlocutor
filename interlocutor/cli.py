"""Command-line interface for Interlocutor (`interlocutor` / `il`)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from interlocutor import __version__
from interlocutor.compiler import compile_knowledge
from interlocutor.config import default_config_path, load_config
from interlocutor.doctor import run_doctor
from interlocutor.hello import TOOLS, answer, is_on, launcher, turn
from interlocutor.okf import (
    add_inbox_note,
    check_bundle,
    index_bundle,
    read_note_safe,
    search_bundle,
)
from interlocutor.projects import choices_for, describe, find_note, project_folder, save_choices
from interlocutor.sync import (
    git_commit_and_push_inbox,
    git_pull_clean,
    sync_to_drive,
    write_compiled_artifacts,
)


def _build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("--config", dest="sub_config", default=None, help="Path to config.toml")
    sub_common.add_argument("--bundle", dest="sub_bundle", default=None, help="Override OKF v0.3 knowledge repository directory")

    p = argparse.ArgumentParser(
        prog="interlocutor",
        description="Interlocutor — Zero-API-cost OKF v0.3 knowledge bridge for AI assistants.",
    )
    p.add_argument("--config", default=None, help="Path to config.toml (default: ~/.config/interlocutor/config.toml)")
    p.add_argument("--bundle", default=None, help="Override OKF v0.3 knowledge repository directory")
    p.add_argument("--version", action="version", version=f"interlocutor {__version__}")

    sub = p.add_subparsers(dest="subcommand")

    # search
    sp_search = sub.add_parser("search", parents=[sub_common], help="Ranked search across OKF frontmatter and note bodies")
    sp_search.add_argument("words", nargs="*", help="Search keywords")
    sp_search.add_argument("--type", dest="note_type", help="Filter by note type (system, topic, human, ...)")
    sp_search.add_argument("--tag", help="Filter by tag")
    sp_search.add_argument("--include-local", action="store_true", help="Include quarantined local/ drafts")
    sp_search.add_argument("--frontmatter-only", action="store_true", help="Search frontmatter only")
    sp_search.add_argument("--limit", type=int, default=20, help="Max results (default: 20)")
    sp_search.add_argument("--json", action="store_true", help="Output JSON")

    # read
    sp_read = sub.add_parser("read", parents=[sub_common], help="Safely read a note from the OKF knowledge base")
    sp_read.add_argument("path", help="Relative path inside the knowledge repository (e.g. systems/foo.md)")
    sp_read.add_argument("--include-local", action="store_true", help="Allow reading quarantined local/ drafts")

    # inbox
    sp_inbox = sub.add_parser("inbox", parents=[sub_common], help="Capture a quick note into inbox/ (and optionally git push)")
    sp_inbox.add_argument("content", help="Markdown text to record in inbox/")
    sp_inbox.add_argument("--title", help="Short note title")
    sp_inbox.add_argument("--tags", help="Comma-separated tags (e.g. hardware,esp32)")
    sp_inbox.add_argument("--author", help="Actor slug (<tool>/<model-slug> or human)")
    sp_inbox.add_argument("--push", action="store_true", help="Stage, commit, and push the new inbox note")

    # hello
    sp_hello = sub.add_parser("hello", help="Have agents ask in each new project how to use the knowledge base there")
    sp_hello.add_argument("state", nargs="?", choices=("on", "off"), help="Add the hook to Claude Code, Codex and Antigravity, or remove it (default: show where it is on)")
    sp_hello.add_argument("--agent", help=argparse.SUPPRESS)

    # connect
    sp_connect = sub.add_parser("connect", parents=[sub_common], help="Show or choose how agents use the knowledge base in the current project")
    sp_connect.add_argument("--lookup", action=argparse.BooleanOptionalAction, help="Search the knowledge base before working something out from scratch")
    sp_connect.add_argument("--note", metavar="PATH", help="The project's own note (e.g. projects/weather-station.md)")
    sp_connect.add_argument("--record", action=argparse.BooleanOptionalAction, help="Record findings and research without being asked")
    sp_connect.add_argument("--never", action="store_true", help="None of these, and don't ask again")

    # check
    sub.add_parser("check", parents=[sub_common], help="Validate OKF v0.3 frontmatter, links, and local/ quarantine rules")

    # index
    sp_index = sub.add_parser("index", parents=[sub_common], help="Deterministically regenerate OKF folder index.md listings")
    sp_index.add_argument("--check", action="store_true", help="Exit non-zero if any index.md is stale")

    # compile
    sp_compile = sub.add_parser("compile", parents=[sub_common], help="Compile sanitized bucket docs (Markdown, HTML, and .docx)")
    sp_compile.add_argument("--output-dir", help="Output directory (default: <state_dir>/compiled)")
    sp_compile.add_argument("--dry-run", action="store_true", help="Print compilation & privacy summary without writing")
    sp_compile.add_argument("--json", action="store_true", help="Output JSON summary")

    # sync-drive
    sp_sync = sub.add_parser("sync-drive", parents=[sub_common], help="Pull repo, validate OKF, and update Google Docs in-place via rclone")
    sp_sync.add_argument("--remote", help="Override rclone remote target directory (e.g. gdrive:Interlocutor)")
    sp_sync.add_argument("--force", action="store_true", help="Re-upload all documents even if SHA-256 is unchanged")
    sp_sync.add_argument("--dry-run", action="store_true", help="Validate and compile without calling rclone")
    sp_sync.add_argument("--json", action="store_true", help="Output JSON report")

    # sync-repo
    sub.add_parser("sync-repo", parents=[sub_common], help="Fast-forward / rebase pull the OKF git checkout when clean")

    # doctor
    sp_doc = sub.add_parser("doctor", parents=[sub_common], help="Run end-to-end health and privacy diagnostic")
    sp_doc.add_argument("--probe-remote", action="store_true", help="Also run a live rclone lsjson probe against Drive")
    sp_doc.add_argument("--json", action="store_true", help="Output JSON")

    # init-config
    sp_init = sub.add_parser("init-config", parents=[sub_common], help="Write a starter 0600 config.toml file")
    sp_init.add_argument("--remote", default="", help="Optional rclone Drive folder (e.g. gdrive:Interlocutor)")
    sp_init.add_argument("--force", action="store_true", help="Overwrite existing config file")

    return p


def _run_hello(args: argparse.Namespace) -> int:
    if args.agent is not None:
        print(answer(args.agent, sys.stdin.buffer.read(), load_config))
        return 0
    if args.state is None:
        for tool in TOOLS.values():
            print(f"{tool.name:<12} {'on' if is_on(tool) else 'off' if shutil.which(tool.command) else 'not installed'}")
        return 0
    if args.state == "on":
        bundle_dir = load_config().bundle_dir
        if not bundle_dir.is_dir():
            raise ValueError(f"there is no knowledge base in {bundle_dir} yet. Create it, or set bundle_dir in {default_config_path()}")
    changed = turn(args.state == "on", launcher())
    for tool in changed:
        print(f"Changed {tool.name}: {tool.file()}")
    if not changed:
        print("Nothing to change")
    elif args.state == "on":
        print(f"In each new project, the first chat now asks how to use the knowledge base in {bundle_dir}")
        for tool in changed:
            if tool.after:
                print(tool.after)
    return 0


def _run_connect(args: argparse.Namespace, bundle_dir: Path) -> int:
    project = project_folder(Path.cwd())
    changes = {name: value for name in ("lookup", "record", "note") if (value := getattr(args, name)) is not None}
    if args.never:
        if changes:
            raise ValueError("--never can't be combined with the other choices")
        changes = {"lookup": False, "record": False, "note": ""}
    if not changes:
        choices = choices_for(project)
        if choices is None:
            print(f"Nothing is chosen yet for {project}. See: interlocutor connect --help")
            return 0
    elif project.is_relative_to(bundle_dir):
        raise ValueError(f"{project} is the knowledge base itself. Run this in the project")
    else:
        if changes.get("note"):
            changes["note"] = find_note(bundle_dir, changes["note"])
        choices = save_choices(project, **changes)
    print(describe(project, choices, bundle_dir))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)

    if not args.subcommand:
        args = parser.parse_args([*argv, "doctor"])

    if args.subcommand == "hello":
        try:
            return _run_hello(args)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    cfg_arg = getattr(args, "sub_config", None) or args.config
    bundle_arg = getattr(args, "sub_bundle", None) or args.bundle

    if args.subcommand == "init-config":
        target = Path(cfg_arg).expanduser() if cfg_arg else default_config_path()
        if target.exists() and not args.force:
            print(f"error: config already exists at {target} (pass --force to overwrite)", file=sys.stderr)
            return 1
        # Absolute, so the config keeps working from systemd or another directory.
        bundle_guess = Path(bundle_arg).expanduser().absolute().as_posix() if bundle_arg else "~/knowledge"
        target.parent.mkdir(parents=True, exist_ok=True)
        content = (
            "[knowledge]\n"
            f"bundle_dir = {json.dumps(bundle_guess, ensure_ascii=False)}\n"
            'doc_prefix = "Interlocutor"\n'
            'default_author = "human"\n\n'
            "[privacy]\n"
            'include_buckets = ["human", "systems", "topics", "research", "projects"]\n'
            'exclude_buckets = ["local", "inbox"]\n'
            'exclude_tags = ["private", "secret", "local-only"]\n'
            "include_drafts = true\n"
            "include_deprecated = false\n\n"
            "[drive]\n"
            f"remote_dir = {json.dumps(args.remote, ensure_ascii=False)}\n"
            "sync_reference_pdfs = true\n"
            "ipv4_only = true\n\n"
            "[git]\n"
            "pull_before_sync = true\n"
        )
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)  # O_CREAT's mode is ignored when --force overwrites a file
            fh.write(content)
        print(f"Wrote 0600 config to {target}")
        return 0

    try:
        cfg = load_config(
            cfg_arg,
            bundle_dir_override=bundle_arg,
            remote_dir_override=getattr(args, "remote", None),
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.subcommand != "doctor" and not cfg.bundle_dir.is_dir():
        print(f"error: knowledge bundle directory not found: {cfg.bundle_dir}", file=sys.stderr)
        return 2

    if args.subcommand == "search":
        hits = search_bundle(
            cfg.bundle_dir,
            args.words,
            note_type=args.note_type,
            tag=args.tag,
            include_local=args.include_local,
            include_body=not args.frontmatter_only,
            limit=args.limit,
        )
        if args.json:
            print(json.dumps([h.__dict__ for h in hits], indent=2))
            return 0
        if not hits:
            print("No matching notes found.")
            return 0
        for h in hits:
            desc = f" — {h.description}" if h.description else ""
            print(f"{h.rel_path} [{h.note_type}]: {h.title}{desc}")
            if h.snippet:
                print(f"  > {h.snippet}")
        return 0

    if args.subcommand == "read":
        try:
            text = read_note_safe(cfg.bundle_dir, args.path, allow_local=args.include_local)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
        return 0

    if args.subcommand == "inbox":
        tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
        author = (args.author or cfg.default_author).strip()
        try:
            created = add_inbox_note(
                cfg.bundle_dir,
                args.content,
                title=args.title,
                tags=tags,
                author=author,
            )
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        rel = created.relative_to(cfg.bundle_dir.resolve()).as_posix()
        if args.push:
            try:
                git_res = git_commit_and_push_inbox(cfg.bundle_dir, created)
                print(f"Captured {rel} ({git_res})")
            except Exception as exc:
                print(f"Captured {rel}, but git push failed: {exc}", file=sys.stderr)
                return 1
        else:
            print(f"Captured {rel}")
        return 0

    if args.subcommand == "connect":
        try:
            return _run_connect(args, cfg.bundle_dir)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.subcommand == "check":
        report = check_bundle(cfg.bundle_dir)
        for w in report.warnings:
            print(f"warning: {w}", file=sys.stderr)
        if not report.ok:
            for e in report.errors:
                print(f"error: {e}", file=sys.stderr)
            print(f"FAILED: {len(report.errors)} error(s), {len(report.warnings)} warning(s).", file=sys.stderr)
            return 1
        print(f"OK: bundle is OKF v0.3 conformant ({len(report.warnings)} warning(s)).")
        return 0

    if args.subcommand == "index":
        changed = index_bundle(cfg.bundle_dir, check_only=args.check)
        if args.check:
            if changed:
                for rel in changed:
                    print(f"stale index: {rel}", file=sys.stderr)
                return 1
            print("OK: all index.md files are up to date.")
            return 0
        if changed:
            print(f"Updated {len(changed)} index file(s): {', '.join(changed)}")
        else:
            print("All index.md files already up to date.")
        return 0

    if args.subcommand == "compile":
        comp = compile_knowledge(cfg)
        out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else (cfg.state_dir / "compiled")
        if not args.dry_run:
            write_compiled_artifacts(comp, out_dir)
        summary = {
            "output_dir": str(out_dir),
            "dry_run": args.dry_run,
            "documents": [
                {
                    "doc_stem": d.doc_stem,
                    "bucket": d.bucket,
                    "note_count": d.note_count,
                    "word_count": d.word_count,
                    "latest_date": d.latest_date,
                    "sha256": d.content_sha256,
                }
                for d in comp.documents
            ],
            "excluded_count": len(comp.excluded),
            "excluded": [{"path": e.rel_path, "reason": e.reason} for e in comp.excluded],
            "reference_pdfs": [p.name for p in comp.reference_pdfs],
        }
        if args.json:
            print(json.dumps(summary, indent=2))
            return 0
        mode_lbl = "Dry-run compiled" if args.dry_run else f"Compiled to {out_dir}"
        print(f"{mode_lbl}: {len(comp.documents)} document(s), {len(comp.excluded)} excluded note(s), {len(comp.reference_pdfs)} reference PDF(s)")
        for d in comp.documents:
            print(f"  - {d.doc_stem}: {d.note_count} notes, {d.word_count} words (sha256={d.content_sha256[:12]}...)")
        return 0

    if args.subcommand == "sync-drive":
        try:
            rep = sync_to_drive(cfg, force=args.force, dry_run=args.dry_run)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        payload = {
            "remote_dir": rep.remote_dir,
            "git_status": rep.git_status,
            "excluded_count": rep.excluded_count,
            "documents": [d.__dict__ for d in rep.documents],
            "synced_pdfs": list(rep.synced_pdfs),
            "skipped_pdfs": list(rep.skipped_pdfs),
            "retired_docs": list(rep.retired_docs),
            "removed_pdfs": list(rep.removed_pdfs),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
            return 0
        print(f"Drive sync -> {rep.remote_dir} (git={rep.git_status}, excluded={rep.excluded_count})")
        for d in rep.documents:
            id_part = f" [id={d.drive_id}]" if d.drive_id else ""
            print(f"  - {d.doc_stem}: {d.action} ({d.note_count} notes, {d.word_count} words){id_part}")
        if rep.synced_pdfs or rep.skipped_pdfs:
            print(f"  - Reference PDFs: {len(rep.synced_pdfs)} uploaded, {len(rep.skipped_pdfs)} unchanged")
        for stem in rep.retired_docs:
            print(f"  - {stem}: replaced with an empty placeholder (no exportable notes left)")
        for name in rep.removed_pdfs:
            print(f"  - References/{name}: removed from Drive (no longer exportable)")
        return 0

    if args.subcommand == "sync-repo":
        try:
            res = git_pull_clean(cfg.bundle_dir)
            print(f"Repository sync: {res}")
            return 0
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.subcommand == "doctor":
        diag = run_doctor(cfg, probe_remote=args.probe_remote)
        if args.json:
            print(json.dumps(diag, indent=2))
        else:
            icons = {"ok": "✓", "warn": "!", "error": "✗", "info": "·"}
            for c in diag["checks"]:
                icon = icons.get(c["status"], "·")
                print(f"  {icon} [{c['id']}] {c['summary']}")
        return 0 if diag["ok"] else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
