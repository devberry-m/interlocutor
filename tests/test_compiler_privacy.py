"""Unit tests for Interlocutor's privacy sanitization, quarantine exclusion, and deterministic HTML compilation."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from interlocutor.compiler import compile_knowledge
from interlocutor.config import InterlocutorConfig, load_config
from interlocutor.okf import index_bundle


class TestCompilerPrivacy(unittest.TestCase):
    def _build_fixture(self, root: Path) -> None:
        for folder in ("human", "systems", "topics", "research", "projects", "references", "inbox", "local"):
            (root / folder).mkdir(parents=True, exist_ok=True)
            (root / folder / "index.md").write_text(f"# {folder.title()}\n", encoding="utf-8")
        (root / "index.md").write_text(
            '---\nokf_version: "0.3"\ntitle: Fixture\ndescription: Compiler test fixture.\n---\n# Fixture\n',
            encoding="utf-8",
        )
        # 1. Normal public-safe system note with GFM table + link to private note + link to normal note
        (root / "systems" / "bench-psu.md").write_text(
            '---\n'
            'type: system\n'
            'title: "Bench Power Supply"\n'
            'description: "Adjustable 0-30V 5A DC power supply settings."\n'
            'tags: [hardware, power]\n'
            'created: "2026-12-12"\n'
            'reviewed: "2026-12-13"\n'
            'author: human\n'
            '---\n'
            '# Bench Power Supply\n\n'
            'Consult [Private Account Vault](secret-credentials.md), [Private Contract](../references/private-contract.md), '
            '[Pinout Datasheet](../references/public-pinout.md), or [Soldering Guide](../topics/soldering.md).\n\n'
            '| Rail | Voltage | Limit |\n'
            '| :--- | :--- | :--- |\n'
            '| Logic | `3.3 V` | `0.5 A` |\n',
            encoding="utf-8",
        )
        # 2. Private-tagged system note that MUST be stripped
        (root / "systems" / "secret-credentials.md").write_text(
            '---\n'
            'type: system\n'
            'title: "Private Account Vault"\n'
            'description: "Sensitive recovery notes."\n'
            'tags: [security, private]\n'
            'created: "2026-12-12"\n'
            'author: human\n'
            '---\n'
            '# Private Account Vault\n\n'
            'TOP_SECRET_MARKER_DO_NOT_EXPORT_12345\n',
            encoding="utf-8",
        )
        # 3. Normal topic note
        (root / "topics" / "soldering.md").write_text(
            '---\n'
            'type: topic\n'
            'title: "Lead-Free Soldering Profiles"\n'
            'description: "Iron temperatures for SAC305 solder."\n'
            'tags: [hardware]\n'
            'created: "2026-12-11"\n'
            'author: human\n'
            '---\n'
            '# Lead-Free Soldering Profiles\n\n'
            'Use 350C for standard SMD pads.\n',
            encoding="utf-8",
        )
        # 4. Quarantined local/ note that MUST NEVER be exported even if config is misconfigured
        (root / "local" / "hallucinated.md").write_text(
            '---\n'
            'type: draft\n'
            'title: "Local Draft"\n'
            'description: "Unverified local output."\n'
            'tags: [local-model]\n'
            'status: draft\n'
            'author: local/test-model\n'
            '---\n'
            '# Local Draft\n\n'
            'QUARANTINED_LOCAL_MARKER_99999\n',
            encoding="utf-8",
        )
        # 5. Reference PDFs (one public datasheet + note, one paired with a private reference note)
        (root / "references" / "public-pinout.md").write_text(
            '---\n'
            'type: reference\n'
            'title: "Public Pinout Datasheet"\n'
            'description: "Saved vendor pinout datasheet."\n'
            'tags: [hardware]\n'
            'author: human\n'
            '---\n'
            '# Public Pinout Datasheet\n',
            encoding="utf-8",
        )
        (root / "references" / "public-pinout.pdf").write_bytes(b"%PDF-1.4 public")
        (root / "references" / "private-contract.md").write_text(
            '---\n'
            'type: reference\n'
            'title: "Private Contract"\n'
            'description: "Private contract scan."\n'
            'tags: [private]\n'
            'author: human\n'
            '---\n'
            '# Private Contract\n',
            encoding="utf-8",
        )
        (root / "references" / "private-contract.pdf").write_bytes(b"%PDF-1.4 secret")
        index_bundle(root)

    def test_compiler_strips_local_and_private_and_redacts_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_fixture(root)
            cfg = InterlocutorConfig(bundle_dir=root, state_dir=root / ".state")
            result = compile_knowledge(cfg)

            by_bucket = {d.bucket: d for d in result.documents}
            self.assertEqual(set(by_bucket.keys()), {"systems", "topics"})

            sys_doc = by_bucket["systems"]
            self.assertEqual(sys_doc.note_count, 1)
            self.assertNotIn("TOP_SECRET_MARKER_DO_NOT_EXPORT_12345", sys_doc.markdown)
            self.assertNotIn("TOP_SECRET_MARKER_DO_NOT_EXPORT_12345", sys_doc.html_doc)
            self.assertNotIn("QUARANTINED_LOCAL_MARKER_99999", sys_doc.markdown)

            # Link to private notes are redacted; links to public notes/references keep canonical path annotations
            self.assertIn("Private Account Vault *(private note omitted)*", sys_doc.markdown)
            self.assertIn("Private Contract *(private note omitted)*", sys_doc.markdown)
            self.assertIn("**Pinout Datasheet** (`references/public-pinout.md`)", sys_doc.markdown)
            self.assertIn("**Soldering Guide** (`topics/soldering.md`)", sys_doc.markdown)

            # HTML & OOXML .docx rendering works and never leaks excluded strings
            self.assertIn("<table", sys_doc.html_doc)
            self.assertIn("<code>3.3 V</code>", sys_doc.html_doc)
            with zipfile.ZipFile(io.BytesIO(sys_doc.docx_bytes), "r") as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("<w:tbl>", doc_xml)
            self.assertIn("Heading2", doc_xml)
            self.assertNotIn("TOP_SECRET_MARKER_DO_NOT_EXPORT_12345", doc_xml)
            self.assertNotIn("QUARANTINED_LOCAL_MARKER_99999", doc_xml)

            # Deterministic SHA-256 & deterministic .docx bytes across repeated invocations
            second = compile_knowledge(cfg)
            self.assertEqual(sys_doc.content_sha256, second.documents[0].content_sha256)
            self.assertEqual(sys_doc.docx_bytes, second.documents[0].docx_bytes)

            # Reference PDF filtering skips PDF paired with private-tagged reference note
            pdf_names = [p.name for p in result.reference_pdfs]
            self.assertEqual(pdf_names, ["public-pinout.pdf"])

    def test_config_cannot_override_mandatory_local_or_private_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_fixture(root)
            bad_cfg_file = root / "unsafe.toml"
            bad_cfg_file.write_text(
                '[knowledge]\n'
                f'bundle_dir = "{root.as_posix()}"\n'
                '[privacy]\n'
                'include_buckets = ["systems", "local"]\n'
                'exclude_buckets = []\n'
                'exclude_tags = []\n',
                encoding="utf-8",
            )
            cfg = load_config(bad_cfg_file)
            self.assertIn("local", cfg.exclude_buckets)
            self.assertNotIn("local", cfg.include_buckets)
            self.assertIn("private", cfg.exclude_tags)


if __name__ == "__main__":
    unittest.main()
