"""Regression tests for privacy leaks, renderer stalls, inbox git handling, and Drive withdrawal."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from interlocutor import okf
from interlocutor.cli import main as cli_main
from interlocutor.compiler import compile_knowledge, markdown_to_docx_bytes, markdown_to_google_doc_html
from interlocutor.config import InterlocutorConfig, load_config
from interlocutor.okf import add_inbox_note, check_bundle, index_bundle, split_frontmatter
from interlocutor.sync import git_commit_and_push_inbox, git_pull_clean, sync_to_drive
from tests_support import FAKE_RCLONE_SCRIPT


class BundleCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "knowledge"
        for b in ("systems", "topics", "references", "inbox", "local"):
            (self.root / b).mkdir(parents=True)
            (self.root / b / "index.md").write_text(f"# {b.title()}\n", encoding="utf-8")
        (self.root / "index.md").write_text('---\nokf_version: "0.3"\n---\n# Test\n', encoding="utf-8")
        self.cfg = InterlocutorConfig(bundle_dir=self.root, state_dir=self.tmp / "state", pull_before_sync=False)

    def note(self, rel: str, body: str = "Body.\n", extra: str = "", title: str = "Title") -> None:
        (self.root / rel).write_text(
            f'---\ntype: note\ntitle: "{title}"\ndescription: "Desc."\nauthor: human\n{extra}---\n{body}', encoding="utf-8"
        )

    def exported(self) -> str:
        return "\n".join(d.markdown for d in compile_knowledge(self.cfg).documents)


class TestPrivacyRegressions(BundleCase):
    def test_every_spelling_of_private_is_excluded(self) -> None:
        spellings = (
            "tags: private\n", "tags: a, private\n", "tags: [a, Private]\n", "Tags: [private]\n", "tags: ['#private']\n",
            "tags: [private] # why\n", "tags:\n- private # why\n", "tag: private\n", '"tags": [private]\n',
            "visibility: Private\n", "Visibility: confidential\n", "private: true\n", "private: true # why\n",
            "tags: [private\n",
        )
        for parser in (okf.yaml, None):
            for extra in spellings:
                with self.subTest(extra=extra, pyyaml=parser is not None), mock.patch.object(okf, "yaml", parser):
                    self.note("systems/a.md", "SECRET\n", extra)
                    self.assertNotIn("SECRET", self.exported())

    def test_bom_and_trailing_space_do_not_hide_frontmatter(self) -> None:
        for prefix in ("\ufeff---\n", "--- \n", "---\r\n"):
            with self.subTest(prefix=prefix):
                fm, _, err = split_frontmatter(prefix + "tags: [private]\n---\nx")
                self.assertIsNone(err)
                self.assertEqual(fm, {"tags": ["private"]})

    def test_symlink_cannot_smuggle_quarantined_note(self) -> None:
        self.note("local/draft.md", "SECRET\n")
        (self.root / "systems/ok.md").symlink_to(self.root / "local/draft.md")
        outside = self.tmp / "outside.md"
        outside.write_text("---\ntype: note\n---\nSECRET\n", encoding="utf-8")
        (self.root / "systems/out.md").symlink_to(outside)
        self.assertNotIn("SECRET", self.exported())

    def test_all_reference_forms_to_private_files_are_redacted(self) -> None:
        self.note("systems/hidden-thing.md", extra="tags: [private]\n")
        self.note(
            "systems/pub.md",
            "```inline``` code\n[a](hidden-thing.md) ![b](hidden-thing.jpg) [c](<hidden-thing.md> \"t\")\n\n"
            "[ref]: ./hidden-thing.md\n\nSee `systems/hidden-thing.md`.\n\n```\ncat hidden-thing.md\n```\n"
            "[web](https://example.com/x/hidden-thing.md)\n",
            title="About hidden-thing.md",
        )
        out = self.exported().replace("https://example.com/x/hidden-thing.md", "URL")
        self.assertNotIn("hidden-thing", out)
        self.assertIn("[web](URL)", out)

    def test_pdfs_of_private_notes_are_withheld(self) -> None:
        for name in ("scan", "other", "public"):
            (self.root / f"references/{name}.pdf").write_bytes(b"%PDF")
        self.note("references/scan.md", extra="tags: private\n")
        self.note("references/wrapper.md", "See [it](other.pdf)\n", "visibility: private\n")
        self.note("systems/pub.md", "[scan](../references/scan.pdf)\n")
        result = compile_knowledge(self.cfg)
        self.assertEqual([p.name for p in result.reference_pdfs], ["public.pdf"])
        self.assertEqual(result.withheld_pdfs, ("other.pdf", "scan.pdf"))
        self.assertNotIn("scan.pdf", result.documents[0].markdown)

    def test_excluding_references_bucket_also_stops_pdfs(self) -> None:
        (self.root / "references/x.pdf").write_bytes(b"%PDF")
        cfg = InterlocutorConfig(bundle_dir=self.root, exclude_buckets=frozenset({"references"}))
        self.assertEqual(compile_knowledge(cfg).reference_pdfs, ())

    def test_quoted_booleans_are_rejected(self) -> None:
        path = self.tmp / "c.toml"
        path.write_text('[privacy]\ninclude_drafts = "false"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(path)


class TestRenderer(unittest.TestCase):
    def docx_text(self, md: str) -> str:
        with zipfile.ZipFile(io.BytesIO(markdown_to_docx_bytes("t", md))) as zf:
            return zf.read("word/document.xml").decode("utf-8")

    def test_hash_without_space_does_not_stall(self) -> None:
        for md in ("#hashtag\n", "#!/bin/sh\n", "####### seven\n", "```a``` b\n", "#"):
            with self.subTest(md=md):
                self.assertIn("<w:p>", self.docx_text(md))
                self.assertIn("<p>", markdown_to_google_doc_html("t", md))

    def test_escaped_pipes_and_wide_rows_keep_their_content(self) -> None:
        xml = self.docx_text("| a | b |\n|---|---|\n| x \\| y | z | extra |\n")
        self.assertIn(">x | y<", xml)
        self.assertIn(">extra<", xml)
        self.assertEqual(xml.count("<w:gridCol/>"), 3)

    def test_html_list_markers_are_stripped(self) -> None:
        out = markdown_to_google_doc_html("t", "- one\n- two\n\n1. three\n")
        self.assertIn("<ul><li>one</li><li>two</li></ul>", out)
        self.assertIn("<ol><li>three</li></ol>", out)


class TestInbox(BundleCase):
    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd or self.root), *args], check=True, capture_output=True, text=True
        ).stdout

    def identify(self, repo: Path) -> None:
        for key, val in (("user.email", "test@example.com"), ("user.name", "Test"), ("commit.gpgsign", "false")):
            self.git("config", key, val, cwd=repo)

    def init_repo(self) -> Path:
        index_bundle(self.root)
        bare, other = self.tmp / "bare.git", self.tmp / "other"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        self.git("init", "-q", "-b", "main")
        self.identify(self.root)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.git("remote", "add", "origin", str(bare))
        self.git("push", "-q", "-u", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
        self.identify(other)
        return other

    def test_awkward_input_still_yields_a_conformant_bundle(self) -> None:
        for parser in (okf.yaml, None):
            with mock.patch.object(okf, "yaml", parser):
                add_inbox_note(self.root, 'C:\\temp\\x "quoted" [[ -f a ]] [r](/abs) [e]( )', tags=["2026", "true"])
                add_inbox_note(self.root, "body", title="two\nlines: # x")
                self.assertEqual(check_bundle(self.root).errors, ())

    def test_bad_input_is_rejected_without_writing(self) -> None:
        for content, author in ((" \n", "human"), ("x", "not valid")):
            with self.assertRaises(ValueError):
                add_inbox_note(self.root, content, author=author)
        self.assertEqual([p.name for p in (self.root / "inbox").iterdir()], ["index.md"])

    def test_push_with_tracked_index_leaves_other_staged_work_alone(self) -> None:
        self.init_repo()
        self.note("topics/wip.md")
        self.git("add", "topics/wip.md")
        res = git_commit_and_push_inbox(self.root, add_inbox_note(self.root, "hello"))
        self.assertEqual(res, "committed-and-pushed")
        self.assertNotIn("wip", self.git("show", "--name-only", "HEAD"))
        self.assertIn("A  topics/wip.md", self.git("status", "--porcelain"))

    def test_concurrent_captures_from_two_devices_merge(self) -> None:
        other = self.init_repo()
        git_commit_and_push_inbox(other, add_inbox_note(other, "from the phone"))
        res = git_commit_and_push_inbox(self.root, add_inbox_note(self.root, "from the desk"))
        self.assertEqual(res, "committed-and-pushed")
        index = (self.root / "inbox/index.md").read_text(encoding="utf-8")
        self.assertIn("from the phone", index)
        self.assertIn("from the desk", index)
        self.assertEqual(index_bundle(self.root, check_only=True), [])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_real_conflict_aborts_the_rebase(self) -> None:
        other = self.init_repo()
        for repo, text in ((other, "theirs"), (self.root, "ours")):
            (repo / "topics/index.md").write_text(f"# {text}\n", encoding="utf-8")
            self.git("commit", "-qam", text, cwd=repo)
        self.git("push", "-q", cwd=other)
        with self.assertRaises(RuntimeError):
            git_pull_clean(self.root)
        self.assertEqual((self.root / "topics/index.md").read_text(encoding="utf-8"), "# ours\n")
        self.assertEqual(self.git("status", "--porcelain"), "")


class TestDriveWithdrawal(BundleCase):
    def setUp(self) -> None:
        super().setUp()
        fake = self.tmp / "bin" / "fake-rclone"
        fake.parent.mkdir()
        fake.write_text(FAKE_RCLONE_SCRIPT, encoding="utf-8")
        fake.chmod(0o755)
        self.drive = fake.parent / "fake_drive"
        self.cfg = InterlocutorConfig(
            bundle_dir=self.root, state_dir=self.tmp / "state", remote_dir="gdrive:A",
            rclone_bin=str(fake), pull_before_sync=False,
        )

    def test_content_made_private_is_withdrawn_from_drive(self) -> None:
        self.note("systems/a.md", "SECRET\n")
        (self.root / "references/a.pdf").write_bytes(b"%PDF")
        (self.root / "references/keep.pdf").write_bytes(b"%PDF")
        first = sync_to_drive(self.cfg)
        self.assertEqual(set(first.synced_pdfs), {"a.pdf", "keep.pdf"})
        unmanaged = self.drive / "A/References/mine.pdf"
        unmanaged.write_bytes(b"user file")

        self.note("systems/a.md", "SECRET\n", "tags: [private]\n")
        self.note("references/a.md", extra="tags: [private]\n")
        second = sync_to_drive(self.cfg)
        self.assertEqual(second.retired_docs, ("Interlocutor-Systems",))
        self.assertEqual(second.removed_pdfs, ("a.pdf",))
        self.assertFalse((self.drive / "A/References/a.pdf").exists())
        self.assertTrue((self.drive / "A/References/keep.pdf").exists())
        self.assertTrue(unmanaged.exists())
        with zipfile.ZipFile(self.drive / "A/Interlocutor-Systems.docx") as zf:
            self.assertNotIn(b"SECRET", zf.read("word/document.xml"))

        third = sync_to_drive(self.cfg)
        self.assertEqual((third.retired_docs, third.removed_pdfs), ((), ()))

        self.note("systems/a.md", "PUBLIC\n")
        fourth = sync_to_drive(self.cfg)
        self.assertEqual(fourth.documents[0].action, "updated")
        self.assertEqual(fourth.documents[0].drive_id, first.documents[0].drive_id)

    def test_state_from_one_remote_is_not_trusted_for_another(self) -> None:
        self.note("systems/a.md", "one\n")
        sync_to_drive(self.cfg)
        stale = self.drive / "B/Interlocutor-Systems.docx"
        stale.parent.mkdir()
        stale.write_bytes(b"old")
        other = InterlocutorConfig(**{**self.cfg.__dict__, "remote_dir": "gdrive:B"})
        self.assertEqual(sync_to_drive(other).documents[0].action, "updated")

    def test_dry_run_writes_nothing(self) -> None:
        self.note("systems/a.md")
        sync_to_drive(self.cfg, dry_run=True)
        self.assertFalse(self.cfg.state_dir.exists())


class TestCli(BundleCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            return cli_main(list(args)), out.getvalue()

    def test_global_options_survive_the_default_subcommand(self) -> None:
        rc, out = self.run_cli("--bundle", str(self.tmp / "nope"))
        self.assertEqual(rc, 1)
        self.assertIn(str(self.tmp / "nope"), out)

    def test_missing_bundle_is_an_error_and_is_not_created(self) -> None:
        missing = self.tmp / "nope"
        for cmd in (["search", "x"], ["inbox", "x"], ["index"], ["check"]):
            self.assertEqual(self.run_cli("--bundle", str(missing), *cmd)[0], 2)
        self.assertFalse(missing.exists())

    def test_reading_binary_file_reports_an_error(self) -> None:
        (self.root / "references/x.pdf").write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.run_cli("--bundle", str(self.root), "read", "references/x.pdf")[0], 1)
        (self.root / "systems/bad.md").write_bytes(b"\xff\xfe\x00")
        self.assertFalse(check_bundle(self.root).ok)

    def test_init_config_quotes_values_and_tightens_mode(self) -> None:
        cfg = self.tmp / "c.toml"
        cfg.write_text("", encoding="utf-8")
        cfg.chmod(0o644)
        odd = self.tmp / 'a "b" \\c'
        rc, _ = self.run_cli("--config", str(cfg), "--bundle", str(odd), "init-config", "--force")
        self.assertEqual(rc, 0)
        self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_config(cfg).bundle_dir, odd)


if __name__ == "__main__":
    unittest.main()
