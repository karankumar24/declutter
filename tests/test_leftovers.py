"""Run: python3 -I tests/test_leftovers.py. Throwaway home folder, stand-in Trash, no real files or programs involved.
Each test is named after what it protects."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/declutter"))
import guard  # noqa: E402
import leftovers  # noqa: E402

DAY = 86400


def sid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"


def sh(*args, cwd=None):
    r = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(f"{args}: {r.stderr}")
    return r.stdout.strip()


class Leftovers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="declutter-test-")))
        self.home, self.repo = self.tmp / "home", self.tmp / "home/code/app"
        self.claude, self.trashed, tool = self.home / ".claude", self.tmp / "trashed", self.tmp / "fake-trash-tool"
        for d in (self.repo, self.claude / "projects", self.claude / "sessions", self.trashed):
            d.mkdir(parents=True)
        tool.write_text(f'#!/bin/sh\nfor f in "$@"; do mv "$f" "{self.trashed}/"; done\n')
        tool.chmod(0o755)
        env = dict(HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude), CLAUDE_CODE_SESSION_ID=sid(99), GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(guard, "TRASH", str(tool)), mock.patch.object(os, "nice")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.calls = []
        sh("git", "init", "-q", self.repo)
        self.put("src/app.js", "import './x.js'")
        self.put(".gitignore", "shots/\n.env\nnode_modules/\ndist/\n.vercel/\n")
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "commit", "-qm", "one", cwd=self.repo)

    def put(self, rel, text="x" * 3000, days=9):
        f = self.repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        self.aged(f, days)
        return f

    def aged(self, f, days):
        os.utime(f, (time.time() - days * DAY,) * 2)  # on a Mac this moves the creation time back too
        for parent in f.parents:
            if parent == self.repo or self.repo not in parent.parents:
                break
            os.utime(parent, (time.time() - days * DAY,) * 2)

    def said(self, name, days, n=1, **call):
        """A tool call in one of Claude's chats about this repo."""
        when = dt.datetime.fromtimestamp(time.time() - days * DAY - 60, dt.timezone.utc).isoformat().replace("+00:00", "Z")
        self.calls.append(json.dumps(dict(type="assistant", timestamp=when, cwd=str(self.repo), message=dict(content=[dict(type="tool_use", name=name, input=call)]))))
        f = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo)) / f"{sid(n)}.jsonl"
        f.parent.mkdir(exist_ok=True)
        f.write_text("\n".join(x.replace('": "', '":"') for x in self.calls))
        os.utime(f, (time.time() - days * DAY,) * 2)

    def made(self, rel, days=9, **kw):
        f = self.put(rel, days=days, **kw)
        self.said("Bash", days, command=f"node shoot.mjs --out {rel}")
        return f

    def run_(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = leftovers.main([str(a) for a in argv])
        return code, out.getvalue()

    def scan(self, *folders):
        self.run_("scan", *(folders or [self.repo]))
        return {os.path.relpath(p, self.repo): i for i in json.loads((self.claude / "declutter/plan.json").read_text())["items"] for p in i["paths"]}

    # Who made it

    def test_made_by_a_command_or_written_by_claude_is_safe(self):
        self.made("shots/home.png")
        self.put("notes-draft.md")
        self.said("Write", 9, file_path=str(self.repo / "notes-draft.md"), content="…")
        got = self.scan()
        self.assertEqual((got["shots"]["verdict"], got["notes-draft.md"]["verdict"]), ("safe", "safe"))

    def test_your_photo_in_claudes_folder_saves_the_folder(self):
        self.made("shots/home.png")
        self.put("shots/IMG_2041.jpg", days=5)
        got = self.scan()["shots"]
        self.assertEqual(got["verdict"], "ask")
        self.assertIn("nothing shows Claude made 1 of its 2 files: IMG_2041.jpg", got["why"][0])

    def test_your_own_files_are_never_called_safe(self):
        self.put("holiday.jpg")
        self.put("budget.xlsx")
        self.said("Bash", 2, command="ls -la budget.xlsx && open budget.xlsx")  # named long after it was made
        self.said("Read", 2, file_path=str(self.repo / "holiday.jpg"))
        got = self.scan()
        self.assertEqual((got["holiday.jpg"]["verdict"], got["budget.xlsx"]["verdict"]), ("ask", "ask"))
        self.assertIn("may be yours", got["holiday.jpg"]["why"][0])
        self.assertIn("nothing shows Claude made it", got["budget.xlsx"]["why"][0])

    def test_a_listing_in_a_chat_is_not_proof(self):
        self.put("photo.jpg")
        self.said("Bash", 9, command="ls")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text(chat.read_text() + '\n{"type":"user","message":{"content":[{"type":"tool_result","content":"photo.jpg"}]}}')
        self.assertEqual(self.scan()["photo.jpg"]["verdict"], "ask")

    def test_similar_names_are_not_confused(self):
        self.put("report.md")
        self.said("Bash", 9, command="node build.mjs --out old-report.md")
        self.assertEqual(self.scan()["report.md"]["verdict"], "ask")

    # Whether anything needs it

    def test_named_by_the_project(self):
        self.made("shots/hero.png")
        self.put("README.md", "see hero.png")
        sh("git", "add", "README.md", cwd=self.repo)
        sh("git", "commit", "-qm", "two", cwd=self.repo)
        self.made("hero-old.png")
        self.put("docs/a.md", "see hero-old.png and shots/")
        got = self.scan()
        self.assertEqual((got["shots"]["verdict"], got["hero-old.png"]["verdict"]), ("ask", "ask"))

    def test_named_by_a_handoff_or_memory_is_kept(self):
        self.made("a-compare.png")
        self.made("b-compare.png")
        self.put(".delulu-handoff/1/handoff.md", "look at a-compare.png")
        memory = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo)) / "memory"
        memory.mkdir()
        (memory / "x.md").write_text("b-compare.png is the pick")
        got = self.scan()
        self.assertEqual([got[f]["verdict"] for f in ("a-compare.png", "b-compare.png")], ["keep", "keep"])

    def test_recent_is_asked(self):
        self.made("new.png", days=1)
        self.assertEqual(self.scan()["new.png"]["verdict"], "ask")

    def test_one_needed_file_does_not_drag_or_shield_its_neighbours(self):
        for n in "abc":
            self.made(f"{n}-frame.png")
        self.put("doc.md", "uses b-frame.png")
        got = self.scan()
        self.assertEqual([got[f"{n}-frame.png"]["verdict"] for n in "abc"], ["safe", "ask", "safe"])
        self.assertEqual(got["a-frame.png"]["id"], got["c-frame.png"]["id"])

    # What is never offered

    def test_protected_names_wherever_they_are(self):
        for rel in (".env", ".env.local", ".vercel/project.json", "data.sqlite", "cert.pem", "CLAUDE.local.md", ".claude/settings.local.json",
                    "shots/deep/secrets/key.txt", "Handoff notes.md", "scene.blend"):
            self.made(rel)
        self.assertEqual(self.scan(), {})

    def test_a_protected_file_saves_itself_not_its_folder(self):
        self.made(".vercel/project.json")
        self.made(".vercel/log.txt")
        self.assertEqual(list(self.scan()), [".vercel/log.txt"])

    def test_tracked_files_are_never_looked_at(self):
        self.said("Write", 9, file_path=str(self.repo / "src/app.js"), content="…")
        self.assertEqual(self.scan(), {})

    def test_a_repo_inside_is_kept(self):
        self.made("shots/clone/a.txt")
        sh("git", "init", "-q", self.repo / "shots/clone")
        self.assertTrue(all(i["verdict"] == "keep" for i in self.scan().values()))

    def test_a_link_is_not_followed(self):
        outside = self.home / "Photos"
        outside.mkdir()
        (outside / "me.jpg").write_text("x" * 3000)
        (self.repo / "shots").mkdir(exist_ok=True)
        (self.repo / "shots/link").symlink_to(outside)
        self.assertEqual([p for p in self.scan() if "link" in p or "me.jpg" in p], [])

    def test_packages_only_when_the_project_is_dormant_and_never_safe(self):
        with mock.patch.object(leftovers, "BIG_REBUILD", 1):
            self.put("node_modules/x/index.js")
            self.put("dist/app.js")
            self.assertEqual({k: v["verdict"] for k, v in self.scan().items()}, {"dist": "ask"})
            for f in ("HEAD", "index", "logs/HEAD"):
                os.utime(self.repo / ".git" / f, (time.time() - 30 * DAY,) * 2)
            self.assertEqual(set(self.scan()), {"dist", "node_modules"})

    # Other sessions

    def test_a_project_another_session_is_in_is_skipped(self):
        self.made("a.png")
        for where in (self.repo, self.repo / "src", self.repo.parent):
            with mock.patch.object(guard.Guard, "_live", lambda g, w=where: ({sid(1): str(w), sid(99): "/"}, [])):
                self.assertEqual(self.scan(), {}, where)
                self.assertIn("another session is working there", self.run_("scan", self.repo)[1])

    def test_a_project_this_session_is_in_is_not_skipped(self):
        self.made("a.png")
        with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(99): str(self.repo)}, [])):
            self.assertEqual(self.scan()["a.png"]["verdict"], "safe")

    def test_keep_list(self):
        self.made("a.png")
        keep = self.claude / "sweep/keep/x.txt"
        keep.parent.mkdir(parents=True)
        keep.write_text(f"nomove {self.repo}")
        self.assertEqual(self.scan()["a.png"]["verdict"], "safe")
        keep.write_text(f"path {self.repo}")
        self.assertEqual(self.scan(), {})

    # Cleaning

    def test_clean_moves_only_the_pick_and_leaves_git_as_it_was(self):
        a, b = self.made("a.png"), self.made("b.txt")
        got = self.scan()
        code, out = self.run_("clean", got["a.png"]["id"])
        self.assertEqual((code, a.exists(), b.exists(), (self.trashed / "a.png").exists()), (0, False, True, True))
        self.assertNotIn("WARNING", out)
        self.assertIn("a.png", (self.claude / "declutter/log.jsonl").read_text())

    def test_a_file_that_became_needed_after_the_scan_stays(self):
        a = self.made("a-shot.png")
        key = self.scan()["a-shot.png"]["id"]
        self.put("README.md", "![](a-shot.png)")
        self.assertIn("something new since the scan", self.run_("clean", key)[1])
        self.assertTrue(a.exists())

    def test_a_file_added_to_git_after_the_scan_stays(self):
        a = self.made("a-shot.png")
        key = self.scan()["a-shot.png"]["id"]
        sh("git", "add", "a-shot.png", cwd=self.repo)
        self.assertIn("NOT DONE", self.run_("clean", key)[1])
        self.assertTrue(a.exists())

    def test_no_trash_tool_moves_nothing(self):
        a = self.made("a.png")
        key = self.scan()["a.png"]["id"]
        with mock.patch.object(guard, "trash_tool", lambda: []):
            self.assertEqual(self.run_("clean", key)[0], 2)
        self.assertTrue(a.exists())

    def test_failures_are_told(self):
        with mock.patch.object(leftovers, "untracked", side_effect=RuntimeError("git could not list its files")):
            out = self.run_("scan", self.repo)[1]
        self.assertIn("COULD NOT CHECK", out)
        self.assertNotIn("Nothing to clean", out)


if __name__ == "__main__":
    unittest.main()
