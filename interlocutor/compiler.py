"""Privacy-sanitizing OKF v0.3 bucket compiler (deterministic Markdown, HTML, and pure-stdlib OOXML .docx)."""

from __future__ import annotations

import dataclasses
import hashlib
import html
import io
import os
import re
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote

from interlocutor.config import InterlocutorConfig, MANDATORY_EXCLUDED_BUCKETS, MANDATORY_EXCLUDED_TAGS
from interlocutor.okf import EXPORTABLE_VISIBILITIES, NoteRecord, fence_closes, fence_open, link_target, load_notes

BUCKET_DISPLAY_TITLES = {
    "human": "Human-Guides",
    "systems": "Systems",
    "topics": "Topics",
    "research": "Research",
    "projects": "Projects",
    "references": "References",
}

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_LINK_OR_IMAGE_RE = re.compile(r"!?\[([^\]]*)\]\((<[^>]*>[^)]*|[^)]+)\)")
_LIST_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+\.)\s+(.*)$")
_TABLE_RULE_RE = re.compile(r"^\s*\|?(?=[^-]*-)[\s:-]+\|[\s|:-]*$")
_HRULES = frozenset({"---", "***", "___"})
REDACTED = "(private note omitted)"
_FIXED_ZIP_DT = (2026, 1, 1, 0, 0, 0)


@dataclasses.dataclass(frozen=True)
class CompiledDocument:
    bucket: str
    doc_stem: str
    title: str
    note_count: int
    word_count: int
    latest_date: str
    content_sha256: str
    markdown: str
    html_doc: str
    docx_bytes: bytes
    included_paths: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class ExcludedNote:
    rel_path: str
    reason: str


@dataclasses.dataclass(frozen=True)
class CompilationResult:
    documents: tuple[CompiledDocument, ...]
    excluded: tuple[ExcludedNote, ...]
    reference_pdfs: tuple[Path, ...]
    # Names of references/*.pdf withheld because they belong to a non-exportable note.
    withheld_pdfs: tuple[str, ...] = ()


def bucket_doc_names(cfg: InterlocutorConfig, bucket: str) -> tuple[str, str]:
    """Return (doc_stem, doc_title) for a bucket's compiled document."""
    suffix = BUCKET_DISPLAY_TITLES.get(bucket, bucket.replace("-", " ").title().replace(" ", "-"))
    return f"{cfg.doc_prefix}-{suffix}", f"{cfg.doc_prefix} Knowledge — {suffix.replace('-', ' ')}"


def should_exclude_note(note: NoteRecord, cfg: InterlocutorConfig) -> str | None:
    """Return human-readable exclusion reason if note must not leave local storage, else None."""
    excluded_buckets = cfg.exclude_buckets | MANDATORY_EXCLUDED_BUCKETS
    excluded_tags = {t.lower() for t in (cfg.exclude_tags | MANDATORY_EXCLUDED_TAGS)}

    if not note.bucket:
        return "root-file"
    if note.bucket in excluded_buckets:
        return f"excluded-bucket:{note.bucket}"
    if note.load_error:
        return f"unreadable:{note.load_error.splitlines()[0]}"
    if note.visibility not in EXPORTABLE_VISIBILITIES:
        return f"visibility:{note.visibility}"
    note_tags_lower = {t.lower() for t in note.tags}
    hit_tags = sorted(note_tags_lower & excluded_tags)
    if hit_tags:
        return f"excluded-tag:{','.join(hit_tags)}"
    if note.status == "draft" and not cfg.include_drafts:
        return "status:draft"
    if note.status == "deprecated" and not cfg.include_deprecated:
        return "status:deprecated"
    if note.bucket not in cfg.include_buckets:
        return f"unselected-bucket:{note.bucket}"
    return None


