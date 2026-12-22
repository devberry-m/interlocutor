# Changelog

## v0.2

- `interlocutor hello on` has Claude Code, Codex and Antigravity ask in each new project how to use the knowledge
  base there: look things up, write a project note, and record findings and research automatically.
- `interlocutor connect` shows or changes the answer for the current project. Later chats start with it, and agents
  follow it before any general rule, so a project can also be left out.
- The README describes how Interlocutor and Hivekeeper work in tandem.
- The agent skill now tells agents to record lasting findings without being asked, and to leave those notes
  uncommitted for review.
- The Gemini app skill offers a ready-to-paste note when something worth keeping comes up.
- Added `rules/knowledge-pointer.example.md`, an optional rule for agents to load in every session.

## v0.1

First public release: OKF bundle search, read, inbox capture, validation and indexing; privacy-filtered
compilation; in-place Google Docs sync through `rclone`; and a helper for provisioning an isolated
remote-agent account.
