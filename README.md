# Interlocutor

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
  <img alt="Interlocutor. Many arms, one memory." src="docs/banner-light.svg">
</picture>

**One knowledge base, kept consistent by every AI agent you use.**

Claude Code, Codex, and Antigravity each keep their own memory, in their own place and their own format. What one agent works out on Monday, another works out again on Thursday. Ask them all to "write it down" and you get a scatter of notes with no shared structure, and no way to tell a checked fact from a guess.

Interlocutor gives them all the same instructions. Its [agent skill](skills/interlocutor/SKILL.md) tells each agent **where** knowledge belongs, **how** to write it, and to **look there first** before starting over. The knowledge is plain Markdown in a folder you own, in [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) (OKF v0.3), so it outlives any one vendor, model, or chat.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/carry-dark.svg">
  <img alt="One note over a month: Claude Code writes it on Monday, Codex finds it on Thursday, and Antigravity updates it a month later" src="docs/carry-light.svg">
</picture>

## What consistency gets you

- **Knowledge carries over.** Research done in one agent can be found by the next, and by you in any text editor.
- **Everything has one place.** Your setup goes in `systems/`, how-tos in `topics/`, evaluations in `research/`. Agents are told to update the existing note rather than add a second one.
- **You can see where a claim came from.** Each note names the tool and model that wrote it, with optional sources and the date it was last checked against reality.
- **You decide for each project.** In a new one, your agent [asks](#in-every-new-project) whether to look things up, write a project note, and record findings by itself.
- **Unverified work stays separate.** Drafts from local models go in `local/`. Search skips them by default, and curated notes may not link to them.
- **Agents read less.** One-sentence descriptions and ranked search let an agent open the one note it needs instead of loading the whole folder.
- **Mistakes get caught.** A skill can only instruct, so `interlocutor check` verifies: it flags missing fields, unattributed notes, broken links, and misnamed files.

Every note starts with a few lines about itself:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/note-dark.svg">
  <img alt="The first lines of a note: a title and description that search shows, tags, which tool and model wrote and changed it, when it was last checked, and its sources" src="docs/note-light.svg">
</picture>

## How it works

Ask in plain words. The agent searches, opens the note that fits, and can say where the answer comes from.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/ask-dark.svg">
  <img alt="Someone asks how to keep a tank lid shut. Codex runs interlocutor search, finds a note on it, and answers with the note's name and the date it was last checked" src="docs/ask-light.svg">
</picture>

| Piece | What it does |
| :--- | :--- |
| **Agent skills** (`skills/`) | Teach each agent the same filing, writing, and lookup rules. |
| **`interlocutor` CLI** | Searches, reads, captures, indexes, and validates. Python 3.11+ with no required dependencies. |
| **Your knowledge folder** | Plain Markdown, normally in a git repository, so every change has a history. |

Optionally, you can also [take it with you](#take-it-with-you): sync a privacy-filtered copy to Google Docs for the Gemini app and NotebookLM, or reach an agent on your own server from your phone.

## Requirements

- Linux or macOS with Python 3.11+. PyYAML is used if installed; otherwise a built-in parser handles flat frontmatter.
- `git`, for pulling the knowledge repository and `inbox --push`.
- `rclone` with a configured Google Drive remote, only on the machine that runs `sync-drive`.

## Install

```bash
git clone https://github.com/devberry-m/interlocutor.git
cd interlocutor
python3 -m venv .venv && .venv/bin/pip install .
mkdir -p ~/.local/bin
ln -s "$PWD/.venv/bin/interlocutor" "$PWD/.venv/bin/il" ~/.local/bin/
```

It also runs straight from a checkout, without installing: `bin/interlocutor`. `il` is a short alias.

## Teach your agents

Link the skill into the folders your agents read. Two links cover all three:

```bash
mkdir -p ~/.claude/skills ~/.agents/skills
ln -s "$PWD/skills/interlocutor" ~/.claude/skills/   # Claude Code
ln -s "$PWD/skills/interlocutor" ~/.agents/skills/   # Codex, Antigravity
```

Any other agent that supports `SKILL.md` skills can use the same folder. Then ask in plain words:

> *"Check the knowledge base for how we set up backups."*
>
> *"Write up what we just learned about the router and file it."*

The skill also tells agents to record lasting findings without being asked. For a stronger prompt, add the short rule in [`rules/knowledge-pointer.example.md`](rules/knowledge-pointer.example.md) to the instructions your agent loads in every session. Copy it and change `~/knowledge` and the folder descriptions to match your setup:

```bash
mkdir -p ~/.config/interlocutor
cp -n rules/knowledge-pointer.example.md ~/.config/interlocutor/knowledge-pointer.md
```

- **Claude Code:** add the line `@~/.config/interlocutor/knowledge-pointer.md` to `~/.claude/CLAUDE.md`.
- **Other agents:** paste the contents into the global instructions file your tool reads, such as `~/.codex/AGENTS.md` for Codex.

Agents leave notes they write unprompted uncommitted, so you can review them first. To have them pushed automatically, say so in your copy of the rule.

To add house rules, put an `AGENTS.md` in your knowledge folder. The skill tells agents to read it first and let it take precedence.

## Quick start

With a knowledge folder in place (see [the layout](#knowledge-base-layout)):

```bash
interlocutor init-config --bundle ~/knowledge
interlocutor doctor
interlocutor hello on    # agents ask in each new project how to use it

interlocutor search esp32 pinout
interlocutor read systems/example-board.md
interlocutor inbox "Order 2.54mm JST-XH headers" --title "Connector restock" --tags hardware --push

interlocutor index    # regenerate folder listings
interlocutor check    # validate every note
```

Settings live in `~/.config/interlocutor/config.toml`; [`config.example.toml`](config.example.toml) documents each one. `INTERLOCUTOR_CONFIG`, `INTERLOCUTOR_BUNDLE_DIR`, and `INTERLOCUTOR_DRIVE_REMOTE` override it.

## In every new project

With `interlocutor hello on`, the first chat you start in a project asks which of these you want there. It works in Claude Code, Codex, and Antigravity.

- **Look things up:** check the knowledge base before working something out from scratch.
- **Project note:** write a page about the project in `projects/`, or use the one it already has.
- **Automatic notes:** record findings and research without asking each time.

Pick any number of them, say "not now" to be asked again in the next chat, or decline for good. Your answer covers the whole repository with its subfolders and worktrees, and every later chat there starts with it, in all three tools. A no counts as well: agents then leave the knowledge base alone in that project unless you ask.

To change an answer, tell your agent, or run `interlocutor connect` in the project:

```bash
interlocutor connect                # show what applies here
interlocutor connect --no-record    # no more automatic notes
```

Answers are kept in `~/.config/interlocutor/projects.json`. Nothing is added to the project itself, which may be public.

`interlocutor hello on` adds one hook to the settings of each of these tools you have installed, and `interlocutor hello off` takes it out. Codex asks you to approve the hook once, under `/hooks`. Scripted runs such as `claude -p` are never asked.

## Knowledge base layout

```text
knowledge/
├── index.md        # frontmatter must contain okf_version: "0.3"
├── systems/        # your own setup: machines, services, configuration
├── topics/         # how things work: recipes, techniques, gotchas
├── research/       # comparisons, evaluations, benchmarks
├── projects/       # project maps, decisions, constraints
├── human/          # short plain-English guides for people
├── references/     # saved source material
├── inbox/          # quick captures, to be filed later
└── local/          # unverified drafts from local models
```

```markdown
---
type: system
title: "Bench power supply"
description: "Settings and limits for the bench supply."
tags: [hardware]
created: "2026-01-31"
author: codex/<model-slug>
---
# Bench power supply
...
```

`interlocutor index` generates each folder's `index.md`. `interlocutor check` validates the bundle. It is deliberately stricter than the OKF specification: it also requires a title, description, and kebab-case filenames, and it forbids links from curated notes into `local/`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/check-dark.svg">
  <img alt="The output of interlocutor check: a broken link, a missing author, and a curated note that links to a draft, each with its file" src="docs/check-light.svg">
</picture>

## Together with Hivekeeper

Interlocutor is designed to work in tandem with [Hivekeeper](https://github.com/devberry-m/hivekeeper), which gives you and your agents shared tickets, handoffs, and a live board. This is optional, and each works fully without the other.

- **Interlocutor holds what was learned:** how your machines are set up, fixes worth remembering, and how options compared, kept in one place for every project.
- **Hivekeeper holds the work:** what needs doing, who is on it, and where it stands, kept in each project.

Neither needs any setup for the other. With both, an agent can pick up a ticket there and look up what is already known here. The skill tells agents not to record what a ticket already says, so the two don't repeat each other. Both keep plain Markdown in the same open format, and in a new project their questions come together.

## Take it with you

Both options are extras; the knowledge base works fully without them. Neither needs a pay-per-token API key.

- **Google Docs sync.** `interlocutor sync-drive` filters out private notes, compiles the rest into one document per folder, and updates native Google Docs in place through [`rclone`](https://rclone.org/). File IDs never change, so a Gemini app Skill or NotebookLM notebook that references them stays current.
- **A remote agent on your own server.** `deploy/provision-jail.sh` creates an unprivileged Linux account whose deploy key reaches only the knowledge repository. Run a remote-controlled agent there with the same skill, and it can search, read, and file notes from anywhere.

### What a sync uploads

`sync-drive` uploads your notes to Google. Run `interlocutor compile --json --dry-run` first and read the list.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/sync-dark.svg">
  <img alt="Five folders become one Google document each. Notes tagged private and everything in local stay behind" src="docs/sync-light.svg">
</picture>

By default the five folders `systems/`, `topics/`, `research/`, `projects/`, and `human/` are exported, plus the PDFs in `references/`.

**Always withheld**, whatever the config says:

- everything in `local/`;
- notes tagged `private`, marked `private: true`, or with any `visibility:` other than `normal` or `public`;
- notes that cannot be parsed, and symlinks that lead into another folder or out of the bundle.

`inbox/` and the tags `secret` and `local-only` are also withheld by default. In exported notes, links to withheld notes and mentions of private file names become `(private note omitted)`.

If exported content later becomes private, the next sync withdraws it. A document with nothing left to export is overwritten with a placeholder, and PDFs that Interlocutor uploaded are deleted from the Drive folder.

**Limits to know about:**

- Filtering works on whole notes. It cannot recognise a secret written inside an ordinary note, and a link's visible text is kept.
- **PDFs in `references/` are uploaded unless a withheld note there shares the PDF's name or mentions it.** Set `sync_reference_pdfs = false` to upload none.
- Google Docs keeps version history and Drive keeps a trash folder, so withdrawn content can remain there until you remove it.
- `search` and `read` are local tools and do return private notes. A remote agent with a full checkout can read all of it, including `local/`, and what it reads goes to its model provider.

### Google Docs and Gemini setup

1. Create an `rclone` Google Drive remote and set `drive.remote_dir` in the config (for example `gdrive:Interlocutor`).
2. Run `interlocutor sync-drive`. Unchanged documents are skipped on later runs.
3. Add `skills/interlocutor-gemini-app/SKILL.md` as a Skill in the Gemini app and attach the generated documents, or add them to a NotebookLM notebook. Edit the skill's description to name your own subject areas.
4. To sync every 15 minutes, install the systemd user timer. The instructions are at the top of [`deploy/interlocutor-drive-sync.service`](deploy/interlocutor-drive-sync.service).

### Remote agent setup

```bash
sudo deploy/provision-jail.sh --user interlocutor --repo-url git@git.example.com:owner/knowledge.git
```

The first run prints a deploy key and the clone fails until you register it. Register it on the knowledge repository only (with write access if you want `inbox --push`), then run the command again. After that, install Interlocutor and your agent CLI in the new account and add `skills/interlocutor/SKILL.md` to the agent's skills. The account has no `sudo` or Docker access, but it is an ordinary Linux user, not a container: it can read world-readable files and use the network.

## Development

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)

<sub>Naming inspired by Adrian Tchaikovsky's *Children of Time* series.</sub>