@dataclasses.dataclass(frozen=True)
class _Redactor:
    """Removes references to non-exportable files from text that is about to leave local storage."""

    bundle_dir: Path
    excluded_buckets: frozenset[str]
    excluded_paths: frozenset[str]  # every excluded note, plus withheld PDFs
    private_stems: frozenset[str]  # privacy-excluded notes without suffix, so sidecar scans/photos match too
    literal_re: re.Pattern[str] | None

    def _is_excluded(self, rel: str) -> bool:
        top = rel.split("/", 1)[0]
        return (
            top in self.excluded_buckets
            or rel in self.excluded_paths
            or str(Path(rel).with_suffix("")).lower() in self.private_stems
        )

    def text(self, value: str, note_rel_path: str) -> str:
        """Redact one run of non-code text (a body line, title, or description)."""
        note_parent = (self.bundle_dir / note_rel_path).parent

        def _replace(match: re.Match[str]) -> str:
            label, target = match.group(1), link_target(match.group(2))
            if not target or target.startswith("#") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                return match.group(0)
            path_part, _, frag = target.partition("#")
            # Judge both the written path and the real one, so a symlink cannot disguise the target.
            written = Path(os.path.normpath(note_parent / unquote(path_part)))
            rels: list[str] = []
            for candidate in (written, written.resolve()):
                try:
                    rels.append(candidate.relative_to(self.bundle_dir).as_posix())
                except ValueError:
                    return label
            if any(self._is_excluded(r) for r in rels):
                return f"{label} *{REDACTED}*"
            return f"**{label}** (`{rels[0]}#{frag}`)" if frag else f"**{label}** (`{rels[0]}`)"

        return self.literals(_LINK_OR_IMAGE_RE.sub(_replace, value))

    def literals(self, value: str) -> str:
        """Redact bare mentions of private file names (prose, code, or reference-style link definitions)."""
        return self.literal_re.sub(REDACTED, value) if self.literal_re else value

    def body(self, body: str, note_rel_path: str) -> str:
        out: list[str] = []
        in_fence: str | None = None
        for line in body.splitlines():
            if in_fence is not None:
                if fence_closes(line, in_fence):
                    in_fence = None
                out.append(self.literals(line))
                continue
            in_fence = fence_open(line)
            out.append(self.literals(line) if in_fence is not None else self.text(line, note_rel_path))
        return "\n".join(out)


def _build_literal_re(private_paths: set[str], public_names: set[str]) -> re.Pattern[str] | None:
    """Match private paths, and their bare file names when no exported note shares the same name."""
    names = set(private_paths) | {Path(p).name for p in private_paths if Path(p).name not in public_names}
    if not names:
        return None
    alternatives = "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))
    # The lookbehind keeps web URLs that merely end in the same file name intact.
    return re.compile(rf"(?<![\w/.-])~?/?(?:[\w.-]+/)*(?:{alternatives})(?![\w-])", re.IGNORECASE)


def _demote_headings(markdown_body: str, *, base_shift: int = 1) -> str:
    lines = markdown_body.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].startswith("# "):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)

    out: list[str] = []
    in_fence: str | None = None
    for line in lines:
        if in_fence is not None:
            if fence_closes(line, in_fence):
                in_fence = None
        else:
            in_fence = fence_open(line)
            hashes = len(line) - len(line.lstrip("#"))
            if hashes and line[hashes:].startswith(" "):
                line = "#" * min(6, hashes + base_shift) + line[hashes:]
        out.append(line)
    return "\n".join(out)


def _split_table_row(raw_row: str) -> list[str]:
    s = raw_row.strip().removeprefix("|")
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _is_table_start(lines: list[str], i: int) -> bool:
    return "|" in lines[i] and i + 1 < len(lines) and _TABLE_RULE_RE.match(lines[i + 1]) is not None


def _read_table(lines: list[str], i: int) -> tuple[list[str], list[list[str]], int]:
    """Return (headers, rows, next_index); rows wider than the header widen the table so no cell is lost."""
    headers = _split_table_row(lines[i])
    i += 2
    rows: list[list[str]] = []
    while i < len(lines) and "|" in lines[i]:
        rows.append(_split_table_row(lines[i]))
        i += 1
    width = max(len(r) for r in [headers, *rows])
    return headers + [""] * (width - len(headers)), [r + [""] * (width - len(r)) for r in rows], i


def _read_fence(lines: list[str], i: int, marker: str) -> tuple[list[str], int]:
    code: list[str] = []
    i += 1
    while i < len(lines):
        if fence_closes(lines[i], marker):
            return code, i + 1
        code.append(lines[i])
        i += 1
    return code, i


