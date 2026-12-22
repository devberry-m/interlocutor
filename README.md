# Interlocutor

**Interlocutor** connects a local Markdown knowledge base to the AI assistants you already use on your phone, in a browser, or on another machine. It is a zero-dependency Python 3.11+ command-line tool, named after the memory-translation bridge in Adrian Tchaikovsky's *Children of Ruin*.

Your notes stay in a folder (normally a git repository) in [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) (OKF v0.3): Markdown files with a little YAML at the top. Interlocutor gives assistants two ways to reach them, neither of which needs a pay-per-token API key:

1. **Google Docs sync.** `interlocutor sync-drive` filters out private notes, compiles the rest into one document per folder, and updates native Google Docs in place through [`rclone`](https://rclone.org/). File IDs never change, so a Gemini app Skill or NotebookLM notebook that references them stays current.
2. **A remote agent on your own server.** `deploy/provision-jail.sh` creates an unprivileged Linux account whose deploy key reaches only the knowledge repository. Run a remote-controlled agent CLI there (such as Claude Code or Antigravity) with `skills/interlocutor/SKILL.md`, and it can search, read, and capture notes.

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

## Quick start

```bash
interlocutor init-config --bundle ~/knowledge --remote gdrive:Interlocutor
interlocutor doctor

interlocutor search esp32 pinout
interlocutor read systems/example-board.md
interlocutor inbox "Order 2.54mm JST-XH headers" --title "Connector restock" --tags hardware --push

interlocutor compile --dry-run   # what would be exported?
interlocutor sync-drive          # export it
```

Settings live in `~/.config/interlocutor/config.toml`; [`config.example.toml`](config.example.toml) documents each one. `INTERLOCUTOR_CONFIG`, `INTERLOCUTOR_BUNDLE_DIR`, and `INTERLOCUTOR_DRIVE_REMOTE` override it.

## Knowledge base layout

```text
knowledge/
├── index.md        # frontmatter must contain okf_version: "0.3"
├── human/  systems/  topics/  research/  projects/    # exported by default
├── references/     # source material; only its PDFs are exported
├── inbox/          # quick captures, never exported by default
└── local/          # unverified drafts from local models, never exported
```

```markdown
---
type: system
title: "Bench power supply"
description: "Settings and limits for the bench supply."
tags: [hardware]
author: human
---
# Bench power supply
...
```

`interlocutor index` generates each folder's `index.md`. `interlocutor check` validates the bundle. It is deliberately stricter than the OKF specification: it also requires a title, description, and kebab-case filenames, and it forbids links from curated notes into `local/`.

## What leaves your machine

`sync-drive` uploads your notes to Google. Run `interlocutor compile --json --dry-run` first and read the list.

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

## Google Docs and Gemini setup

1. Create an `rclone` Google Drive remote and set `drive.remote_dir`.
2. Run `interlocutor sync-drive`. Unchanged documents are skipped on later runs.
3. Add `skills/interlocutor-gemini-app/SKILL.md` as a Skill in the Gemini app and attach the generated documents, or add them to a NotebookLM notebook. Edit the skill's description to name your own subject areas.
4. To sync every 15 minutes, install the systemd user timer. The instructions are at the top of [`deploy/interlocutor-drive-sync.service`](deploy/interlocutor-drive-sync.service).

## Remote agent setup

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
