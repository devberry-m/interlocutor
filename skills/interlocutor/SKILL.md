---
name: interlocutor
description: >-
  Search, read, write, file, update, validate, and sync the user's OKF v0.3 knowledge base using the
  `interlocutor` CLI (and `il` alias). Activate whenever the user mentions the "knowledge base", "OKF",
  "Interlocutor", or "field notes"; asks to record, document, file, or look up research, decisions, system
  setup, or how-to knowledge; wants a quick note dropped into `inbox/`; or is syncing compiled knowledge documents to Google Drive / Gemini Skills.
  Also activate without being asked, before wrapping up any task that produced durable knowledge
  (a root cause, gotcha, workaround, verified spec, setup change, evaluation result, or decision and its
  reason), to record it in the knowledge base.
---

# Interlocutor — Anywhere OKF v0.3 Knowledge Bridge

Use `interlocutor` (or its short alias `il`) to search, inspect, file, validate, and sync the user's Open Knowledge Format (OKF v0.3) knowledge base. Every agent, whatever its vendor, follows the same rules below so the knowledge base stays consistent.

`interlocutor doctor` prints the bundle's location. If the bundle has its own `AGENTS.md`, read it before writing: its rules take precedence over this skill.

**The user decides for each project** whether agents look things up, whether they record findings, and which note is the project's own. A chat may start with their choice, and `interlocutor connect` prints it at any time. It takes precedence over the rules below. When they want it changed, run `interlocutor connect` in the project with `--lookup`, `--no-lookup`, `--record`, `--no-record`, or `--note projects/<name>.md`.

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

## 2. Documenting Proactively (No Prompt Needed)

Recording what you learned is part of finishing the task. Do not wait to be asked, and do not ask permission to write a routine note. Write it once the finding is confirmed, or at the latest before your final reply.

* **Record** what a future session would otherwise have to rediscover: hard-won root causes, gotchas, and workarounds; verified specs, measurements, and benchmarks; changes to a machine, service, device, or tool setup; evaluation outcomes; decisions and their reasons; corrections to notes that proved wrong or stale.
* **Write nothing unprompted** in a project where the user chose not to have automatic notes.
* **Skip** anything routine, relevant only to this conversation, or already recorded in the project's own code, docs, tickets, or git history. Most small tasks produce no note, and that is fine.
* **State only what you verified**, and label anything inferred or untested as such.
* **Never record** credentials, personal data the user has not asked you to save, or content from private or restricted workspaces.
* **Leave unprompted notes uncommitted**, and do not pass `--push`, unless the user asks for it or has standing instructions to push.
* **Tell the user** in one line which note you added or changed, so they can correct or remove it.

File the note as described in section 3, or use `inbox/` (section 4) if its place is not clear. If the user says not to document something, or the environment is read-only, respect that.

## 3. Filing Lasting Knowledge

Search first. **Update the existing note on a subject instead of creating a second one.** Otherwise create the file in the folder that fits, and do not invent new top-level folders:

| Folder | `type` | What belongs there |
| :--- | :--- | :--- |
| `systems/` | `system` | The user's own setup: machines, services, hardware, configuration. |
| `topics/` | `topic` | How things work: reusable recipes, techniques, tool gotchas. |
| `research/` | `research` | Investigations: comparisons, evaluations, benchmarks, distilled reading. |
| `projects/` | `project` | Project maps, status, decisions, and constraints. |
| `human/` | `human` | Short plain-English guides for a person. Create these only when asked. |
| `references/` | `reference` | Saved primary sources. Never edit a saved original. |
| `inbox/` | `inbox` | Quick captures, or anything you are unsure where to file. |
| `local/` | `draft` | Unverified drafts. Locally hosted models write **only** here, until someone reviews and moves the note. |

Name files in `lowercase-kebab-case.md` and start each with flat YAML frontmatter:

```markdown
---
type: topic
title: "Short human-readable title"
description: "One sentence saying what this note covers, so a searcher knows whether to open it."
tags: [networking, linux]
created: "2026-01-31"
author: claude-code/claude-opus-5-6
---
# Short human-readable title

Body with [relative links](../systems/example.md).
```

* `type`, `title`, `description`, and `author` are required. Quote dates, and any string containing `: ` or ` #`.
* `author` is `<tool>/<model-slug>` for an agent or `human` for a person. Set it once. On later edits set `updated` and `updated_by` together instead.
* Set `reviewed: "YYYY-MM-DD"` only when the content was checked against reality or a primary source. List sources under `sources`.
* Tag anything sensitive `private` so it is never exported. Never write passwords, tokens, or keys into a note.
* Use relative links, not `[[wikilinks]]` or paths starting with `/`. Curated notes must not link into `local/`.

After any edit, run `interlocutor index` and then `interlocutor check`, and fix every error it reports.

## 4. Capturing Quick Notes to `inbox/` (Two-Way Field Capture)

When the user asks to jot down a note, finding, or link, or when a finding of your own has no obvious home yet:

```bash
# Creates `inbox/YYYY-MM-DD-<slug>.md` and updates `inbox/index.md`
# Add `--push` to commit and push it, when the user wants that
interlocutor inbox "Check 3.3V regulator clearance on rev-B enclosure before ordering headers." \
  --title "Rev-B Enclosure Header Clearance" \
  --tags hardware,esp32 \
  --author "<tool>/<model-slug>"
```

* Always pass `--author "<tool>/<model-slug>"` (e.g. `antigravity/gemini-4-carbon`, `claude-code/claude-fable-5-2`) when an AI agent writes the note, or `human` when transcribing verbatim user text.

## 5. Compiling & Syncing Sanitized Bundles to Google Docs (Gemini App / NotebookLM)

`interlocutor` compiles curated OKF buckets into clean native Google Docs updated **in-place** (preserving Google Drive File IDs so Gemini App Skills and Gemini Notebooks stay synced in real time):

```bash
# Dry-run compilation & privacy audit (shows included notes vs excluded `local/` and `private` notes)
interlocutor compile --dry-run

# Pull latest git changes (if clean), verify `okf check`, and update changed buckets in Google Drive
interlocutor sync-drive
```

* **Private notes stay readable locally:** `interlocutor search` and `interlocutor read` DO return `private` notes. Do not copy their content into other notes, commits, or external services.
* **Privacy invariants:** `local/` and any note tagged `private` (`tags: [private]` or `visibility: private`) are mechanically stripped from compiled documents, and relative links targeting private notes are automatically redacted.

## 6. Health & Validation

```bash
# Validate OKF v0.3 frontmatter, links, and regenerate folder `index.md` listings
interlocutor index
interlocutor check

# Full end-to-end diagnostic (config, git remote, OKF check, privacy filter counts, Drive File IDs)
interlocutor doctor
```
