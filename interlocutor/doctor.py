"""End-to-end health diagnostic (`interlocutor doctor`)."""

from __future__ import annotations

import json
import shutil
import subprocess

from interlocutor.compiler import compile_knowledge
from interlocutor.config import InterlocutorConfig
from interlocutor.okf import check_bundle, index_bundle


def run_doctor(cfg: InterlocutorConfig, *, probe_remote: bool = False) -> dict:
    checks: list[dict] = []

    def add(check_id: str, status: str, summary: str) -> None:
        checks.append({"id": check_id, "status": status, "summary": summary})

    # 1. Config & bundle existence
    if cfg.config_path and cfg.config_path.is_file():
        mode = cfg.config_path.stat().st_mode & 0o777
        if mode & 0o077:
            add("config", "warn", f"Config loaded ({cfg.config_path}), recommend chmod 600 (currently {oct(mode)})")
        else:
            add("config", "ok", f"Config loaded ({cfg.config_path}, mode {oct(mode)})")
    else:
        add("config", "info", "Using default/env configuration (no config.toml file present)")

    if not cfg.bundle_dir.is_dir():
        add("bundle", "error", f"Knowledge bundle directory not found: {cfg.bundle_dir}")
        return {"ok": False, "checks": checks}
    add("bundle", "ok", f"Bundle directory found ({cfg.bundle_dir})")

    # 2. OKF conformance & index freshness
    report = check_bundle(cfg.bundle_dir)
    stale = index_bundle(cfg.bundle_dir, check_only=True)
    if not report.ok:
        add("okf_check", "error", f"OKF check failed ({len(report.errors)} error(s)): {report.errors[0]}")
    elif stale:
        add("okf_check", "warn", f"OKF frontmatter valid, {len(stale)} stale index.md file(s): {', '.join(stale)}")
    else:
        add("okf_check", "ok", f"OKF v0.3 conformant (0 errors, {len(report.warnings)} warning(s), indexes current)")

    # 3. Privacy & quarantine compiler dry-run
    comp = compile_knowledge(cfg)
    total_notes = sum(d.note_count for d in comp.documents)
    total_words = sum(d.word_count for d in comp.documents)
    add(
        "compiler",
        "ok",
        f"Compiled {len(comp.documents)} bucket doc(s) ({total_notes} notes, {total_words} words; "
        f"{len(comp.excluded)} excluded from export; {len(comp.reference_pdfs)} reference PDF(s))",
    )

    # 4. Git checkout status
    if (cfg.bundle_dir / ".git").exists():
        git_path = shutil.which("git")
        first_remote = ""
        if git_path:
            rem = subprocess.run(
                [git_path, "-C", str(cfg.bundle_dir), "remote", "-v"],
                text=True,
                capture_output=True,
                check=False,
            )
            first_remote = next((ln.strip() for ln in rem.stdout.splitlines() if ln.strip()), "")
        if not git_path:
            add("git", "warn", "git is not installed; repository pulls and inbox pushes are unavailable")
        elif first_remote:
            add("git", "ok", f"Git remote configured ({first_remote.split()[0]})")
        else:
            add("git", "warn", "Git repository initialized without a remote origin")
    else:
        add("git", "warn", "Bundle directory is not a git repository")

    # 5. Drive sync state & rclone availability
    state_file = cfg.state_dir / "drive_state.json"
    if cfg.remote_dir:
        rclone_path = shutil.which(cfg.rclone_bin)
        if not rclone_path:
            add("drive", "error", f"rclone binary '{cfg.rclone_bin}' not found on PATH")
        else:
            doc_ids = {}
            if state_file.is_file():
                try:
                    st = json.loads(state_file.read_text(encoding="utf-8"))
                    doc_ids = {k: v.get("drive_id", "") for k, v in st.get("documents", {}).items() if v.get("drive_id")}
                except Exception:
                    doc_ids = {}
            add(
                "drive",
                "ok",
                f"Drive remote '{cfg.remote_dir}' configured ({len(doc_ids)} cached Google Doc ID(s))",
            )
            if probe_remote and rclone_path:
                cmd = [rclone_path]
                if cfg.ipv4_only:
                    cmd.extend(["--bind", "0.0.0.0"])
                cmd.extend(["lsjson", cfg.remote_dir, "--drive-export-formats", "docx"])
                probe = subprocess.run(cmd, text=True, capture_output=True, check=False)
                if probe.returncode == 0:
                    items = json.loads(probe.stdout or "[]")
                    add("drive_probe", "ok", f"Live Drive probe succeeded ({len(items)} item(s) in {cfg.remote_dir})")
                else:
                    add("drive_probe", "error", f"Live Drive probe failed: {probe.stderr.strip()}")
    else:
        add("drive", "info", "Drive sync disabled on this machine (drive.remote_dir unset)")

    # 6. Optional Antigravity Remote Control daemon check (if `agy` is installed)
    agy_path = shutil.which("agy")
    if agy_path:
        try:
            rc = subprocess.run(
                [agy_path, "remote-control", "status"], text=True, capture_output=True, check=False, timeout=15
            )
            summary_line = next((ln.strip() for ln in (rc.stdout + "\n" + rc.stderr).splitlines() if ln.strip()), "checked")
        except (OSError, subprocess.TimeoutExpired):
            summary_line = "status check did not respond"
        add("remote_control", "info", f"agy present ({summary_line[:120]})")

    has_errors = any(c["status"] == "error" for c in checks)
    return {"ok": not has_errors, "checks": checks}
