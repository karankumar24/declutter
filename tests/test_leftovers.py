"""Run: python3 -I tests/test_leftovers.py. Throwaway home folder, stand-in Trash, no real files or programs involved.
Each test is named after what it protects."""
import contextlib
import datetime as dt
import gzip
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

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


mac = unittest.skipUnless(sys.platform == "darwin", "Linux has no creation times, so a file a command made is always asked about")


class Leftovers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="declutter-test-")))
        self.home, self.repo = self.tmp / "home", self.tmp / "home/code/app"
        self.claude, self.trashed, tool = self.home / ".claude", self.tmp / "trashed", self.tmp / "fake-trash-tool"
        for d in (self.repo, self.claude / "projects", self.claude / "sessions", self.trashed):
            d.mkdir(parents=True)
        tool.write_text(f'#!/bin/sh\nfor f in "$@"; do mv "$f" "{self.trashed}/"; done\n')
        tool.chmod(0o755)
        env = dict(HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude), CLAUDE_CODE_SESSION_ID=sid(99), GIT_CONFIG_GLOBAL=str(self.tmp / "gitconfig"),
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(guard, "TRASH", str(tool)), mock.patch.object(guard, "SHARED_JOBS", ()), mock.patch.object(os, "nice"),
                  mock.patch.object(guard.Guard, "_live", lambda g: ({sid(99): "/"}, [], []))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # git may tidy up in the background after a commit, and its lock files come and go while a test looks at the repo
        (self.tmp / "gitconfig").write_text("[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n")
        self.calls = []
        sh("git", "init", "-q", self.repo)
        self.put("src/app.js", "import './x.js'")
        self.put(".gitignore", "shots/\ntmp/\n*.tmp.png\n.env\n.claude/\nnode_modules/\ndist/\nbuild/\noutput/\n.vercel/\n")
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "commit", "-qm", "one", cwd=self.repo)

    def put(self, rel, text="x" * 3000, days=9):
        f = self.repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.unlink(missing_ok=True)  # or it keeps the creation time of the case before
        f.write_text(text)
        self.aged(f, days)
        return f

    def aged(self, f, days):
        os.utime(f, (time.time() - days * DAY,) * 2)  # on a Mac this moves the creation time back too
        for parent in f.parents:
            if parent == self.repo or self.repo not in parent.parents:
                break
            os.utime(parent, (time.time() - days * DAY,) * 2)

    def said(self, name, days, failed=False, created=True, **call):
        """A tool call in one of Claude's chats, running from just before `days` ago until 2 seconds later, with its result."""
        start, key = time.time() - days * DAY - 1, f"toolu_{len(self.calls)}"
        stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace("+00:00", "Z")  # noqa: E731
        use = dict(type="assistant", timestamp=stamp(start), cwd=str(self.repo), message=dict(content=[dict(type="tool_use", id=key, name=name, input=call)]))
        result = dict(type="tool_result", tool_use_id=key, content="File created successfully" if created else "The file has been updated")
        if failed:
            result.update(is_error=True)
        done = dict(type="user", timestamp=stamp(start + 2), cwd=str(self.repo), message=dict(content=[result]))
        if name == "Write":
            done["toolUseResult"] = dict(type="create" if created else "update")
        self.calls += [json.dumps(x, separators=(",", ":")) for x in (use, done)]
        f = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo)) / f"{sid(1)}.jsonl"
        f.parent.mkdir(exist_ok=True)
        f.write_text("\n".join(self.calls))
        os.utime(f, (time.time() - days * DAY,) * 2)

    def made(self, rel, days=9, **kw):
        f = self.put(rel, days=days, **kw)
        self.said("Bash", days, command=f"node shoot.mjs --out {shlex.quote(rel)}")
        return f

    def run_(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = leftovers.main([str(a) for a in argv])
        return code, out.getvalue()

    def scan(self, *folders):
        self.run_("scan", *(folders or [self.repo]))
        plan = json.loads((self.claude / f"declutter/plans/{sid(99)}.json").read_text())
        return {os.path.relpath(p, self.repo): i for i in plan["items"] for p in i["paths"]}

    def verdict(self, rel):
        it = self.scan()[rel]
        return it["verdict"], "; ".join(it["why"])

    # Who made it

    @mac
    def test_made_while_claudes_command_ran_is_safe(self):
        self.made("shots/home.png")
        self.put("tmp/notes-draft.md")
        self.said("Write", 9, file_path=str(self.repo / "tmp/notes-draft.md"), content="…")
        got = self.scan()
        self.assertEqual((got["shots"]["verdict"], got["tmp"]["verdict"]), ("safe", "safe"), (got["shots"]["why"], got["tmp"]["why"]))

    def test_work_git_does_not_ignore_is_never_safe(self):
        for rel in ("src/billing/index.ts", "src/invoice-export.ts", "app/pricing/page.tsx", "test/a.test.js", "notes.md"):
            self.made(rel)
        got = self.scan()
        self.assertEqual({i["verdict"] for i in got.values()}, {"ask"})
        self.assertTrue(all("unfinished work" in i["why"][0] for i in got.values()))

    def test_a_repo_without_commits_is_left_alone(self):
        new = self.home / "code/new"
        sh("git", "init", "-q", new)
        (new / "package.json").write_text("{}")
        self.assertIn("nothing is committed yet", self.run_("scan", new)[1])

    def test_what_does_not_prove_claude_made_it(self):
        """Each of these is your file. The call names it, or ran near the moment it appeared, and still proves nothing."""
        cases = {
            "only looked at": dict(command="ls -la tmp/mine.png | head -3; open tmp/mine.png"),
            "copied here": dict(command="mkdir -p tmp && cp ~/Desktop/mine.png tmp/mine.png"),
            "copied here, original deleted": dict(command="cp ~/Desktop/mine.png tmp/ && rm ~/Desktop/mine.png"),
            "downloaded": dict(command="curl -so tmp/mine.png https://example.com/x"),
            "unpacked": dict(command="unzip mine.png.zip -d tmp # mine.png"),
            "edited in place": dict(command="sed -i '' s/a/b/ tmp/mine.png"),
            "the call failed": dict(command="node shoot.mjs --out tmp/mine.png", failed=True),
            "still running in the background": dict(command="node shoot.mjs --out tmp/mine.png", run_in_background=True),
            "a longer name": dict(command="node shoot.mjs --out tmp/not-mine.png"),
            "a name that only starts the same": dict(command="node build.mjs tmp/mine.png.bak"),
            "minutes earlier": dict(command="node analyze.mjs tmp/mine.png", late=600),
        }
        for name, call in cases.items():
            with self.subTest(name):
                self.calls.clear()
                late, failed = call.pop("late", 0), call.pop("failed", False)
                self.put("tmp/mine.png", days=9 - late / DAY)
                self.said("Bash", 9, failed=failed, **call)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_more_commands_that_only_handled_your_file(self):
        for command in ("until [ -f tmp/mine.png ]; do sleep 2; done; echo got it", "python3 analyze.py tmp/mine.png", "open tmp/mine.png 2>/dev/null",
                        "sed -i.bak s/a/b/ tmp/mine.png", "sed -E -i '' s/a/b/ tmp/mine.png", "perl -0777 -pi -e s/a/b/ tmp/mine.png",
                        "/bin/cp ~/Desktop/mine.png tmp/mine.png", "bash -c 'cp ~/Desktop/mine.png tmp/mine.png'", "cat ~/Desktop/mine.png > tmp/mine.png",
                        "pbpaste > tmp/mine.png", "install -m644 ~/Desktop/mine.png tmp/mine.png",
                        "python3 -c \"import shutil; shutil.copy('/Users/me/Desktop/mine.png', 'tmp/mine.png')\"", "node shoot.mjs -o tmp/other.png tmp/mine.png"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/mine.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_commands_that_change_or_only_read_your_file(self):
        for command in ("sips -Z 200 tmp/mine.png --out tmp/mine.png", "pngquant --force --output tmp/mine.png tmp/mine.png", "optipng -o7 tmp/mine.png",
                        "exiftool -all= -overwrite_original tmp/mine.png", "python3 cmp.py --original tmp/mine.png", "npx vite --open tmp/mine.png",
                        "python3 cmp.py --screenshot tmp/mine.png", "grep -o tmp/mine.png list", "gcc -O2 tmp/mine.png", "F=tmp/mine.png; node x.mjs --out $F",
                        "for f in a b; do node x.mjs --out tmp/$f.png; done; echo mine.png", "node x.mjs > tmp/mine.png 'unclosed"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/mine.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_output_that_is_really_your_content(self):
        for command in ("head -c 99999999 ~/Desktop/mine.png > tmp/mine.png", "pandoc ~/me.docx -o tmp/mine.png && rm ~/me.docx", "kubectl get secret x -o yaml > tmp/mine.png",
                        "vercel env pull --output tmp/mine.png", "osascript -e 'the clipboard' > tmp/mine.png", "screencapture -o tmp/mine.png"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/mine.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_the_same_name_somewhere_else_proves_nothing(self):
        for command in ("node shoot.mjs --out /elsewhere/mine.png", "cd ../other && node shoot.mjs --out tmp/mine.png", "npx playwright test --output /tmp",
                        "node shoot.mjs --out ~/code/other/tmp/mine.png", "cd $DIR && node shoot.mjs --out tmp/mine.png", "pushd ../other && node shoot.mjs --out tmp/mine.png",
                        "if true; then cd ../other; fi; node shoot.mjs --out tmp/mine.png", "cat <<\\EOF-1\nnode shoot.mjs --out tmp/mine.png\nEOF-1"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/mine.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    @mac
    def test_a_file_you_moved_is_yours(self):
        f = self.made("shots/a-hero.png")
        (self.repo / "shots/picked").mkdir()
        f.rename(self.repo / "shots/picked/a-hero.png")
        self.aged(self.repo / "shots/picked/a-hero.png", 9)
        self.assertEqual(self.verdict("shots/picked")[0], "ask")

    @mac
    def test_a_file_you_asked_for_by_name_is_asked_about(self):
        self.made("tmp/final-talk.mp4")
        self.assertEqual(self.verdict("tmp")[0], "safe")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text(chat.read_text() + '\n{"type":"user","message":{"role":"user","content":"render tmp/final-talk.mp4, the one I will send"}}')
        self.assertIn("you wrote about it in a chat", self.verdict("tmp")[1])

    @mac
    def test_every_way_you_can_say_you_want_it(self):
        self.made("shots/hero-b.png")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        calls, here = chat.read_text(), str(self.repo)
        message = lambda text, **more: dict(type="user", cwd=here, message=dict(role="user", content=text), **more)  # noqa: E731
        yours = {
            "a message": message("use shots/hero-b.png, I will send it"),
            "without its extension": message("hero-b is the one, keep it"),
            "its folder": message("I send everything in shots/ to the client"),
            "in parts": message([dict(type="text", text="keep hero-b.png")]),
            "typed while it worked": dict(type="attachment", cwd=here, attachment=dict(type="queued_command", prompt="keep hero-b.png", origin=dict(kind="human"))),
            "at the end of a sentence": message("I love hero-b.png."),
            "in a question": message("where did hero-b.png go?"),
            "as a mention": message("use @hero-b.png"),
            "in bold or curly quotes": message("keep **hero-b.png** and \u201chero-b.png\u201d"),
            "by its full path, from somewhere else": {**message(f"keep {here}/shots/hero-b.png, please"), "cwd": "/elsewhere"},
            "by the short path, from somewhere else": {**message("in ~/code/app keep hero-b.png"), "cwd": "/elsewhere"},
            "next to a big picture": message([dict(type="text", text="keep hero-b.png"), dict(type="image", source=dict(data="A" * 5_500_000))]),
            "a refusal": message([dict(type="tool_result", tool_use_id="q", is_error=True, content="The user doesn't want to proceed with this tool use. To tell you how to proceed, the user said:\nno, keep hero-b.png")]),
            "a picture sent while it worked": dict(type="attachment", cwd=here, attachment=dict(type="queued_command", prompt=[dict(type="text", text="keep hero-b.png"), dict(type="image", source=dict(data="A" * 5_500_000))], origin=dict(kind="human"))),
            "an answer": dict(type="user", cwd=here, message=dict(content=[dict(type="tool_result", tool_use_id="q", content="x")]), toolUseResult=dict(answers={"Which?": "hero-b.png"})),
        }
        not_yours = {
            "a subagent's prompt": message("look at hero-b.png", isSidechain=True),
            "a summary": message("made hero-b.png", isCompactSummary=True),
            "a skill": message("hero-b.png", isMeta=True),
            "another session": message("hero-b.png", origin=dict(kind="peer")),
            "a background task": dict(type="attachment", cwd=here, attachment=dict(type="queued_command", prompt="hero-b.png", origin=dict(kind="task-notification"))),
            "a reminder": message("<system-reminder>hero-b.png</system-reminder>go on"),
            "a failed command": message([dict(type="tool_result", tool_use_id="q", is_error=True, content="hero-b.png not found")]),
            "another project": {**message("hero-b.png"), "cwd": "/elsewhere"},
            "another word": message("the hero-b2 and shotsy/ ones, and /private/tmp/shots/x"),
        }
        for cases, verdict in ((yours, "ask"), (not_yours, "safe")):
            for name, line in cases.items():
                with self.subTest(name):
                    chat.write_text(calls + "\n" + json.dumps(line, separators=(",", ":")))
                    self.assertEqual(self.verdict("shots")[0], verdict, self.verdict("shots")[1])

    @mac
    def test_an_everyday_name_in_a_message_is_not_a_wish(self):
        self.made("shots/home.png")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text(chat.read_text() + "\n" + json.dumps(dict(type="user", cwd=str(self.repo), message=dict(content="fix the home page")), separators=(",", ":")))
        self.assertEqual(self.verdict("shots")[0], "safe")

    def test_exports_of_live_data_are_yours(self):
        for command in ("crontab -l > tmp/old.txt", "pg_dump app > tmp/old.txt", "sqlite3 app.db .dump > tmp/old.txt", "mongoexport --out=tmp/old.txt", "psql app -c 'select 1' -o tmp/old.txt",
                        "defaults read com.apple.dock > tmp/old.txt", "ssh srv 'sudo nginx -T' > tmp/old.txt", "gpg --output tmp/old.txt --decrypt x.gpg", "pass show x | tee tmp/old.txt",
                        "cat < ~/Desktop/a.txt > tmp/old.txt", "http https://x.y/z > tmp/old.txt", "docker logs app > tmp/old.txt", "heroku pg:backups:download --output tmp/old.txt",
                        "supabase db dump --output tmp/old.txt", "cat ~/Desktop/a.txt | tee tmp/old.txt", "grep -c '>' tmp/old.txt", "echo 'a ; b > tmp/old.txt'"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/old.txt")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    @mac
    def test_ordinary_commands_around_it_do_not_hide_the_proof(self):
        for command in ("# don't worry\nnode shoot.mjs --out tmp/a.png", "cd 'x (1)/..' && node shoot.mjs --out \"tmp/a.png\"", "node -e 'a > b; c' > tmp/a.png", "git status && node shoot.mjs --out tmp/a.png", "rm -f tmp/b.png; node shoot.mjs --out tmp/a.png",
                        "(cd sub && npm run build) && node shoot.mjs --out tmp/a.png", "python3 - > tmp/a.png <<EOF\nimport os; os.system('git log')\nEOF",
                        "node shoot.mjs --out tmp/a.png 2>&1 && tail -5 log.txt"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/a.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "safe", self.verdict("tmp")[1])

    @mac
    def test_your_content_through_groups_loops_and_fallbacks(self):
        for command in ("for f in ~/notes/*.md; do cat \"$f\"; done > tmp/a.txt", "{ curl https://x.y; } > tmp/a.txt", "(cat ~/Desktop/me.txt) > tmp/a.txt", "(pg_dump app) | tee tmp/a.txt",
                        "curl https://x.y | while read l; do echo $l; done > tmp/a.txt", "echo \"$(pbpaste)\" > tmp/a.txt", "echo $(pbpaste) > tmp/a.txt", "timeout 9 curl https://x.y > tmp/a.txt",
                        "node shoot.mjs --out tmp/a.txt || cp ~/Desktop/b.txt tmp/a.txt", "node shoot.mjs --out tmp/a.txt || cp ~/Desktop/a.txt tmp/", "node shoot.mjs --out tmp/a.txt || curl -so tmp/a.txt https://x.y",
                        "pandoc ~/me.docx -o tmp/a.txt; if true; then rm ~/me.docx; fi", "pandoc ~/d/me.docx -o tmp/a.txt; rm -r ~/d", "pandoc ~/d/me.docx -o tmp/a.txt; find ~/d -delete",
                        "aria2c -o tmp/a.txt https://x.y", "vercel logs x > tmp/a.txt", "find . -name x -exec cp {} y + > tmp/a.txt",
                        "echo \"$(cat ~/Desktop/me.txt)\" > tmp/a.txt", "echo \"$(<~/Desktop/me.txt)\" > tmp/a.txt", "bash -c 'cat ~/x' > tmp/a.txt", "/bin/cat ~/x > tmp/a.txt", "sudo cat ~/x > tmp/a.txt",
                        "find ~/notes -type f -exec cat {} + > tmp/a.txt", "find ~/notes -type f | xargs cat > tmp/a.txt", "pnpm exec supabase db dump --output tmp/a.txt", "npm exec supabase db dump --output tmp/a.txt",
                        "uv run yt-dlp -o tmp/a.txt https://x.y", "sudo -u me curl https://x.y > tmp/a.txt", "DATA=$(curl -s https://x.y)\necho \"$DATA\" > tmp/a.txt", "DATA=\"$(pbpaste)\"; echo \"$DATA\" > tmp/a.txt",
                        "get() { curl https://x.y; }; get url > tmp/a.txt", "jq -s . <(curl https://x.y) > tmp/a.txt", "node shoot.mjs --out tmp/a.txt || cp ~/Desktop/b.txt tmp/a.txt 2>/dev/null",
                        "node shoot.mjs --out tmp/a.txt; sudo cp ~/Desktop/b.txt tmp/a.txt", "pandoc ~/me.docx -o tmp/a.txt; cd - && rm ~/me.docx", "{ cd ../other; node shoot.mjs --out tmp/a.txt; }"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/a.txt")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    @mac
    def test_everyday_setup_does_not_hide_the_proof(self):
        for command in ("source .venv/bin/activate && python3 gen.py --out tmp/a.png", ". .venv/bin/activate; python3 gen.py --out tmp/a.png", "source ~/.nvm/nvm.sh && node x.mjs --out tmp/a.png",
                        "set -a; source .env; set +a; node x.mjs --out tmp/a.png", "eval \"$(fnm env)\" && node x.mjs --out tmp/a.png", "npm run eval -- --out tmp/a.png", "npm install && node x.mjs --out tmp/a.png",
                        "node gen.mjs http://localhost:3000/history --out tmp/a.png", "node gen.mjs --page history --out tmp/a.png", "node x.mjs --out tmp/a.png && cp tmp/a.png ~/Desktop/",
                        "if true; then node x.mjs --out tmp/a.png; fi", "NODE_ENV=test node x.mjs --out tmp/a.png", "curl -s localhost:3000; node x.mjs --out tmp/a.png",
                        "HASH=$(git rev-parse --short HEAD); node x.mjs --out tmp/a.png", "(cd web && git pull); node x.mjs --out tmp/a.png", "docker compose up -d; (sleep 2); node x.mjs --out tmp/a.png",
                        "npx tsx gen.mjs http://localhost:3000/history --out tmp/a.png", "timeout 60 node x.mjs http://localhost:3000/security --out tmp/a.png", "npm run history -- --out tmp/a.png",
                        "git commit -qm \"$(cat <<'EOF'\nx\nEOF\n)\" && node x.mjs --out tmp/a.png", "cat package.json; node x.mjs --out tmp/a.png", "node x.mjs --out tmp/a.png 2>/dev/null"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/a.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "safe", self.verdict("tmp")[1])

    @mac
    def test_names_with_odd_characters_are_heard(self):
        project = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo))
        for name, said in (("hero@2x.png", "keep hero@2x.png, I will send it"), ("hero@2x.png", "hero@2x is the one"), ("[slug]-page.png", "keep [slug]-page.png"), ("report\u2014final.pdf", "keep report\u2014final.pdf"),
                           ("what\u2019s-new.pdf", "keep what's-new.pdf"), ("take#3.png", "keep take#3.png."), ("_draft-a.png", "keep _draft-a.png."), ("my shot.png", "keep my\u00a0shot.png")):
            with self.subTest(said):
                self.calls.clear()
                f = self.made(f"shots/{name}")
                self.assertEqual(self.verdict("shots")[0], "safe", self.verdict("shots")[1])
                (project / f"{sid(7)}.jsonl").write_text(json.dumps(dict(type="user", cwd=str(self.repo), message=dict(content=said)), separators=(",", ":"), ensure_ascii=False))
                self.assertEqual(self.verdict("shots")[0], "ask")
                (project / f"{sid(7)}.jsonl").unlink()
                f.unlink()

    @mac
    def test_folders_you_name_and_folders_you_only_pass(self):
        (self.repo / ".git/info/exclude").write_text("client-renders/\n")
        self.made("client-renders/a-one.png")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        calls, home = chat.read_text(), str(self.repo)
        for said, verdict in (("keep the client-renders please", "ask"), ("send them client-renders/*.png", "ask"), (f"see {home}/client-renders", "ask"), ("the client-renders folder", "ask"), ("@client-renders/ send all of these", "ask"), ("send @client-renders", "ask"),
                              ("**client-renders/**", "ask"), ("<command-name>/declutter</command-name><command-args>claude but keep client-renders/</command-args>", "ask"),
                              (f"{home}/src/app.js:12 fails, see /tmp/client-renders/out.log", "safe"), ("look at client-renders/other.png", "safe"),
                              (f"<command-name>/declutter</command-name><command-args>claude {home}/client-renders/</command-args>", "safe")):
            with self.subTest(said):
                chat.write_text(calls + "\n" + json.dumps(dict(type="user", cwd=home, message=dict(content=said)), separators=(",", ":")))
                self.assertEqual(self.verdict("client-renders")[0], verdict)

    @mac
    def test_one_name_for_two_files(self):
        (self.repo / ".git/info/exclude").write_text("cards/\n")
        self.made("cards/report-2.txt")
        for said in ("keep the cards and covers folders", "the folder called cards is mine"):
            project = next((self.claude / "projects").glob("*/*.jsonl")).parent
            (project / f"{sid(7)}.jsonl").write_text(json.dumps(dict(type="user", cwd=str(self.repo), message=dict(content=said)), separators=(",", ":")))
            self.assertEqual(self.verdict("cards")[0], "ask", said)
        self.made("shots/report-2.html")
        self.made("tmp/report-2.pdf")
        project = next((self.claude / "projects").glob("*/*.jsonl")).parent
        (project / f"{sid(7)}.jsonl").write_text(json.dumps(dict(type="user", cwd=str(self.repo), message=dict(content="keep report-2")), separators=(",", ":")))
        self.assertEqual((self.verdict("shots")[0], self.verdict("tmp")[0]), ("ask", "ask"))

    @mac
    def test_text_you_changed_before_accepting_it_is_yours(self):
        f = self.put("tmp/letter.md")
        self.said("Write", 9, file_path=str(f), content="\u2026")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text(chat.read_text().replace('{"type":"create"}', '{"type":"create","userModified":true}'))
        self.assertEqual(self.verdict("tmp")[0], "ask")

    @mac
    def test_commands_whose_output_it_is(self):
        for command in ("node shoot.mjs --out tmp/a.png", "node shoot.mjs --out=tmp/a.png", "node report.mjs > tmp/a.png", "node report.mjs 2>&1 | tee tmp/a.png",
                        "ffmpeg -i in.mov -o 'tmp/a.png'", "chrome --headless --screenshot=tmp/a.png http://localhost:3000 2>/dev/null", "cd tmp && node shoot.mjs -o a.png", "node gen.mjs --out tmp/a.png && open tmp/a.png",
                        "python3 - > tmp/a.png <<'EOF'\nprint(\"it's\")\nEOF"):
            with self.subTest(command):
                self.calls.clear()
                self.put("tmp/a.png")
                self.said("Bash", 9, command=command)
                self.assertEqual(self.verdict("tmp")[0], "safe", self.verdict("tmp")[1])

    @mac
    def test_your_rewrite_is_not_hidden_by_a_later_edit_of_claudes(self):
        f = self.put("tmp/essay.md", days=20)
        self.said("Write", 20, file_path=str(f), content="\u2026")
        os.utime(f, (time.time() - 9 * DAY,) * 2)
        self.said("Edit", 9, file_path=str(f))
        self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_writes_that_do_not_prove_it(self):
        for name, call in {"it was there before": dict(created=False), "refused": dict(failed=True), "another folder": dict(where="elsewhere")}.items():
            with self.subTest(name):
                self.calls.clear()
                self.put("tmp/report.md")
                where = call.pop("where", "tmp")
                self.said("Write", 9, file_path=str(self.repo / where / "report.md"), content="…", **call)
                self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_a_file_the_write_tool_created_is_proved_everywhere(self):
        # The Write tool's own record says it created the file, so this needs no creation time and holds on Linux too.
        f = self.put("tmp/report.md")
        self.said("Write", 9, file_path=str(f), content="…")
        self.assertEqual(self.verdict("tmp")[0], "safe", self.verdict("tmp")[1])

    @mac
    def test_a_draft_you_changed_later_is_yours(self):
        f = self.put("tmp/cover-letter.md", days=9)
        self.said("Write", 9, file_path=str(f), content="…")
        os.utime(f, (time.time() - 4 * DAY,) * 2)
        self.assertIn("changed later, maybe by you", self.verdict("tmp")[1])

    @mac
    def test_your_photo_in_claudes_folder_saves_the_folder(self):
        self.made("shots/home.png")
        self.put("shots/garden.jpg", days=5)
        verdict, why = self.verdict("shots")
        self.assertEqual(verdict, "ask")
        self.assertIn("1 of its 2 files may not be Claude's: garden.jpg", why)

    def test_a_listing_in_a_chat_is_not_proof(self):
        self.put("tmp/photo.jpg")
        self.said("Bash", 9, command="ls tmp")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text(chat.read_text() + '\n{"type":"user","message":{"content":[{"type":"tool_result","content":"photo.jpg"}]}}')
        self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_camera_and_screenshot_names_are_yours(self):
        for name in ("IMG_2041.jpg", "Screenshot 2026-12-01 at 10.00.00.png", "DSC01234.JPG"):
            self.made(f"shots/{name}")
            self.assertIn("your own photo or screenshot", self.verdict("shots")[1], name)
            (self.repo / "shots" / name).unlink()

    @mac
    def test_where_a_file_came_from_could_not_be_checked(self):
        self.made("tmp/paper-scan.pdf")
        with mock.patch.object(leftovers, "run", lambda *a, **k: ("", False)):
            self.assertIn("could not check whether a browser or another app saved paper-scan.pdf", self.verdict("tmp")[1])

    @mac
    def test_a_file_a_browser_saved_is_yours(self):
        sh("/usr/bin/xattr", "-w", "com.apple.metadata:kMDItemWhereFroms", "https://example.com", self.made("tmp/paper-scan.pdf"))
        self.assertIn("a browser or another app saved paper-scan.pdf", self.verdict("tmp")[1])

    # Whether anything needs it

    @mac
    def test_every_way_a_project_can_name_it(self):
        ways = {"README.md": "see hero-big.png", "index.html": '<img src="/shots/hero-big.png">', "src/a.js": "import './hero-big'", "docs/g.md": "![](../shots/Hero-Big.png)",
                "src/b.js": "path.join('shots', name)", ".claude/settings.local.json": "shots/hero-big.png", ".env": "IMAGE=hero-big.png"}
        self.made("shots/hero-big.png")
        self.assertEqual(self.verdict("shots")[0], "safe")
        for where, text in ways.items():
            with self.subTest(where):
                f = self.put(where, text)
                self.assertEqual(self.verdict("shots")[0], "ask")
                f.unlink()

    @mac
    def test_more_ways_a_project_can_name_it(self):
        self.made("tmp/pre-check.sh")
        self.assertEqual(self.verdict("tmp")[0], "safe")
        (self.repo / ".git/info/exclude").write_text("CLAUDE.local.md\n.mcp.json\n.vscode/\n")
        ways = {".git/hooks/pre-push": "exec tmp/pre-check.sh", "CLAUDE.local.md": "run tmp/pre-check.sh first", ".mcp.json": '{"command": "tmp/pre-check.sh"}',
                ".vscode/tasks.json": '"tmp/pre-check.sh"', "a.md": "run \u201cpre-check.sh\u201d first", "b.md": "run _pre-check.sh_ first", "c.md": "pre-check.sh\u2014then",
                "web/package.json": '{"scripts": {"x": "serve tmp"}}', "ci.yml": "path: tmp\n"}
        for where, text in ways.items():
            with self.subTest(where):
                f = self.put(where, text)
                self.assertEqual(self.verdict("tmp")[0], "ask")
                f.unlink()
        (self.repo / "check").symlink_to("tmp/pre-check.sh")
        sh("git", "add", "check", cwd=self.repo)
        self.assertIn("named in check", self.verdict("tmp")[1])

    @mac
    def test_spellings_that_hide_a_name(self):
        self.made("tmp/hero-big.png")
        self.made("tmp/my shot (1).png")
        self.assertEqual(self.verdict("tmp")[0], "safe")
        texts = ("@hero-big.png", "\u753b\u50cfhero-big.png\u3092", "go\u2192hero-big.png", '"\\nhero-big.png"', "hero-*.png", "hero-%s.png", "`${n}-big.png`", "HERO-BIG.PNG",
                 "hero&#45;big.png", "hero%2Dbig.png", "hero-big\\.png", '"\\u0068ero-big.png"', "open my\\ shot\\ \\(1\\).png", "my%20shot%20(1).png", "my+shot+(1).png")
        for text in texts:
            with self.subTest(text):
                f = self.put("a.txt2", text)
                self.assertEqual(self.verdict("tmp")[0], "ask")
                f.unlink()
        f = self.put("a.txt2", "x")
        f.write_text("see hero-big.png", encoding="utf-16")
        self.assertEqual(self.verdict("tmp")[0], "ask")

    @mac
    def test_numbered_names_built_in_code(self):
        self.made("film/frame-001.png")
        self.assertEqual(self.verdict("film")[0], "ask")  # not ignored
        (self.repo / ".git/info/exclude").write_text("film/*.png\n")
        self.put("film/cut.py", "x = 1")
        sh("git", "add", "film/cut.py", cwd=self.repo)
        self.assertEqual(self.verdict("film/frame-001.png")[0], "safe")
        for text in ('open(f"frame-{i}.png")', '"frame-{}.png".format(i)', '"frame-" + str(i) + ".png"', '"frame-#{i}.png"', "`frame-${i}.png`"):
            with self.subTest(text):
                f = self.put("cut2.rb", text)
                self.assertEqual(self.verdict("film/frame-001.png")[0], "ask")
                f.unlink()

    def test_a_job_that_goes_to_the_project_first(self):
        self.made("tmp/nightly-sync.py")
        run = guard.run
        for line in ("0 3 * * * cd ~/code/app && python3 tmp/nightly-sync.py", "0 3 * * * ~/code/app/tmp/nightly-sync.py", "0 3 * * * cd $HOME/code/app && sh run.sh ./tmp/nightly-sync.py"):
            with mock.patch.object(guard, "run", lambda *a, **k: (line + "\n", True) if a[0] == "crontab" else run(*a, **k)):
                self.assertEqual(self.verdict("tmp")[0], "keep", line)

    @mac
    def test_python_and_typescript_imports(self):
        (self.repo / ".git/info/exclude").write_text("gen/\n")
        self.made("app/gen/models.py")
        self.made("web/gen/api_types.d.ts")
        for rel, text in (("app/gen", "from app.gen.models import User"), ("app/gen", "import app.gen.models as m"), ("app/gen", "python -m app.gen.models"),
                          ("web/gen", "import type { A } from './api_types'")):
            with self.subTest(text):
                self.assertEqual(self.verdict(rel)[0], "safe")
                f = self.put("main.xyz", text)
                self.assertEqual(self.verdict(rel)[0], "ask")
                f.unlink()

    @mac
    def test_every_way_to_name_the_folder_above(self):
        self.made("shots/cards/ace-one.txt")
        self.made("shots/b-two.png")
        for where, text in (("l.js", "readdirSync('./shots')"), ("l.js", "readdirSync('shots/')"), ("package.json", '{"x": "serve shots"}'), ("ci.yml", "path: shots"),
                            ("b.sh", "cp -r shots dist/"), ("b.sh", "ffmpeg -i shots/frame-%04d.png o.mp4"), ("l.js", "`/shots/${kind}/${n}.txt`"), ("g.md", "all of `shots`")):
            with self.subTest(text):
                f = self.put(where, text)
                self.assertEqual({i["verdict"] for i in self.scan().values() if i["paths"][0].startswith(f"{self.repo}/shots")}, {"ask"})
                f.unlink()
        self.put("g.md", "she shots some photos")  # prose is not a path
        self.assertEqual(self.verdict("shots/cards")[0], "safe")

    @mac
    def test_ignored_files_settings_and_neighbours_that_use_it(self):
        (self.repo / ".git/info/exclude").write_text("local/\nconfig.local.js\n")
        self.made("tmp/render-all.mjs")
        for where, text in ((self.repo / "local/deploy.sh", "node tmp/render-all.mjs"), (self.repo / "config.local.js", "import './tmp/render-all'"),
                            (self.home / ".zshrc", f"alias r='node {self.repo}/tmp/render-all.mjs'"), (self.home / ".zshrc", "alias r='node ~/code/app/tmp/render-all.mjs'"),
                            (self.claude / "settings.json", f'{{"hooks": "{self.repo}/tmp/render-all.mjs"}}'), (self.claude / "CLAUDE.md", "in app run render-all.mjs")):
            with self.subTest(f"{where.name}: {text}"):
                self.assertEqual(self.verdict("tmp")[0], "safe")
                where.parent.mkdir(exist_ok=True)
                where.write_text(text)
                self.assertEqual(self.verdict("tmp")[0], "ask")
                where.unlink()
        job = self.home / "Library/LaunchAgents/me.plist"
        job.parent.mkdir(parents=True)
        job.write_text(f"<string>{self.repo}/tmp/render-all.mjs</string>")
        self.assertEqual(self.verdict("tmp")[0], "keep" if sys.platform == "darwin" else "ask")

    @mac
    def test_other_places_that_start_programs(self):
        self.made("tmp/server-x.mjs")
        path = f"{self.repo}/tmp/server-x.mjs"
        servers = json.dumps(dict(projects={"/p": dict(mcpServers=dict(a=dict(command="node", args=[path])))}))
        for where, text in ((".claude.json", servers), (".config/fish/config.fish", f"alias r 'node {path}'"), (".bash_aliases", "alias r='node ${HOME}/code/app/tmp/server-x.mjs'"),
                            ("Library/Application Support/Claude/claude_desktop_config.json", servers), (".codex/config.toml", f'args = ["{path}"]')):
            with self.subTest(where):
                f = self.home / where
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
                self.assertIn("named in your shell or Claude settings", self.verdict("tmp")[1])
                f.unlink()
        for where, text in ((".zshrc", "alias s='cd ~/code/app && node tmp/server-x.mjs'"), (".claude.json", json.dumps(dict(projects={str(self.repo): dict(mcpServers=dict(a=dict(args=["tmp/server-x.mjs"])))}))),
                            (".claude/commands/go.md", f"Run {path}"), (".claude/hooks/x.sh", "node ~/code/app/tmp/server-x.mjs"), (".claude/hooks/y.sh", "cd ~/code/app\nnode tmp/server-x.mjs")):
            with self.subTest(where):
                f = self.home / where
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
                self.assertIn("named in your shell or Claude settings", self.verdict("tmp")[1])
                f.unlink()
        (self.claude / "commands/go.md").write_text("like server-x.mjs of some project")
        (self.claude / "commands/node_modules").mkdir()
        (self.claude / "commands/node_modules/a.md").write_text(path)
        (self.home / ".claude.json").write_text(json.dumps(dict(history=[path])))  # what was said once is no setting
        self.assertEqual(self.verdict("tmp")[0], "safe")
        (self.home / ".zshrc").write_text("x")
        (self.home / ".zshrc").chmod(0)
        self.assertIn(".zshrc could not be searched", self.verdict("tmp")[1])

    @mac
    def test_settings_in_another_config_folder(self):
        self.made("tmp/server-x.mjs")
        other = self.tmp / "config"
        self.claude.rename(other)
        self.claude = other
        (other / "settings.json").write_text(f'{{"hooks": "{self.repo}/tmp/server-x.mjs"}}')
        with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(other)):
            self.assertIn("named in your shell or Claude settings", self.verdict("tmp")[1])

    @mac
    def test_tiny_names_are_never_called_unused(self):
        (self.repo / ".git/info/exclude").write_text("gen/\nqa/\n")
        self.made("gen/x1.js")
        self.made("qa/one-two.txt")
        self.assertEqual((self.verdict("gen")[0], self.verdict("qa")[0]), ("safe", "ask"))
        self.put("src/z.js", "import './x1'")
        self.assertEqual(self.verdict("gen")[0], "ask")

    @mac
    def test_documents_that_cannot_be_read_only_raise_a_question(self):
        self.made("shots/hero-big.png")
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b"a" * 3_000_000)
        small = mock.patch.object(leftovers.Mentions, "UNPACKED", 2_000_000)
        small.start()
        self.addCleanup(small.stop)
        for name, data, verdict in (("bad.docx", b"broken", "ask"), ("bomb.docx", packed.getvalue(), "ask"), ("bomb.prproj", gzip.compress(b"a" * 3_000_000), "ask"), ("~$plan.docx", b"lock", "safe"), ("empty.xlsx", b"", "safe"),
                                    ("lfs.prproj", b"version https://git-lfs.github.com/spec/v1", "safe"), ("beat.flp", b"x", "ask"), ("m.glb", b"\0\0hero-big.png\0", "ask")):
            with self.subTest(name):
                f = self.put(name)
                f.write_bytes(data)
                self.assertEqual(self.verdict("shots")[0], verdict)
                f.unlink()

    @mac
    def test_code_that_reads_the_folder_above(self):
        self.made("shots/cards/ace-one.txt")
        self.assertEqual(self.verdict("shots/cards")[0], "safe")
        self.put("src/load.js", "readdirSync('shots', { recursive: true })")
        self.assertEqual(self.verdict("shots/cards")[0], "ask")

    @mac
    def test_one_big_tracked_file_does_not_keep_everything(self):
        self.made("shots/a-one.png")
        self.put("data.csv", "a,b\n" * 13_000_000)
        sh("git", "add", "data.csv", cwd=self.repo)
        self.assertEqual(self.verdict("shots")[0], "safe")

    @mac
    def test_names_with_spaces_and_packed_project_files(self):
        self.made("shots/my shot.png")
        f = self.put("README.md", "![](shots/my%20shot.png)")
        self.assertEqual(self.verdict("shots")[0], "ask")
        f.unlink()
        self.assertEqual(self.verdict("shots")[0], "safe")
        (self.repo / "edit.prproj").write_bytes(gzip.compress(b"<Media>my shot.png</Media>"))
        self.assertIn("edit.prproj", self.verdict("shots")[1])
        (self.repo / "edit.prproj").unlink()
        self.put("scene.blend")
        self.assertIn("cannot be searched", self.verdict("shots")[1])

    def test_named_by_a_handoff_or_memory_is_kept(self):
        self.made("shots/a-compare.png")
        for where in ("HANDOFF.md", ".delulu-handoff/1/handoff.md", ".claude/handoff.md", "docs/old/Hand-off notes.md"):
            with self.subTest(where):
                f = self.put(where, "look at a-compare.png")
                self.assertEqual(self.verdict("shots")[0], "keep")
                f.unlink()
        own = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo)) / "memory/deep"
        other = self.claude / "projects/any/memory"
        for folder, text, verdict in ((own, "the pick is in shots/", "keep"), (own, "hero: a-compare.png", "keep"), (other, "hero: a-compare.png", "keep")):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "x.md").write_text(text)
            self.assertEqual(self.verdict("shots")[0], verdict, text)
            (folder / "x.md").unlink()

    @mac
    def test_an_everyday_word_in_notes_does_not_lock_a_file(self):
        self.made("shots/home.png")
        memory, handoff = self.claude / "projects/any/memory/x.md", self.repo / "HANDOFF.md"
        memory.parent.mkdir(parents=True)
        memory.write_text("his home folder, and /shots/ of another project")
        self.assertEqual(self.verdict("shots")[0], "safe")
        memory.unlink()
        self.put("HANDOFF.md", "next: the home page")
        self.assertEqual(self.verdict("shots")[0], "ask")
        handoff.unlink()
        (self.repo / ".git/info/exclude").write_text("screenshots/\nrun-report/\n")
        for folder, verdict in (("screenshots", "ask"), ("run-report", "keep")):  # an everyday word, and a name
            self.made(f"{folder}/a-one.png")
            self.put("HANDOFF.md", f"next: take {folder} of the page")
            self.assertEqual(self.verdict(folder)[0], verdict)
            handoff.unlink()

    def test_a_file_that_cannot_be_searched_is_not_an_all_clear(self):
        self.made("shots/a.png")
        f = self.put("README.md", "see a.png")
        os.chmod(f, 0)
        self.assertIn("README.md could not be searched", self.verdict("shots")[1])
        os.chmod(f, 0o644)
        with mock.patch.object(leftovers.Mentions, "CHUNK", 5):  # a big file is read in pieces, and a name cut in two is still found
            self.assertEqual(self.verdict("shots")[0], "ask")

    @mac
    def test_recent_is_asked(self):
        self.made("shots/new.png", days=1)
        self.assertEqual(self.verdict("shots")[0], "ask")

    @mac
    def test_one_needed_file_does_not_drag_or_shield_its_neighbours(self):
        for n in "abc":
            self.made(f"{n}-frame.tmp.png")
        self.put("doc.md", "uses b-frame.tmp.png")
        got = self.scan()
        self.assertEqual([got[f"{n}-frame.tmp.png"]["verdict"] for n in "abc"], ["safe", "ask", "safe"])
        self.assertEqual(got["a-frame.tmp.png"]["id"], got["c-frame.tmp.png"]["id"])

    # What is never offered

    def test_protected_names_wherever_they_are(self):
        for rel in (".env", ".env.local", ".vercel/project.json", "tmp/data.sqlite", "tmp/data.sqlite-wal", "tmp/cert.pem", "CLAUDE.local.md", ".claude/settings.local.json",
                    "shots/deep/secrets/key.txt", "Handoff notes.md", "tmp/scene.blend", "tmp/id_ed25519", "tmp/deploy_key", "tmp/release.jks", "tmp/AuthKey_ABC.p8",
                    "tmp/.npmrc", "tmp/service-account.json", "tmp/token.json", "tmp/terraform.tfstate", "tmp/prod-backup.sql", "tmp/store.db3", "tmp/logo.ai",
                    "tmp/analysis.ipynb"):
            self.made(rel)
        self.assertEqual(self.scan(), {})

    def test_more_private_files_and_creative_work(self):
        for name in ("passwords.txt", "recovery-codes.txt", "seed-phrase.txt", "wallet.json", "auth.json", "cookies.txt", "kubeconfig.yaml", "prod.pgdump", "data.rdb",
                     "data.realm", "backup.zip", "checkpoint.pt", "model.safetensors", "song.aup3", "art.kra", "art.xcf", "scene.c4d", "film.fcpxml", "beat.flp", "budget.xlsx"):
            self.made(f"tmp/{name}")
        self.assertEqual(self.scan(), {})
        self.assertIn("20 protected files", self.run_("scan", self.repo)[1])

    def test_ordinary_names_that_only_look_private(self):
        names = ("tokens.css", "tokenizer.json", "secretary.png", "monkey.txt", "old.bak")
        for name in names:
            self.made(f"tmp/{name}")
        self.assertEqual(set(self.scan()), {"tmp"})

    def test_secrets_by_more_names_and_by_content(self):
        for name in ("prod.env", "secrets.env", "apikey.txt", "apikeys.json", "api-keys", "aws-credentials", "passwords", "tokens", "mysecrets.txt", "vault.txt", "mnemonic.txt",
                     "wg0.conf", "2fa.txt", "logins.csv", "env.txt", "login.har", "session.jwt", "inbox.mbox", "raw.dng"):
            self.made(f"tmp/{name}")
        self.assertEqual(self.scan(), {})
        for text in ("x" * 9000 + "-----BEGIN RSA PRIVATE KEY-----", "key = AKIA" + "ABCD1234EFGH5678", "ASIA" + "ABCD1234EFGH5678", "ghp_" + "a" * 36, "github_pat_" + "A1" * 20,
                     "sk-or-v1-" + "a" * 64, "sk-proj-" + "A1b" * 20, "rk_live_" + "a" * 24, "AIza" + "B" * 35, "glpat-" + "a" * 20, "hf_" + "a" * 34, "npm_" + "a" * 36,
                     "xapp-1-" + "A" * 30, "postgres://app:" + "hunter22" + "@db.example.com/app", "x" * 5_100_000 + " AKIA" + "ABCD1234EFGH5678",
                     "redis://:" + "hunter22" + "@cache.example.net", "postgresql+asyncpg://app:" + "hunter22" + "@db.internal/app",
                     "postgres://app:%40" + "hunter22" + "@db.internal/app", "postgres://app:" + "hunter22" + "@host.internal/app"):
            self.made("shots/notes.txt2", text=text)
            self.assertEqual(self.verdict("shots")[0], "keep", text[-60:])
        self.made("shots/notes.txt2", text="postgres://postgres:postgres@localhost/app, postgres://user:password@db/app, postgres://app:$DB_PASSWORD@db/app, postgres://app:${PW}@db/app, https://x.com:443/@me, risk-or-reward, task-proj-1 " * 60)  # nobody's secret
        self.assertNotEqual(self.verdict("shots")[0], "keep")
        self.made("shots/notes.txt2", text="no private key is committed" * 200)
        self.assertNotEqual(self.verdict("shots")[0], "keep")

    @mac
    def test_data_and_models_are_asked_about(self):
        for name in ("model.pkl", "weights.npy", "train.jsonl", "customers.csv"):
            self.made(f"tmp/{name}")
            self.assertIn("slow or impossible to make again", self.verdict("tmp")[1], name)
            (self.repo / "tmp" / name).unlink()

    def test_a_private_key_alone_in_a_folder(self):
        self.put("tmp/server", text="x" * 3000 + "-----BEGIN OPENSSH PRIVATE KEY-----")
        self.said("Bash", 9, command="ssh-keygen -N '' -f tmp/server")
        self.assertEqual(self.verdict("tmp"), ("keep", "server holds a private key or an access token"))

    def test_a_private_key_by_any_name(self):
        self.made("tmp/server.txt", text="-----BEGIN OPENSSH PRIVATE KEY-----\nabc")
        self.made("tmp/sub/x.txt")
        self.assertIn("private key", "; ".join(self.scan()["tmp/server.txt"]["why"]))

    def test_protected_files_inside_build_folders(self):
        with mock.patch.object(leftovers, "BIG_REBUILD", 1):
            for rel in ("output/final.prproj", "build/.env", "dist/data.sqlite"):
                self.put(rel)
            self.assertEqual(self.scan(), {})

    def test_a_protected_file_saves_itself_not_its_folder(self):
        self.made(".vercel/project.json")
        self.made(".vercel/log.txt")
        self.assertEqual(list(self.scan()), [".vercel/log.txt"])

    def test_tracked_files_are_never_looked_at(self):
        self.said("Write", 9, file_path=str(self.repo / "src/app.js"), content="…")
        self.assertEqual(self.scan(), {})

    def test_a_file_named_like_a_build_folder_does_not_stop_the_scan(self):
        for name in ("output", "vendor", "node_modules"):
            self.put(name, days=9)
        self.made("shots/a.png")
        got = self.scan()
        self.assertEqual(got["shots"]["verdict"], "safe" if sys.platform == "darwin" else "ask")  # the rest of the project is still checked
        self.assertEqual({got[n]["verdict"] for n in ("output", "vendor", "node_modules")}, {"ask"})  # judged like any other file

    def test_a_word_stands_alone_exactly_as_the_pattern_says(self):
        for word, text in (("home", "a home."), ("home", "homes"), ("home", "my-home"), ("home", "home_2 home"), ("home", "ohome home"), ("é1", "é1é1 (é1)"),
                           ("a.b", "xa.b a.bc"), ("aa", "aaa"), ("-x", "a-x -x"), ("x", "x"), ("x", "")):
            wanted = re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text) is not None
            self.assertEqual(leftovers.stands_alone(word, text), wanted, (word, text))

    def test_a_repo_inside_is_kept(self):
        self.made("shots/clone/a.txt")
        sh("git", "init", "-q", self.repo / "shots/clone")
        self.assertEqual({i["verdict"] for i in self.scan().values()}, {"keep"})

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
            got = self.scan()
            self.assertEqual({k: v["verdict"] for k, v in got.items()}, {"dist": "ask"})
            self.assertIn("contents not checked", got["dist"]["why"][0])
            for f in ("HEAD", "index", "logs/HEAD"):
                os.utime(self.repo / ".git" / f, (time.time() - 30 * DAY,) * 2)
            self.assertEqual(set(self.scan()), {"dist", "node_modules"})

    def test_several_named_folders_are_all_looked_at(self):
        for rel in ("tmp/a.txt", "shots/b.png", "output/c.txt"):
            self.made(rel)
        self.assertEqual(set(self.scan(self.repo / "shots", self.repo / "tmp")), {"shots", "tmp"})

    @mac
    def test_nothing_is_listed_twice(self):
        """git names a folder that holds only ignored files, and the files in it as well."""
        for rel in ("feat/one.tmp.png", "feat/two.tmp.png"):
            self.made(rel)
        got = self.scan()
        self.assertEqual((set(got), got["feat"]["verdict"]), ({"feat"}, "safe"), got["feat"]["why"])
        self.assertIn("1 of 1 done", self.run_("clean", "leftovers:safe")[1])
        self.made("feat/one.tmp.png")
        self.made("feat/idea.ts")  # one that git does not ignore
        self.assertEqual(self.scan()["feat"]["verdict"], "ask")

    def test_only_the_named_folder_is_looked_at(self):
        self.made("tmp/a.png")
        self.made("shots/b.png")
        self.assertEqual(set(self.scan(self.repo / "shots")), {"shots"})

    def test_a_repo_of_the_whole_home_folder_is_left_alone(self):
        sh("git", "init", "-q", self.home)
        sh("git", "commit", "-q", "--allow-empty", "-m", "x", cwd=self.home)
        (self.home / "Documents").mkdir()
        (self.home / "Documents/letter.txt").write_text("x" * 3000)
        self.assertIn("almost everything in it is yours", self.run_("scan", self.home / "Documents")[1])

    # Other sessions

    def test_a_project_another_session_is_in_is_skipped(self):
        self.made("shots/a.png")
        for where in (self.repo, self.repo / "src", self.repo.parent):
            with mock.patch.object(guard.Guard, "_live", lambda g, w=where: ({sid(1): str(w), sid(99): "/"}, [], [])):
                self.assertEqual(self.scan(), {}, where)
                self.assertIn("another session is working there", self.run_("scan", self.repo)[1])

    def test_a_file_a_session_elsewhere_talks_about_is_kept(self):
        self.made("shots/a.png")
        chat = self.claude / f"projects/other/{sid(5)}.jsonl"
        chat.parent.mkdir()
        chat.write_text(f"open {self.repo}/shots/a.png")
        with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(5): "/elsewhere", sid(99): "/"}, [], [])):
            self.assertIn("a running session talks about it", self.verdict("shots")[1])

    def test_a_session_elsewhere_that_names_it_the_short_way(self):
        self.made("shots/a-one.png")
        chat = self.claude / f"projects/other/{sid(5)}.jsonl"
        chat.parent.mkdir()
        chat.write_text(f"cd {self.repo} && open shots/a-one.png")
        with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(5): "/elsewhere", sid(99): "/"}, [], [])):
            self.assertIn("a running session talks about it", self.verdict("shots")[1])

    def test_every_way_a_session_elsewhere_writes_it(self):
        chat = self.claude / f"projects/other/{sid(5)}.jsonl"
        chat.parent.mkdir()
        for name, text in (("a-one.png", f"in {self.repo}\na-one.png is next"), ("a-one.png", "open ~/code/app/shots/a-one.png"), ("a-one.png", "open $HOME/code/app/shots/a-one.png"),
                           ("my one.png", f"open '{self.repo}/shots/my one.png'"), ("a@2x.png", f"open {self.repo}/shots/a@2x.png"), ("a-one.png", f"rsync {self.repo}/shots/ x"), ("a-one.png", f"{self.repo}/shots/a-one.png " + "x" * 250_000)):
            with self.subTest(text[:60]):
                self.made(f"shots/{name}")
                chat.write_text(json.dumps(dict(type="user", message=dict(content=text)), separators=(",", ":")))
                with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(5): "/elsewhere", sid(99): "/"}, [], [])):
                    self.assertIn("a running session talks about it", self.verdict("shots")[1])
                shutil.rmtree(self.repo / "shots")

    def test_a_session_elsewhere_that_names_the_folder_above(self):
        self.made("shots/cards/ace-one.txt")
        chat = self.claude / f"projects/other/{sid(5)}.jsonl"
        chat.parent.mkdir()
        for text, kept in ((f"cp -r {self.repo}/shots/* x", True), ("rsync ../app/shots/ x", True), (f"ls {self.repo}/shots/other", False), (f"cd {self.repo}", False)):
            chat.write_text(json.dumps(dict(type="user", message=dict(content=text)), separators=(",", ":")))
            with self.subTest(text), mock.patch.object(guard.Guard, "_live", lambda g: ({sid(5): str(self.home / "code/web"), sid(99): "/"}, [], [])):
                self.assertEqual("a running session talks about it" in self.verdict("shots/cards")[1], kept)

    def test_a_program_started_with_a_relative_path(self):
        self.made("tmp/w.py")
        p = subprocess.Popen(["/bin/sleep", "30"], cwd=self.repo)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(99): "/"}, [], [(p.pid, "python3 tmp/w.py")])):
            self.assertEqual(self.verdict("tmp")[0], "keep")

    @mac
    def test_a_project_this_session_is_in_is_not_skipped(self):
        self.made("shots/a.png")
        with mock.patch.object(guard.Guard, "_live", lambda g: ({sid(99): str(self.repo)}, [], [])):
            self.assertEqual(self.verdict("shots")[0], "safe")

    @mac
    def test_keep_list(self):
        self.made("shots/a.png")
        keep = self.claude / "sweep/keep/x.txt"
        keep.parent.mkdir(parents=True)
        keep.write_text(f"nomove {self.repo}")
        self.assertEqual(self.verdict("shots")[0], "safe")
        keep.write_text(f"path {self.repo}")
        self.assertEqual(self.scan(), {})
        keep.write_text("path caf\u00e9 oops")
        self.assertEqual(self.verdict("shots")[0], "keep")

    # Cleaning

    def key(self, rel):
        return self.scan()[rel]["id"]

    def test_clean_moves_only_the_pick_and_leaves_git_as_it_was(self):
        a, b = self.made("shots/a.png"), self.made("tmp/b.txt")
        code, out = self.run_("clean", self.key("shots"))
        self.assertEqual((code, a.exists(), b.exists(), (self.trashed / "shots/a.png").exists()), (0, False, True, True), out)
        self.assertNotIn("WARNING", out)
        self.assertIn("shots", (self.claude / "declutter/log.jsonl").read_text())

    def test_anything_that_changed_after_the_scan_stays(self):
        changes = {"edited": lambda: self.put("shots/a.png", "y" * 3001), "a file added": lambda: self.put("shots/mine.png"),
                   "now mentioned": lambda: self.put("README.md", "![](shots/a.png)"), "added to git": lambda: sh("git", "add", "-f", "shots/a.png", cwd=self.repo)}
        for name, change in changes.items():
            with self.subTest(name):
                a = self.made("shots/a.png")
                key = self.key("shots")
                change()
                self.assertIn("NOT DONE", self.run_("clean", key)[1])
                self.assertTrue(a.exists())
                shutil.rmtree(self.repo / "shots")
                (self.repo / "README.md").unlink(missing_ok=True)

    def test_a_minute_passing_does_not_lose_a_group(self):
        now = time.time()
        for name, minutes in (("a", 29.4), ("b", 28.6)):
            self.put(f"{name}-one.tmp.png", days=minutes / 1440)
        key = self.key("a-one.tmp.png")
        self.assertEqual(key, self.key("b-one.tmp.png"))
        with mock.patch.object(guard.time, "time", lambda: now + 30):
            self.assertIn("1 of 1 done", self.run_("clean", key)[1])

    def test_a_repos_file_filter_is_never_run(self):
        trap = self.tmp / "ran"
        a = self.made("shots/a.png")
        sh("git", "config", "filter.z.clean", f"touch {trap}; cat", cwd=self.repo)
        (self.repo / ".git/info/attributes").write_text("* filter=z\n")
        os.utime(self.repo / "src/app.js")
        self.run_("clean", self.key("shots"))
        self.assertEqual((trap.exists(), a.exists()), (False, False))

    @mac
    def test_picking_it_by_name_is_not_a_wish_to_keep_it(self):
        a, project = self.made("shots/hero-b.png"), next((self.claude / "projects").glob("*/*.jsonl")).parent
        key, stamp = self.key("shots"), dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        answer = json.dumps(dict(type="user", timestamp=stamp, cwd=str(self.repo), message=dict(content="yes, hero-b.png can go")), separators=(",", ":"))
        (project / f"{sid(98)}.jsonl").write_text(answer)
        self.assertIn("NOT DONE", self.run_("clean", key)[1])  # another session: there it can mean anything
        (project / f"{sid(98)}.jsonl").rename(project / f"{sid(99)}.jsonl")
        self.assertIn("NOT DONE", self.run_("clean", "leftovers:safe")[1])  # "all the safe ones, but not hero-b.png"
        self.assertTrue(a.exists())
        self.assertIn("1 of 1 done", self.run_("clean", key)[1])

    @mac
    def test_keeping_one_file_of_a_picked_folder(self):
        a, b, project = self.made("shots/hero-a.png"), self.made("shots/hero-b.png"), next((self.claude / "projects").glob("*/*.jsonl")).parent
        key, stamp = self.key("shots"), dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        say = lambda text: (project / f"{sid(99)}.jsonl").write_text(json.dumps(dict(type="user", timestamp=stamp, cwd=str(self.repo), message=dict(content=text)), separators=(",", ":")))  # noqa: E731
        say("remove shots/ but keep hero-b.png")
        self.assertIn("NOT DONE", self.run_("clean", key)[1])
        self.assertTrue(a.exists() and b.exists())
        say("yes, delete hero-a.png and hero-b.png")
        with mock.patch.object(leftovers, "trash", lambda paths: []):
            self.assertIn("1 of 1 done", self.run_("clean", key)[1])
        say("remove shots/")
        self.assertIn("1 of 1 done", self.run_("clean", key)[1])

    def test_something_shown_as_kept_cannot_be_cleaned_later(self):
        a, note = self.made("shots/a.png"), self.put("HANDOFF.md", "a.png")
        key = self.key("shots")
        note.unlink()
        self.assertIn("refused", self.run_("clean", key)[1])
        self.assertTrue(a.exists())

    @mac
    def test_all_the_safe_ones_means_the_ones_that_were_printed(self):
        with mock.patch.object(leftovers, "ROWS", 2):
            for n in range(4):
                self.made(f"shots/set-{n}/frame-{n}.png")
            self.assertIn("2 smaller ones, not included", self.run_("scan", self.repo)[1])
        self.run_("clean", "leftovers:safe")
        self.assertEqual(len(list((self.repo / "shots").iterdir())), 2)

    def test_another_sessions_scan_does_not_change_the_pick(self):
        a = self.made("shots/a.png")
        self.scan()
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=sid(98)):
            self.assertEqual(self.run_("clean", "leftovers:safe")[0], 2)
        self.assertTrue(a.exists())

    def test_no_trash_tool_moves_nothing(self):
        a = self.made("shots/a.png")
        key = self.key("shots")
        with mock.patch.object(guard, "trash_tool", lambda: []):
            self.assertEqual(self.run_("clean", key)[0], 2)
        self.assertTrue(a.exists())

    def test_a_new_mention_is_news_even_if_only_a_number_differs(self):
        a, one = self.made("shots/a-one.png"), self.put("notes1.md", "a-one.png")
        key = self.key("shots")
        one.rename(self.repo / "notes2.md")
        self.assertIn("something new since the scan", self.run_("clean", key)[1])
        self.assertTrue(a.exists())

    def test_clean_works_from_another_folder(self):
        a, back = self.made("shots/a.png"), os.getcwd()
        try:
            os.chdir(self.repo)
            self.run_("scan", "shots")
            os.chdir("/")
            key = json.loads((self.claude / f"declutter/plans/{sid(99)}.json").read_text())["items"][0]["id"]
            out = self.run_("clean", key)[1]
        finally:
            os.chdir(back)
        self.assertFalse(a.exists(), out)
        self.assertIn("log.jsonl", out)

    def test_a_damaged_chat_does_not_stop_the_scan(self):
        self.made("tmp/a.txt")
        chat = next((self.claude / "projects").glob("*/*.jsonl"))
        chat.write_text('{"type":"tool_use"\n{"type":"assistant","timestamp":"2026-01-01T00:00:00Z","message":{"content":[{"type":"tool_use","id":1,"input":{"file_path":["a.txt"]}}]}}\n'
                        '{"type":"user","message":5}\n' + chat.read_text())
        self.assertIn("tmp", self.scan())

    def test_a_pipe_does_not_hang_the_scan(self):
        self.made("tmp/a.txt")
        os.mkfifo(self.repo / "tmp/pipe")
        self.assertEqual(self.verdict("tmp")[0], "ask")

    def test_a_folder_that_cannot_be_read_holds_up_only_itself(self):
        self.made("shots/a.png")
        self.put("tmp/db/x")
        (self.repo / "tmp/db").chmod(0)
        try:
            got = self.scan()
            self.assertIn("shots", got)
            self.assertNotIn("COULD NOT CHECK", self.run_("scan", self.repo)[1])
        finally:
            (self.repo / "tmp/db").chmod(0o755)

    def test_packages_without_a_list_cannot_be_promised_back(self):
        with mock.patch.object(leftovers, "BIG_REBUILD", 1), mock.patch.object(leftovers, "DORMANT", -1):
            self.put("node_modules/x/index.js")
            self.assertIn("nothing shows it could be installed again", self.verdict("node_modules")[1])
            self.put("package.json", "{}")
            self.assertIn("a fresh install downloads it again", self.verdict("node_modules")[1])

    def test_a_name_cannot_pass_for_another_row(self):
        self.made("shots\n  l0000000  9 GB  app/a\x1b[2J.txt")
        out = self.run_("scan", "--all", self.repo)[1]
        self.assertNotIn("\n  l0000000", out)
        self.assertNotIn("\x1b", out)

    def test_long_text_does_not_hang_the_scan(self):
        calls = leftovers.Calls({"hero-b.png", "my shot.png"}, {"shots"}, {"/x/app"})
        started = time.monotonic()
        for text in ("x" * 300_000, "/a" * 300_000, "~/" * 300_000, "(" * 300_000):
            calls._heard(text, "/")
        for command in ("<<a\n" * 20_000, "cat <<a b\n" * 20_000, "sed " * 25_000, "sed -" + "a" * 99_000, "a | " * 20_000, "x" * 9_000_000, "bash -c '" + "(" * 90_000 + " '", "x '" + "sed " * 24_000 + "'"):
            leftovers.outputs(command + " > tmp/a", "/x")
        leftovers.said_by_owner(dict(type="user", message=dict(content="<system-reminder>" * 50_000)))
        for text in (b"x" * 5_000_000, b"-----BEGIN " * 400_000, b"://" * 1_500_000, b"sk-" * 1_500_000, b"SG." + b"a" * 5_000_000, b"://a" * 1_000_000):
            leftovers.secret_in(text)
        self.assertLess(time.monotonic() - started, 60)

    @mac
    def test_many_files_and_many_pasted_paths_stay_quick(self):
        for n in range(150):
            self.put(f"tmp/out-{n}.txt")
        self.said("Bash", 9, command="; ".join(f"node x.mjs --out tmp/out-{n}.txt" for n in range(150)))
        project = next((self.claude / "projects").glob("*/*.jsonl")).parent
        (project / f"{sid(7)}.jsonl").write_text("\n".join(json.dumps(dict(type="user", cwd=f"/other/{n}", message=dict(content=f"see /other/{n}/tmp/ and tmp/ there")), separators=(",", ":")) for n in range(4000)))
        started = time.monotonic()
        self.assertEqual(self.verdict("tmp")[0], "safe", self.verdict("tmp")[1])
        self.assertLess(time.monotonic() - started, 20)

    def test_a_large_project_stays_quick(self):
        for n in range(1500):
            (self.repo / f"src/m{n}.js").write_text(f"import './m{n + 1}'\n" * 60)
        for n in range(80):
            self.made(f"shots/my set {n}/pic {n}.png")
        started = time.monotonic()
        self.scan()
        self.assertLess(time.monotonic() - started, 20)

    def test_failures_are_told(self):
        with mock.patch.object(leftovers, "untracked", side_effect=RuntimeError("git could not list its files")):
            out = self.run_("scan", self.repo)[1]
        self.assertIn("COULD NOT CHECK", out)
        self.assertNotIn("Nothing to clean", out)


if __name__ == "__main__":
    unittest.main()
