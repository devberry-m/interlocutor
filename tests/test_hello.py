"""Unit tests for the greeting in new chats, and for the answers kept for each project."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from interlocutor.config import load_config
from interlocutor.hello import TOOLS, answer, greeting, is_on, is_scripted_command, turn
from interlocutor.projects import choices_for, project_folder, projects_file
from test_okf_and_inbox import make_sample_bundle

CLI = Path(__file__).resolve().parents[1] / "bin" / "interlocutor"
NOTE = '---\ntype: project\ntitle: "Weather station"\ndescription: "Map of the project."\nauthor: human\n---\n# Weather station\n'


def git(folder: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    return subprocess.run(["git", "-C", str(folder), *identity, *args], text=True, capture_output=True, check=True).stdout


class TestHello(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "home"
        self.bundle = self.home / "knowledge"
        make_sample_bundle(self.bundle)
        (self.bundle / "projects").mkdir()
        (self.bundle / "projects" / "weather-station.md").write_text(NOTE, encoding="utf-8")
        self.project = self.home / "code" / "weather-station"
        (self.project / "src").mkdir(parents=True)
        git(self.project, "init", "-q")
        # Only these two tools are installed, and nothing of the real home folder or session gets in.
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name in ("claude", "agy"):
            (self.bin / name).write_text("#!/bin/sh\n", encoding="utf-8")
            (self.bin / name).chmod(0o755)
        for name in ("git", "ps"):
            (self.bin / name).symlink_to(shutil.which(name) or name)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin)}
        patched = mock.patch.dict(os.environ, self.env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def cli(self, *args: str, cwd: Path | None = None, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args], cwd=cwd or self.project, input=stdin, text=True, capture_output=True, check=False
        )

    def heard(self, tool: str, **event: object) -> str:
        """What a tool's model hears when a chat starts, sent through the real hook command."""
        res = self.cli("hello", "--agent", tool, cwd=self.home, stdin=json.dumps(event))
        self.assertEqual(res.returncode, 0, res.stderr)
        reply = json.loads(res.stdout)
        if tool == "antigravity":
            return reply["injectSteps"][0]["systemMessage"]["systemMessage"] if reply else ""
        return reply["hookSpecificOutput"]["additionalContext"] if reply else ""

    def test_a_new_project_is_asked_until_it_has_an_answer(self) -> None:
        asked = greeting(self.project / "src", self.bundle)
        self.assertIn(f"The project in {self.project} isn't connected", asked)
        for part in ("1. Look things up", "2. Project note", "3. Automatic notes", "not now", "interlocutor connect --never"):
            self.assertIn(part, asked)

        res = self.cli("connect", "--lookup", "--record", "--note", str(self.bundle / "projects" / "weather-station.md"), cwd=self.project / "src")
        self.assertEqual(res.returncode, 0, res.stderr)
        git(self.project, "commit", "-q", "--allow-empty", "-m", "Start")
        git(self.project, "worktree", "add", "-q", str(self.home / "elsewhere"))
        for tool, folder in (("claude-code", self.project), ("codex", self.project / "src"), ("antigravity", self.home / "elsewhere")):
            with self.subTest(tool=tool):
                heard = self.heard(tool, **({"workspacePaths": [str(folder)]} if tool == "antigravity" else {"cwd": str(folder)}))
                self.assertEqual(heard, res.stdout.rstrip("\n"))
                self.assertRegex(heard, r"(?s)Look things up there: yes.*Project note: projects/weather-station\.md\. Read it.*automatically: yes")
        self.assertEqual(git(self.project, "status", "--porcelain"), "", "nothing may be written to the project")

    def test_a_no_is_passed_on_and_never_asked_again(self) -> None:
        self.assertEqual(self.cli("connect", "--never").returncode, 0)
        heard = self.heard("claude-code", cwd=str(self.project), source="startup")
        self.assertRegex(heard, r"(?s)Look things up there: no, only when the user asks.*automatically: no\. Add or change nothing")
        self.assertNotIn("Project note", heard)
        # A repository inside another folder has an answer of its own.
        inner = self.project / "inner"
        inner.mkdir()
        git(inner, "init", "-q")
        self.assertIn("isn't connected", greeting(inner, self.bundle))

    def test_connect_changes_only_what_is_passed(self) -> None:
        self.assertIn("Nothing is chosen yet", self.cli("connect").stdout)
        self.cli("connect", "--lookup", "--note", "projects/weather-station.md")
        self.cli("connect", "--record", "--no-lookup")
        choices = choices_for(self.project)
        self.assertEqual((choices.lookup, choices.record, choices.note), (False, True, "projects/weather-station.md"))
        self.assertEqual(stat.S_IMODE(projects_file().stat().st_mode), 0o600)
        # A note that is gone is no longer mentioned.
        (self.bundle / "projects" / "weather-station.md").unlink()
        self.assertNotIn("weather-station.md", self.cli("connect").stdout)

    def test_connect_refuses_what_makes_no_sense(self) -> None:
        for args, cwd in (
            (["--note", "projects/missing.md"], self.project),
            (["--note", "local/unverified-draft.md"], self.project),
            (["--note", "../code/weather-station/README.md"], self.project),
            (["--never", "--lookup"], self.project),
            (["--lookup"], self.bundle / "topics"),
        ):
            with self.subTest(args=args):
                res = self.cli("connect", *args, cwd=cwd)
                self.assertEqual((res.returncode, res.stdout), (1, ""))
                self.assertTrue(res.stderr.startswith("error: "), res.stderr)
        self.assertFalse(projects_file().exists())

    def test_answers_given_at_the_same_moment_are_all_kept(self) -> None:
        folders = [self.home / "code" / f"project-{n}" for n in range(8)]
        for folder in folders:
            folder.mkdir()
        running = [subprocess.Popen([sys.executable, str(CLI), "connect", "--lookup"], cwd=f, stdout=subprocess.DEVNULL) for f in folders]
        self.assertEqual([process.wait() for process in running], [0] * 8)
        self.assertTrue(all(choices_for(folder) for folder in folders))

    def test_only_a_person_in_a_new_chat_is_asked(self) -> None:
        def asks(scripted: bool = False, **event: str) -> bool:
            with mock.patch("interlocutor.hello.is_scripted", return_value=scripted):
                return answer("codex", json.dumps({"cwd": str(self.project), **event}).encode(), load_config) != "{}"

        for event in ({}, {"source": "startup"}, {"source": "clear"}, {"conversationId": "a", "rootConversationId": "a"}):
            self.assertTrue(asks(**event), event)
        for event in ({"source": "compact"}, {"source": "resume"}, {"conversationId": "b", "rootConversationId": "a"}):
            self.assertFalse(asks(**event), event)
        self.assertFalse(asks(scripted=True))
        # An answer is no question, so it reaches these as well.
        self.cli("connect", "--no-record")
        self.assertTrue(asks(source="compact") and asks(scripted=True))

    def test_scripted_runs_are_told_apart_from_chats(self) -> None:
        for command in ("codex exec Say hi", "/usr/bin/codex -m x exec hi", "codex review", "agy -p hi", "agy --model x --print hi", "agy --prompt=hi"):
            self.assertTrue(is_scripted_command(command), command)
        for command in ("codex", "codex fix the executor", "codex app-server --listen unix://", "agy", "agy --prompt-interactive Work", "sh -c codex"):
            self.assertFalse(is_scripted_command(command), command)

    def test_a_hook_that_cannot_answer_says_nothing(self) -> None:
        here = json.dumps({"cwd": str(self.project)})
        self.cli("connect", "--lookup")
        self.assertNotEqual(self.cli("hello", "--agent", "codex", stdin=here).stdout, "{}\n")
        config = self.home / ".config" / "interlocutor" / "config.toml"
        config.write_text("[knowledge\n", encoding="utf-8")
        cases = [("codex", here), ("codex", "not json"), ("codex", "[]"), ("codex", "{}"), ("other", here)]
        for tool, stdin in cases:
            res = self.cli("hello", "--agent", tool, stdin=stdin)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "{}\n", ""), (tool, stdin))
        config.unlink()
        projects_file().write_text("{ broken", encoding="utf-8")
        self.assertEqual(self.cli("hello", "--agent", "codex", stdin=here).stdout, "{}\n")
        self.assertEqual(self.cli("connect", "--record").returncode, 1)
        self.assertEqual(projects_file().read_text(encoding="utf-8"), "{ broken")

    def test_folders_that_are_no_project_are_left_out(self) -> None:
        for folder in (self.home, Path(tempfile.gettempdir()), Path("/"), self.bundle, self.bundle / "topics"):
            self.assertEqual(greeting(folder, self.bundle), "", folder)
        self.assertEqual(greeting(self.project, self.home / "nowhere"), "")
        plain = self.home / "code" / "plain"
        plain.mkdir()
        self.assertEqual(project_folder(plain), plain)
        self.assertIn(str(plain), greeting(plain, self.bundle))

    def test_hooks_go_in_and_out_without_touching_anything_else(self) -> None:
        hivekeeper = {"matcher": "startup|clear", "hooks": [{"type": "command", "command": "node /bin/hive hello --hook claude-code"}]}
        mine = {"model": "opus", "hooks": {"SessionStart": [hivekeeper, {"hooks": [{"type": "command", "command": "mine — ünïcode"}]}], "Stop": []}}
        dotfiles = self.home / "dotfiles.json"
        original = json.dumps(mine, indent=2, ensure_ascii=False) + "\n"
        dotfiles.write_text(original, encoding="utf-8")
        dotfiles.chmod(0o640)
        link = self.home / ".claude" / "settings.json"
        link.parent.mkdir()
        link.symlink_to(dotfiles)

        res = self.cli("hello", "on")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(str(self.bundle), res.stdout)
        self.assertEqual({name: is_on(tool) for name, tool in TOOLS.items()}, {"claude-code": True, "codex": False, "antigravity": True})
        self.assertFalse((self.home / ".codex").exists())
        self.assertIn("Nothing to change", self.cli("hello", "on").stdout)
        starts = json.loads(link.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
        self.assertEqual(starts[:2], mine["hooks"]["SessionStart"])

        # The command in the settings works by itself, from any folder and with a bare PATH.
        self.cli("connect", "--lookup")
        res = subprocess.run(
            ["/bin/sh", "-c", starts[2]["hooks"][0]["command"]], cwd="/", input=json.dumps({"cwd": str(self.project)}), text=True, capture_output=True, check=True
        )
        self.assertIn("Look things up there: yes", res.stdout)

        # A new address replaces the old one where it was.
        turn(True, ["/a b/interlocutor"])
        starts = json.loads(link.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
        self.assertEqual([len(starts), starts[2]["hooks"][0]["command"]], [3, "'/a b/interlocutor' hello --agent claude-code"])

        self.assertIn("Claude Code", self.cli("hello", "off").stdout)
        self.assertEqual(link.read_text(encoding="utf-8"), original)
        self.assertTrue(link.is_symlink())
        self.assertEqual(stat.S_IMODE(dotfiles.stat().st_mode), 0o640)

    def test_settings_that_cannot_be_read_stop_everything(self) -> None:
        broken = self.home / ".gemini" / "config" / "hooks.json"
        broken.parent.mkdir(parents=True)
        for text in ("{ broken", "[]"):
            broken.write_text(text, encoding="utf-8")
            res = self.cli("hello", "on")
            self.assertEqual(res.returncode, 1)
            self.assertIn("left alone", res.stderr)
            self.assertEqual(broken.read_text(encoding="utf-8"), text)
            self.assertFalse((self.home / ".claude").exists())
        shutil.rmtree(self.bundle)
        self.assertIn("no knowledge base", self.cli("hello", "on").stderr)


if __name__ == "__main__":
    unittest.main()
