"""Open-source public-hygiene audit ensuring zero hardcoded private IPs, tailnet domains, or personal paths."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Generic structural patterns that catch machine-specific leaks without embedding personal strings in the test itself:
FORBIDDEN_PATTERNS = (
    # Tailscale MagicDNS domains
    (re.compile(r"\b[a-z0-9-]+\.ts\.net\b", re.IGNORECASE), "Tailscale .ts.net domain"),
    # Tailscale / CGNAT RFC 6598 IPv4 literals
    (re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"), "CGNAT/Tailscale 100.64/10 IP"),
    # RFC1918 LAN literals hardcoded in code/docs
    (re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"), "Hardcoded 192.168.x.x LAN IP"),
    # Hardcoded `/home/<username>` paths (except generic `/home/<user>` or `$JAIL_USER` templates)
    (re.compile(r"/home/(?!\$|<|user\b|example\b)[a-z0-9_-]{3,}"), "Hardcoded /home/<username> path"),
    (re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"), "Hardcoded 10.x.x.x LAN IP"),
    # Email addresses (except example.* and git@ SSH URLs)
    (re.compile(r"\b(?!git@)[\w.+-]+@(?!example\.|[\w.-]*\.example\b)[\w-]+\.[a-z]{2,}\b", re.IGNORECASE), "Email address"),
    # Private SSH keys or API token literals
    (re.compile(r"BEGIN (?:OPENSSH|RSA|EC) PRIVATE KEY"), "Embedded private key"),
)


class TestPublicHygiene(unittest.TestCase):
    def test_tracked_files_contain_no_machine_specific_identifiers(self) -> None:
        violations: list[str] = []
        for path in sorted(REPO_ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(REPO_ROOT).parts
            if any(p.startswith(".") or p == "__pycache__" or p.endswith(".egg-info") for p in rel_parts):
                continue
            if path.name == "config.local.toml":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern, label in FORBIDDEN_PATTERNS:
                for match in pattern.finditer(text):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: {label} ({match.group(0)!r})")
        self.assertEqual(violations, [], "Public-hygiene violations found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