def _read_paragraph(lines: list[str], i: int) -> tuple[list[str], int]:
    """Collect paragraph lines. Always consumes at least one line so rendering cannot stall."""
    para = [lines[i].strip()]
    i += 1
    while i < len(lines):
        cur = lines[i].strip()
        if (
            not cur
            or cur in _HRULES
            or cur.startswith(">")
            or fence_open(lines[i])
            or re.match(r"^#{1,6} ", lines[i])
            or _LIST_ITEM_RE.match(lines[i])
            or _is_table_start(lines, i)
        ):
            break
        para.append(cur)
        i += 1
    return para, i


def _inline_md_to_html(text: str) -> str:
    parts = re.split(r"(`+[^`]+`+)", text)
    rendered: list[str] = []
    for part in parts:
        if len(part) >= 2 and part.startswith("`") and part.endswith("`"):
            ticks = len(part) - len(part.lstrip("`"))
            inner = part[ticks:-ticks] if len(part) > 2 * ticks else ""
            rendered.append(f"<code>{html.escape(inner)}</code>")
            continue
        escaped = html.escape(part)
        escaped = re.sub(
            r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
            lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
            escaped,
        )
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
        escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", escaped)
        rendered.append(escaped)
    return "".join(rendered)


def markdown_to_google_doc_html(title: str, markdown_text: str) -> str:
    """Render GFM-style Markdown to clean semantic HTML."""
    lines = markdown_text.splitlines()
    body_out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped in _HRULES:
            body_out.append("<hr>")
            i += 1
            continue
        marker = fence_open(line)
        if marker:
            code_lines, i = _read_fence(lines, i, marker)
            body_out.append("<pre><code>" + "\n".join(html.escape(c) for c in code_lines) + "</code></pre>")
            continue
        if line.startswith("#"):
            hashes = len(line) - len(line.lstrip("#"))
            if 1 <= hashes <= 6 and line[hashes : hashes + 1] == " ":
                body_out.append(f"<h{hashes}>{_inline_md_to_html(line[hashes + 1 :].strip())}</h{hashes}>")
                i += 1
                continue
        if _is_table_start(lines, i):
            headers, rows, i = _read_table(lines, i)
            tbl = ["<table><thead><tr>"]
            tbl.extend(f"<th>{_inline_md_to_html(h)}</th>" for h in headers)
            tbl.append("</tr></thead><tbody>")
            for r in rows:
                tbl.append("<tr>" + "".join(f"<td>{_inline_md_to_html(c)}</td>" for c in r) + "</tr>")
            tbl.append("</tbody></table>")
            body_out.append("".join(tbl))
            continue
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(_inline_md_to_html(lines[i].strip().lstrip(">").strip()))
                i += 1
            body_out.append("<blockquote>" + "<br>".join(q_lines) + "</blockquote>")
            continue
        item = _LIST_ITEM_RE.match(line)
        if item:
            ordered = item.group(2)[0].isdigit()
            items: list[str] = []
            while item and item.group(2)[0].isdigit() == ordered:
                items.append(f"<li>{_inline_md_to_html(item.group(3).strip())}</li>")
                i += 1
                item = _LIST_ITEM_RE.match(lines[i]) if i < n else None
            tag = "ol" if ordered else "ul"
            body_out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        para_lines, i = _read_paragraph(lines, i)
        body_out.append("<p>" + " ".join(_inline_md_to_html(p) for p in para_lines) + "</p>")

    return (
        "<!DOCTYPE html>\n"
        f'<html><head><meta charset="utf-8"><title>{html.escape(title)}</title></head>\n'
        "<body>\n" + "\n".join(body_out) + "\n</body></html>\n"
    )


def _xml_esc(text: str) -> str:
    cleaned = _XML_ILLEGAL_RE.sub("", text)
    return html.escape(cleaned, quote=True)


