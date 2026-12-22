#!/usr/bin/env bash
# Provision an isolated, unprivileged Linux account for a remote-controlled AI agent.
#
#   sudo ./provision-jail.sh --user interlocutor --repo-url git@git.example.com:owner/knowledge.git
#
# The first run prints a public key. Register it as a deploy key on the knowledge repository ONLY,
# then run the same command again to clone. Installing `interlocutor` and an agent CLI in the
# account is left to you (see README.md).
set -euo pipefail

JAIL_USER="interlocutor"
REPO_URL=""

usage() { echo "Usage: sudo $0 [--user interlocutor] [--repo-url <ssh-git-url>]"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --user) JAIL_USER="${2:?--user needs a value}"; shift 2 ;;
    --repo-url) REPO_URL="${2:?--repo-url needs a value}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ ! "$JAIL_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo "error: invalid user name: $JAIL_USER" >&2
  exit 2
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "error: provision-jail.sh must run as root (or via sudo)" >&2
  exit 1
fi

if ! id -u "$JAIL_USER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$JAIL_USER"
fi

# Never turn an existing privileged account into the "jail".
if [[ "$(id -u "$JAIL_USER")" -eq 0 ]]; then
  echo "error: refusing to use a root account" >&2
  exit 1
fi
for group in $(id -nG "$JAIL_USER"); do
  case "$group" in
    root|sudo|wheel|admin|docker|lxd|incus-admin|libvirt|disk)
      echo "error: $JAIL_USER is in privileged group '$group'; choose a dedicated account" >&2
      exit 1 ;;
  esac
done

JAIL_HOME="$(getent passwd "$JAIL_USER" | cut -d: -f6)"
chmod 750 "$JAIL_HOME"
loginctl enable-linger "$JAIL_USER"

# shellcheck disable=SC2016  # expanded by the jailed user's shell, not here
runuser -l "$JAIL_USER" -s /bin/bash -c '
  set -euo pipefail
  mkdir -p ~/.ssh ~/.local/bin ~/.config/interlocutor
  chmod 700 ~/.ssh ~/.config/interlocutor
  if [[ ! -f ~/.ssh/id_ed25519_knowledge ]]; then
    ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519_knowledge -C "interlocutor-knowledge-deploy"
  fi
'

echo "=== Deploy key (register on the knowledge repository only) ==="
cat "$JAIL_HOME/.ssh/id_ed25519_knowledge.pub"

if [[ -n "$REPO_URL" && ! -d "$JAIL_HOME/knowledge/.git" ]]; then
  # core.sshCommand is stored in the clone, so later pulls and pushes use the same key.
  SSH_CMD='ssh -i ~/.ssh/id_ed25519_knowledge -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new'
  if ! runuser -l "$JAIL_USER" -s /bin/bash -c \
    "git clone -c core.sshCommand=$(printf '%q' "$SSH_CMD") -- $(printf '%q' "$REPO_URL") ~/knowledge"; then
    echo "Clone failed. If the key above is not registered yet, register it and run this command again." >&2
    exit 1
  fi
fi
