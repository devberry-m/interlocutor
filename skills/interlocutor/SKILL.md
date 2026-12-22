---
name: interlocutor
description: >-
  Query, search, read, capture quick inbox notes, validate, and sync the user's OKF v0.3 knowledge base
  using the `interlocutor` CLI (and `il` alias). Activate whenever the user mentions the "knowledge base",
  "OKF", "Interlocutor", "field notes", checking documented hardware/setup/system specs, dropping
  a quick note into `inbox/`, or syncing compiled knowledge documents to Google Drive / Gemini Skills.
---

# Interlocutor — Anywhere OKF v0.3 Knowledge Bridge

Use `interlocutor` (or its short alias `il`) to search, inspect, capture `inbox/` notes, validate, and sync the user's Open Knowledge Format (OKF v0.3) knowledge base.

## 1. Searching & Reading Knowledge (`knowledge base` / `OKF`)

Start with progressive disclosure—search ranked frontmatter/snippets first rather than dumping the entire repository into context:

```bash
# Ranked search across titles, tags, paths, descriptions, and bodies (`local/` excluded by default)
interlocutor search <keywords...>
interlocutor search esp32 pinout --type system
interlocutor search --tag networking --json

# Safely read a specific note (blocks path traversal and quarantined `local/` drafts by default)
interlocutor read systems/<note-name>.md
```

* **Quarantine rule:** Never cite notes inside `local/` as verified fact (`interlocutor search` and `interlocutor read` mechanically exclude `local/` unless `--include-local` is explicitly passed for human-requested review).

## 2. Capturing Quick Notes to `inbox/` (Two-Way Field Capture)

When the user asks to jot down, save, or drop a quick note/finding/link into the knowledge base while away or mid-task:

```bash
# Creates `inbox/YYYY-MM-DD-<slug>.md`, updates `inbox/index.md`, and optionally commits & pushes to git
interlocutor inbox "Check 3.3V regulator clearance on rev-B enclosure before ordering headers." \
  --title "Rev-B Enclosure Header Clearance" \
  --tags hardware,esp32 \
  --author "<tool>/<model-slug>" \
  --push
```

* Always pass `--author "<tool>/<model-slug>"` (e.g. `antigravity/gemini-4-carbon`, `claude-code/claude-fable-5-2`) when an AI agent writes the note, or `human` when transcribing verbatim user text.

## 3. Compiling & Syncing Sanitized Bundles to Google Docs (Gemini App / NotebookLM)

`interlocutor` compiles curated OKF buckets into clean native Google Docs updated **in-place** (preserving Google Drive File IDs so Gemini App Skills and Gemini Notebooks stay synced in real time):

```bash
# Dry-run compilation & privacy audit (shows included notes vs excluded `local/` and `private` notes)
interlocutor compile --dry-run

# Pull latest git changes (if clean), verify `okf check`, and update changed buckets in Google Drive
interlocutor sync-drive
```

* **Private notes stay readable locally:** `interlocutor search` and `interlocutor read` DO return `private` notes. Do not copy their content into other notes, commits, or external services.
* **Privacy invariants:** `local/` and any note tagged `private` (`tags: [private]` or `visibility: private`) are mechanically stripped from compiled documents, and relative links targeting private notes are automatically redacted.

## 4. Health & Validation

```bash
# Validate OKF v0.3 frontmatter, links, and regenerate folder `index.md` listings
interlocutor index
interlocutor check

# Full end-to-end diagnostic (config, git remote, OKF check, privacy filter counts, Drive File IDs)
interlocutor doctor
```