def _docx_runs(text: str) -> str:
    """Render inline Markdown (`code` and **bold**) as OOXML `<w:r>` runs."""
    parts = re.split(r"(`+[^`]+`+|\*\*[^*]+\*\*)", text)
    runs: list[str] = []
    for part in parts:
        if not part:
            continue
        if len(part) >= 2 and part.startswith("`") and part.endswith("`"):
            ticks = len(part) - len(part.lstrip("`"))
            inner = part[ticks:-ticks] if len(part) > 2 * ticks else ""
            runs.append(
                '<w:r><w:rPr><w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>'
                '<w:sz w:val="19"/></w:rPr>'
                f'<w:t xml:space="preserve">{_xml_esc(inner)}</w:t></w:r>'
            )
        elif len(part) >= 4 and part.startswith("**") and part.endswith("**"):
            runs.append(f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{_xml_esc(part[2:-2])}</w:t></w:r>')
        else:
            # Flatten [label](https://...) so URL stays readable in plain text
            flat = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r"\1 (\2)", part)
            runs.append(f'<w:r><w:t xml:space="preserve">{_xml_esc(flat)}</w:t></w:r>')
    return "".join(runs) or '<w:r><w:t></w:t></w:r>'


def markdown_to_docx_bytes(title: str, markdown_text: str) -> bytes:
    """Build a deterministic, zero-dependency OOXML `.docx` archive optimized for Google Drive's native
    Google Docs importer (avoids the ~200 KB HTTP 500 limit of Drive's legacy HTML importer while preserving
    Document Outline headings, pipe tables, code blocks, and inline formatting)."""
    lines = markdown_text.splitlines()
    blocks: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped in _HRULES:
            blocks.append(
                '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CCCCCC"/></w:pBdr></w:pPr></w:p>'
            )
            i += 1
            continue

        # Fenced code block
        marker = fence_open(line)
        if marker:
            code_lines, i = _read_fence(lines, i, marker)
            for raw_code in code_lines:
                code_ln = _xml_esc(raw_code)
                blocks.append(
                    '<w:p><w:pPr><w:shd w:val="clear" w:color="auto" w:fill="F4F6F8"/>'
                    '<w:spacing w:before="0" w:after="20"/></w:pPr>'
                    '<w:r><w:rPr><w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>'
                    f'<w:sz w:val="18"/></w:rPr><w:t xml:space="preserve">{code_ln}</w:t></w:r></w:p>'
                )
            continue

        # Headings H1-H4 (populates Google Docs Document Outline)
        if line.startswith("#"):
            hashes = len(line) - len(line.lstrip("#"))
            if 1 <= hashes <= 6 and line[hashes : hashes + 1] == " ":
                lvl = min(4, hashes)
                h_txt = line[hashes + 1 :].strip()
                blocks.append(f'<w:p><w:pPr><w:pStyle w:val="Heading{lvl}"/></w:pPr>{_docx_runs(h_txt)}</w:p>')
                i += 1
                continue

        # Pipe table -> native OOXML <w:tbl>
        if _is_table_start(lines, i):
            headers, rows, i = _read_table(lines, i)
            tbl_xml = [
                '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
                '<w:tblBorders>'
                '<w:top w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '<w:left w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '<w:right w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
                '</w:tblBorders></w:tblPr>'
                "<w:tblGrid>" + "<w:gridCol/>" * len(headers) + "</w:tblGrid>"
            ]
            # Header row
            tbl_xml.append("<w:tr>")
            for h in headers:
                tbl_xml.append(
                    '<w:tc><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="EEF2F6"/></w:tcPr>'
                    f'<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{_xml_esc(h)}</w:t></w:r></w:p></w:tc>'
                )
            tbl_xml.append("</w:tr>")
            for r in rows:
                tbl_xml.append("<w:tr>")
                for c in r:
                    tbl_xml.append(f"<w:tc><w:p>{_docx_runs(c)}</w:p></w:tc>")
                tbl_xml.append("</w:tr>")
            tbl_xml.append("</w:tbl><w:p/>")
            blocks.append("".join(tbl_xml))
            continue

        # Blockquote
        if stripped.startswith(">"):
            while i < n and lines[i].strip().startswith(">"):
                q_txt = lines[i].strip().lstrip(">").strip()
                blocks.append(
                    '<w:p><w:pPr><w:ind w:left="480"/></w:pPr>' + _docx_runs(q_txt) + "</w:p>"
                )
                i += 1
            continue

        # Bullet / numbered list items
        if _LIST_ITEM_RE.match(line):
            while i < n and (m := _LIST_ITEM_RE.match(lines[i])):
                bullet = m.group(2)
                prefix = "• " if bullet in {"-", "*", "+"} else f"{bullet} "
                left = 360 + (len(m.group(1)) // 2) * 240
                blocks.append(
                    f'<w:p><w:pPr><w:ind w:left="{left}"/></w:pPr>'
                    f'<w:r><w:t xml:space="preserve">{_xml_esc(prefix)}</w:t></w:r>{_docx_runs(m.group(3).strip())}</w:p>'
                )
                i += 1
            continue

        # Regular paragraph
        para_lines, i = _read_paragraph(lines, i)
        blocks.append("<w:p>" + _docx_runs(" ".join(para_lines)) + "</w:p>")

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + "".join(blocks) + "</w:body></w:document>"
    )
    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:rPr><w:sz w:val="22"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="36"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="2"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="24"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="3"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="22"/></w:rPr>
  </w:style>
