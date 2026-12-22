"""Unit tests for OKF v0.3 parsing, validation, search ranking, and atomic inbox capture."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from interlocutor.okf import (
    add_inbox_note,
    check_bundle,
    index_bundle,
    read_note_safe,
    search_bundle,
)


def make_sample_bundle(root: Path) -> None:
    (root / "systems").mkdir(parents=True)
    (root / "topics").mkdir(parents=True)
    (root / "inbox").mkdir(parents=True)
    (root / "local").mkdir(parents=True)

    (root / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: Test Knowledge\ndescription: Unit test bundle.\n---\n# Test Knowledge\n',
        encoding="utf-8",
    )
    (root / "log.md").write_text(
        "# Knowledge Log\n\n## 2026-12-14\n* **Added**: Initialized bundle.\n",
        encoding="utf-8",
    )
    (root / "systems" / "index.md").write_text("# Systems\n", encoding="utf-8")
    (root / "topics" / "index.md").write_text("# Topics\n", encoding="utf-8")
    (root / "inbox" / "index.md").write_text("# Inbox\n", encoding="utf-8")
    (root / "local" / "index.md").write_text("# Local\n", encoding="utf-8")

    (root / "systems" / "microcontroller-board.md").write_text(
        '---\n'
        'type: system\n'
        'title: "Bench Microcontroller Board"\n'
        'description: "Pinout and 3.3V UART wiring notes for bench prototyping."\n'
        'tags: [hardware, esp32, pinout]\n'
        'created: "2026-12-10"\n'
        'author: human\n'
        '---\n'
        '# Bench Microcontroller Board\n\n'
        'GPIO21 and GPIO22 remain free on the I2C header.\n',
        encoding="utf-8",
    )
    (root / "local" / "unverified-draft.md").write_text(
        '---\n'
        'type: draft\n'
        'title: "Unverified Local Draft"\n'
        'description: "Draft containing esp32 rumour from local model."\n'
        'tags: [local-model, esp32]\n'
        'status: draft\n'
        'author: local/qwen-model\n'
        '---\n'
        '# Unverified Local Draft\n\n'
        'GPIO99 does not exist.\n',
        encoding="utf-8",
    )
    index_bundle(root)


class TestOkfAndInbox(unittest.TestCase):
    def test_check_and_index_conformant_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sample_bundle(root)
            report = check_bundle(root)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")
            self.assertEqual(report.warnings, ())
            self.assertEqual(index_bundle(root, check_only=True), [])

    def test_check_rejects_curated_link_to_local_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sample_bundle(root)
            (root / "topics" / "bad-link.md").write_text(
                '---\n'
                'type: topic\n'
                'title: "Bad Link"\n'
                'description: "Curated note linking to local quarantine."\n'
                'author: human\n'
                '---\n'
                '# Bad Link\n\n'
                'See [draft](../local/unverified-draft.md).\n',
                encoding="utf-8",
            )
            report = check_bundle(root)
            self.assertFalse(report.ok)
            self.assertTrue(any("quarantined local/ note" in e for e in report.errors))

    def test_search_excludes_local_by_default_and_ranks_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sample_bundle(root)
            hits = search_bundle(root, ["esp32"])
            self.assertEqual([h.rel_path for h in hits], ["systems/microcontroller-board.md"])
            hits_with_local = search_bundle(root, ["esp32"], include_local=True)
            self.assertEqual(len(hits_with_local), 2)

    def test_read_note_safe_blocks_traversal_and_local_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sample_bundle(root)
            content = read_note_safe(root, "systems/microcontroller-board.md")
            self.assertIn("GPIO21", content)
            with self.assertRaises(PermissionError):
                read_note_safe(root, "../outside.md")
            with self.assertRaises(PermissionError):
                read_note_safe(root, "local/unverified-draft.md")
            allowed = read_note_safe(root, "local/unverified-draft.md", allow_local=True)
            self.assertIn("GPIO99", allowed)

    def test_add_inbox_note_creates_valid_kebab_file_and_updates_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sample_bundle(root)
            created = add_inbox_note(
                root,
                "Pick up M3x8 brass standoffs and JST-SH 4-pin pigtails.",
                title="Shop Hardware List!",
                tags=["Hardware", "shopping list"],
                author="antigravity/gemini-4-carbon",
                today=dt.date(2026, 12, 14),
            )
            self.assertEqual(created.name, "2026-12-14-shop-hardware-list.md")
            report = check_bundle(root)
            self.assertTrue(report.ok, f"Errors after inbox capture: {report.errors}")
            inbox_idx = (root / "inbox" / "index.md").read_text(encoding="utf-8")
            self.assertIn("2026-12-14-shop-hardware-list.md", inbox_idx)


if __name__ == "__main__":
    unittest.main()
