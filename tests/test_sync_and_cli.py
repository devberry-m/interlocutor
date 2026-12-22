"""Unit tests for Interlocutor's in-place rclone Google Docs sync engine, self-healing, and CLI commands."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from interlocutor.cli import main as cli_main
from interlocutor.config import InterlocutorConfig
from interlocutor.okf import index_bundle
from interlocutor.sync import sync_to_drive
from tests_support import FAKE_RCLONE_SCRIPT


class TestSyncAndCli(unittest.TestCase):
    def _setup_env(self, tmp_path: Path) -> tuple[Path, Path, Path]:
        bundle = tmp_path / "knowledge"
        for b in ("systems", "topics", "references", "inbox", "local"):
            (bundle / b).mkdir(parents=True)
            (bundle / b / "index.md").write_text(f"# {b.title()}\n", encoding="utf-8")
        (bundle / "index.md").write_text(
            '---\nokf_version: "0.3"\ntitle: Sync Test\ndescription: Sync test bundle.\n---\n# Sync Test\n',
            encoding="utf-8",
        )
        (bundle / "systems" / "router.md").write_text(
            '---\ntype: system\ntitle: "Edge Router"\ndescription: "VLAN map."\nauthor: human\n---\n# Edge Router\n\nVLAN 10 active.\n',
            encoding="utf-8",
        )
        (bundle / "topics" / "soldering.md").write_text(
            '---\ntype: topic\ntitle: "Soldering"\ndescription: "Flux guide."\nauthor: human\n---\n# Soldering\n\nRosin core.\n',
            encoding="utf-8",
        )
        (bundle / "references" / "datasheet.pdf").write_bytes(b"%PDF-1.4 sample")
        index_bundle(bundle)

        rclone_dir = tmp_path / "bin"
        rclone_dir.mkdir()
        fake_rclone = rclone_dir / "fake-rclone"
        fake_rclone.write_text(FAKE_RCLONE_SCRIPT, encoding="utf-8")
        fake_rclone.chmod(fake_rclone.stat().st_mode | stat.S_IEXEC)
        return bundle, fake_rclone, rclone_dir / "rclone_calls.jsonl"

    def _read_calls(self, log_file: Path) -> list[dict]:
        if not log_file.exists():
            return []
        return [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def test_sync_creates_skips_unchanged_updates_in_place_and_self_heals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, fake_rclone, log_file = self._setup_env(root)
            cfg = InterlocutorConfig(
                bundle_dir=bundle,
                remote_dir="gdrive:InterlocutorTest",
                state_dir=root / "state",
                rclone_bin=str(fake_rclone),
                pull_before_sync=False,
            )

            # 1. Initial sync creates 2 Google Docs + 1 PDF
            rep1 = sync_to_drive(cfg)
            actions1 = {d.bucket: (d.action, d.drive_id) for d in rep1.documents}
            self.assertEqual(actions1["systems"][0], "created")
            self.assertEqual(actions1["topics"][0], "created")
            sys_id = actions1["systems"][1]
            top_id = actions1["topics"][1]
            self.assertTrue(sys_id.startswith("drive_id_"))
            self.assertEqual(rep1.synced_pdfs, ("datasheet.pdf",))

            # 2. Second sync with no changes uploads 0 docs and 0 PDFs
            before_calls = len(self._read_calls(log_file))
            rep2 = sync_to_drive(cfg)
            after_calls = self._read_calls(log_file)[before_calls:]
            self.assertTrue(all(d.action == "unchanged" for d in rep2.documents))
            self.assertEqual(rep2.synced_pdfs, ())
            self.assertEqual(rep2.skipped_pdfs, ("datasheet.pdf",))
            self.assertFalse(any(c["op"] == "copyto" for c in after_calls))

            # 3. Edit systems/router.md -> only systems updates, preserving EXACT Drive File ID!
            (bundle / "systems" / "router.md").write_text(
                '---\ntype: system\ntitle: "Edge Router"\ndescription: "VLAN map."\nauthor: human\n---\n# Edge Router\n\nVLAN 10 and VLAN 20 active.\n',
                encoding="utf-8",
            )
            rep3 = sync_to_drive(cfg)
            actions3 = {d.bucket: (d.action, d.drive_id) for d in rep3.documents}
            self.assertEqual(actions3["systems"], ("updated", sys_id))
            self.assertEqual(actions3["topics"], ("unchanged", top_id))

            # 4. Simulate remote doc deleted in Drive UI -> self-heals on next run
            remote_topics_file = fake_rclone.parent / "fake_drive" / "InterlocutorTest" / "Interlocutor-Topics.docx"
            remote_topics_file.unlink()
            rep4 = sync_to_drive(cfg)
            actions4 = {d.bucket: d.action for d in rep4.documents}
            self.assertEqual(actions4["topics"], "created")

    def test_sync_fails_closed_if_okf_check_has_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, fake_rclone, _ = self._setup_env(root)
            (bundle / "local" / "bad.md").write_text("# raw draft\n", encoding="utf-8")
            (bundle / "systems" / "leak.md").write_text(
                '---\ntype: system\ntitle: "Leak"\ndescription: "Bad link."\nauthor: human\n---\nSee [bad](../local/bad.md)\n',
                encoding="utf-8",
            )
            cfg = InterlocutorConfig(
                bundle_dir=bundle,
                remote_dir="gdrive:InterlocutorTest",
                state_dir=root / "state",
                rclone_bin=str(fake_rclone),
                pull_before_sync=False,
            )
            with self.assertRaises(RuntimeError):
                sync_to_drive(cfg)

    def test_cli_end_to_end_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, fake_rclone, _ = self._setup_env(root)
            cfg_path = root / "config.toml"

            # init-config
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--config", str(cfg_path), "--bundle", str(bundle), "init-config", "--remote", "gdrive:CliTest"])
            self.assertEqual(rc, 0)
            self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)

            # Append fake rclone binary to config
            with cfg_path.open("a", encoding="utf-8") as fh:
                fh.write('\n# test override\n')
            txt = cfg_path.read_text(encoding="utf-8").replace(
                'remote_dir = "gdrive:CliTest"',
                f'remote_dir = "gdrive:CliTest"\nstate_dir = "{(root / "cli_state").as_posix()}"\nrclone_bin = "{fake_rclone.as_posix()}"',
            )
            cfg_path.write_text(txt, encoding="utf-8")
            os.chmod(cfg_path, 0o600)

            # search --json
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--config", str(cfg_path), "search", "VLAN", "--json"])
            self.assertEqual(rc, 0)
            hits = json.loads(out.getvalue())
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["rel_path"], "systems/router.md")

            # inbox + check
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--config", str(cfg_path), "inbox", "Test field note", "--title", "Field Drop", "--tags", "field"])
            self.assertEqual(rc, 0)
            self.assertIn("Captured inbox/", out.getvalue())

            # doctor --json
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--config", str(cfg_path), "doctor", "--json"])
            self.assertEqual(rc, 0)
            diag = json.loads(out.getvalue())
            self.assertTrue(diag["ok"])


if __name__ == "__main__":
    unittest.main()