</w:styles>"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{_xml_esc(title)}</dc:title>"
        "</cp:coreProperties>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, payload in (
            ("[Content_Types].xml", content_types),
            ("_rels/.rels", root_rels),
            ("docProps/core.xml", core_xml),
            ("word/_rels/document.xml.rels", doc_rels),
            ("word/styles.xml", styles_xml),
            ("word/document.xml", document_xml),
        ):
            zi = zipfile.ZipInfo(arcname, date_time=_FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, payload.encode("utf-8"))
    return buf.getvalue()


def collect_reference_pdfs(cfg: InterlocutorConfig, private_ref_notes: list[NoteRecord]) -> tuple[list[Path], list[Path]]:
    """Split references/*.pdf into (exportable, withheld).

    A PDF is withheld when a non-exportable note in references/ shares its name or mentions it.
    """
    root = cfg.bundle_dir.resolve()
    refs_dir = root / "references"
    pdfs = [p for p in sorted(refs_dir.glob("*.pdf")) if not p.name.startswith(".")] if refs_dir.is_dir() else []
    if "references" in cfg.exclude_buckets:
        return [], pdfs
    stems = {Path(n.rel_path).stem.lower() for n in private_ref_notes}
    mentions = "\n".join(f"{n.body}\n{n.frontmatter}" for n in private_ref_notes).lower()
    public: list[Path] = []
    withheld: list[Path] = []
    for p in pdfs:
        name = p.name.lower()
        try:
            in_place = p.resolve().relative_to(root).parts[0] == "references"
        except ValueError:
            in_place = False
        hidden = not in_place or p.stem.lower() in stems or name in mentions or quote(name).lower() in mentions
        (withheld if hidden else public).append(p)
    return public, withheld


def compile_knowledge(cfg: InterlocutorConfig) -> CompilationResult:
    """Compile curated OKF buckets into deterministic Markdown, HTML, and OOXML `.docx` documents."""
    bundle_dir = cfg.bundle_dir.resolve()
    all_notes = load_notes(bundle_dir, include_local=True, include_invalid=True)

    excluded: list[ExcludedNote] = []
    redacted_paths: set[str] = set()
    private_notes: list[NoteRecord] = []
    private_ref_notes: list[NoteRecord] = []
    by_bucket: dict[str, list[NoteRecord]] = {b: [] for b in cfg.include_buckets}

    for note in all_notes:
        reason = should_exclude_note(note, cfg)
        if reason is not None:
            excluded.append(ExcludedNote(rel_path=note.rel_path, reason=reason))
            if not reason.startswith("unselected-bucket:") and reason != "root-file":
                redacted_paths.add(note.rel_path)
                if note.bucket == "references":
                    private_ref_notes.append(note)
            if note.bucket == "local" or reason.startswith(("visibility:", "excluded-tag:", "unreadable:")):
                private_notes.append(note)
            continue
        by_bucket[note.bucket].append(note)

    public_pdfs, withheld_pdfs = collect_reference_pdfs(cfg, private_ref_notes)
    withheld_rels = {f"references/{p.name}" for p in withheld_pdfs}
    private_paths = {n.rel_path for n in private_notes} | withheld_rels
    redactor = _Redactor(
        bundle_dir=bundle_dir,
        excluded_buckets=frozenset(cfg.exclude_buckets | MANDATORY_EXCLUDED_BUCKETS),
        excluded_paths=frozenset(redacted_paths | withheld_rels),
        private_stems=frozenset(str(Path(p).with_suffix("")).lower() for p in private_paths),
        literal_re=_build_literal_re(private_paths, {Path(n.rel_path).name for ns in by_bucket.values() for n in ns}),
    )

    documents: list[CompiledDocument] = []
    for bucket in cfg.include_buckets:
        bucket_notes = sorted(by_bucket.get(bucket, []), key=lambda n: n.rel_path)
        if not bucket_notes:
            continue
        # Titles and descriptions can mention private notes too, so they get the same treatment as bodies.
        bucket_notes = [
            dataclasses.replace(
                n, title=redactor.text(n.title, n.rel_path), description=redactor.text(n.description, n.rel_path)
            )
            for n in bucket_notes
        ]
        doc_stem, doc_title = bucket_doc_names(cfg, bucket)

        dates = sorted(
            d for n in bucket_notes for d in (n.updated, n.reviewed, n.created) if d and re.match(r"^\d{4}-\d{2}-\d{2}", d)
        )
        latest_date = dates[-1] if dates else "unspecified"

        md_sections: list[str] = [
            f"# {doc_title}",
            "",
            f"> Curated Open Knowledge Format (OKF v0.3) reference bundle for `{bucket}/`.",
            f"> Notes included: **{len(bucket_notes)}** · Latest note revision: **{latest_date}** · Quarantined `local/` and `private` notes excluded.",
            "",
            "## Contents",
            "",
        ]
        for n in bucket_notes:
            tag_str = f" `[tags: {', '.join(n.tags)}]`" if n.tags else ""
            desc_str = f" — {n.description}" if n.description else ""
            md_sections.append(f"- **{n.title}** (`{n.rel_path}`){desc_str}{tag_str}")

        total_words = 0
        for n in bucket_notes:
            sanitized_body = redactor.body(n.body, n.rel_path)
            shifted_body = _demote_headings(sanitized_body, base_shift=1)
            total_words += len(shifted_body.split())

            meta_bits = [f"Path: `{n.rel_path}`", f"Type: `{n.note_type}`", f"Status: `{n.status}`"]
            if n.tags:
                meta_bits.append(f"Tags: `{', '.join(n.tags)}`")
            if n.reviewed:
                meta_bits.append(f"Reviewed: `{n.reviewed}`")
            elif n.updated:
                meta_bits.append(f"Updated: `{n.updated}`")
            elif n.created:
                meta_bits.append(f"Created: `{n.created}`")

            md_sections.extend([
                "",
                "---",
                "",
                f"## {n.title}",
                "",
                f"*{' · '.join(meta_bits)}*",
                "",
            ])
            if n.description:
                md_sections.extend([f"> **Summary:** {n.description}", ""])
            md_sections.append(shifted_body)

        markdown_doc = "\n".join(md_sections).rstrip() + "\n"
        html_doc = markdown_to_google_doc_html(doc_title, markdown_doc)
        docx_bytes = markdown_to_docx_bytes(doc_title, markdown_doc)
        digest = hashlib.sha256(docx_bytes).hexdigest()

        documents.append(
            CompiledDocument(
                bucket=bucket,
                doc_stem=doc_stem,
                title=doc_title,
                note_count=len(bucket_notes),
                word_count=total_words,
                latest_date=latest_date,
                content_sha256=digest,
                markdown=markdown_doc,
                html_doc=html_doc,
                docx_bytes=docx_bytes,
                included_paths=tuple(n.rel_path for n in bucket_notes),
            )
        )

    return CompilationResult(
        documents=tuple(documents),
        excluded=tuple(sorted(excluded, key=lambda e: e.rel_path)),
        reference_pdfs=tuple(public_pdfs) if cfg.sync_reference_pdfs else (),
        withheld_pdfs=tuple(p.name for p in withheld_pdfs),
    )
