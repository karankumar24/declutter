#!/usr/bin/env python3
"""leftovers: files earlier Claude sessions left in projects, with proof of who made them and whether anything needs them.

  leftovers.py scan  [FOLDER...] [--all] [--json]   look, change nothing, save a plan. No folder: every project Claude worked in
  leftovers.py clean ID...                          prove each picked item again, then move it to the Trash

Only files git does not track are ever looked at. "safe": Claude made it, nothing mentions it, and it has been quiet.
"ask": one of those could not be shown. "keep": in use or protected; clean refuses it.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # python3 -I leaves the script's own folder out
import guard  # noqa: E402
from guard import DAY, PLAN_HOURS, Guard, ago, claude_dir, git, inside, item, judge, objection, short, size, trash, tree, worked_in, write_private  # noqa: E402

DORMANT = 14         # days a project must be quiet before its installed packages are worth asking about
QUIET = 3            # days without a change before a file counts as finished with
MADE_WITHIN = 1800   # seconds between a command that names a file and the file appearing
BIG_REBUILD = 50e6   # bytes; smaller build output is not worth a question

# Never offered, whatever the proof: secrets, settings, notes for the next session, data.
PROTECTED = re.compile(
    r"(?:^|/)(?:\.env[^/]*|[^/]*\.(?:pem|key|p12|keystore|sqlite3?|db|prproj|blend|psd|fig)|\.git|\.claude|\.vscode|\.idea|\.husky|\.githooks"
    r"|[^/]*hand-?off[^/]*|memory|CLAUDE[^/]*\.md|AGENTS\.md|project\.json|\.sweep-keep|\.direnv|\.envrc|credentials[^/]*|secrets?[^/]*)(?:/|$)", re.I)
# Made again by a command. Worth asking about when big, because getting it back costs time or a download.
REBUILT = {"node_modules": "reinstall", ".venv": "reinstall", "venv": "reinstall", "Pods": "reinstall", "vendor": "reinstall",
           **dict.fromkeys((".next", ".nuxt", ".svelte-kit", "dist", "build", "out", "output", "target", ".turbo", ".cache", ".parcel-cache",
                            "coverage", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "DerivedData", ".gradle", "static-build",
                            "graphify-out"), "build")}


def projects(folders):
    """Repos to look in: the given folders, or everywhere Claude has worked."""
    found = {}
    for f in folders or [w for w in worked_in() if "/scratch-workspaces/" not in w]:  # those belong to the Claude app
        f = os.path.realpath(os.path.expanduser(f))
        if not os.path.isdir(f):
            if folders:
                raise SystemExit(f"{f} is not a folder")
            continue
        top, ok = git(f, "rev-parse", "--show-toplevel")
        below = [] if ok else [e.path for e in os.scandir(f) if e.is_dir(follow_symlinks=False) and os.path.exists(e.path + "/.git")]
        for repo in [top] if ok else below or [f]:
            found[os.path.realpath(repo)] = ok or bool(below)
    return found


def quiet_for(g, repo):
    """Seconds since git last did anything in repo."""
    common, _ = git(repo, "rev-parse", "--path-format=absolute", "--git-dir")
    marks = [os.path.join(common, n) for n in ("HEAD", "index", "logs/HEAD", "FETCH_HEAD")]
    return g.now - max([os.path.getmtime(m) for m in marks if os.path.exists(m)], default=g.now)


def untracked(repo):
    """Every path git does not track, folders kept whole where nothing protected is inside them."""
    out = []
    for extra in ((), ("--ignored",)):
        listing, ok = git(repo, "ls-files", "-z", "--others", "--exclude-standard", "--directory", *extra)
        if not ok:
            raise RuntimeError("git could not list its files")
        out += [x for x in listing.split("\0") if x]
    todo, units = list(dict.fromkeys(out)), []
    while todo:
        rel = todo.pop().rstrip("/")
        full = os.path.join(repo, rel)
        if PROTECTED.search(rel) or os.path.islink(full):
            continue
        if not os.path.isdir(full) or os.path.basename(rel) in REBUILT or os.path.exists(full + "/.git"):
            units.append(rel)
            continue
        kids = [f"{rel}/{n}" for n in os.listdir(full)]
        if any(PROTECTED.search(os.path.relpath(os.path.join(d, n), repo)) for d, ds, fs in os.walk(full) for n in (*ds, *fs)):
            todo += kids  # something inside is protected, so the folder cannot go as one
        elif any(os.path.isdir(os.path.join(repo, k)) for k in kids):
            todo += kids  # judge each subfolder by itself: one may be in use while its neighbour is not
        elif kids:
            units.append(rel)
    return units


class Maker:
    """What Claude's own tool calls say about a file. A chat also holds listings of files Claude only saw, so only calls count."""

    def __init__(self, repo):
        self.repo, self.calls = repo, []
        root = claude_dir() / "projects"
        for project in root.glob("*") if root.is_dir() else ():
            chats = list(project.glob("*.jsonl"))
            if chats and self._about(project, chats):
                for f in (*chats, *project.glob("*/subagents/**/*.jsonl")):
                    self._read(f)

    def _about(self, project, chats):
        """Whether sessions of this chat folder worked in the repo. The folder name is the path with odd letters as dashes."""
        coded = re.sub(r"[^A-Za-z0-9]", "-", self.repo)
        if project.name == coded or project.name.startswith(coded + "-"):
            return True
        needle = json.dumps(self.repo)[1:-1].encode()
        return any(needle in line for f in chats for line in self._lines(f) if b'"tool_use"' in line)

    @staticmethod
    def _lines(f):
        try:
            with open(f, "rb") as lines:
                yield from lines
        except OSError:
            return

    def _read(self, f):
        for line in self._lines(f):
            if b'"tool_use"' not in line:
                continue
            try:
                d = json.loads(line)
                when = dt.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
                blocks = [b for b in d["message"]["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            for b in blocks:
                call = b.get("input") or {}
                path = call.get("file_path") or call.get("notebook_path")
                if b.get("name") in ("Write", "NotebookEdit") and path:
                    self.calls.append((when, "wrote", os.path.realpath(path)))
                elif isinstance(call.get("command"), str):
                    self.calls.append((when, "ran", call["command"]))

    def proof(self, rel):
        """(made by Claude, in words). Claude wrote the file, or ran a command that names it just before it appeared. In a
        folder every file needs that proof, because someone may have put their own file next to Claude's."""
        full = os.path.join(self.repo, rel)
        if not os.path.isdir(full):
            return self._one(rel, self._runs(rel))
        folder_runs, strangers, last = self._runs(rel), [], ""
        files = [os.path.relpath(os.path.join(d, n), self.repo) for d, _, names in os.walk(full) for n in names if n != ".DS_Store"]
        for f in files:
            made, words = self._one(f, folder_runs)
            if not made and not (made := (more := self._one(f, self._runs(f)))[0]):
                strangers.append(os.path.basename(f))
            last = words if made and not last else last or (more[1] if made else "")
        if strangers:
            return False, f"nothing shows Claude made {len(strangers)} of its {len(files)} files: {', '.join(strangers[:3])}"
        return True, last

    def _runs(self, rel):
        """When Claude ran commands that name this path. "old-report.md" does not name "report.md"."""
        name = os.path.basename(rel)
        word = "|".join(re.escape(w) for w in ({rel, name} if len(name) > 5 else {rel}))
        named = re.compile(rf"(?<![\w.-])(?:{word})(?![\w-])")
        return [when for when, how, text in self.calls if how == "ran" and (rel in text or name in text) and named.search(text)]

    def _one(self, rel, runs):
        full = os.path.join(self.repo, rel)
        try:
            st = os.lstat(full)
        except OSError:
            return False, "it vanished while we looked"
        born = getattr(st, "st_birthtime", st.st_mtime)
        for when, how, text in self.calls:
            if how == "wrote" and text == os.path.realpath(full):
                return True, f"Claude wrote it on {time.strftime('%b %-d', time.localtime(when))}"
        for when in runs:
            if -60 <= born - when <= MADE_WITHIN:
                return True, f"a command Claude ran on {time.strftime('%b %-d', time.localtime(when))} made it"
        if runs:
            return False, "Claude's commands mention it, but nothing shows Claude made it"
        if any(how == "ran" and 0 <= born - when <= 120 for when, how, _ in self.calls):
            return False, "it appeared while Claude was working here, but no command names it"
        return False, "nothing shows Claude made it; it may be yours"


def mentions(g, repo, rel):
    """(hard, soft): notes for the next session that name it, and project files that do."""
    full = os.path.join(repo, rel)
    needle = rel if os.path.isdir(full) or len(os.path.basename(rel)) < 6 else os.path.basename(rel)
    hard, soft = [], []
    notes = [p for p in Path(repo).glob("*") if re.search(r"hand-?off", p.name, re.I)]
    for note in notes:
        for f in ([note] if note.is_file() else [p for p in note.rglob("*.md")]):
            try:
                if needle in f.read_text(errors="replace"):
                    hard.append(f"a handoff names it ({f.relative_to(repo)})")
                    break
            except OSError:
                hard.append("a handoff could not be read")
                break
    memory = g.named_in_memory(needle)
    if memory:
        hard.append(f"Claude's memory names it ({memory.name})")
    found, _ = git(repo, "grep", "-lIF", "--untracked", "--exclude-standard", "-e", needle)
    users = [f for f in found.splitlines() if not inside(os.path.join(repo, f), full) and not os.path.basename(f).endswith("ignore")]
    if users:
        soft.append("named in " + ", ".join(users[:3]) + (f" and {len(users) - 3} more files" if len(users) > 3 else ""))
    return hard, soft


def look(folders):
    """(items, skipped projects, what could not be checked)."""
    g, items, skipped = Guard(), [], []
    for repo, is_git in projects(folders).items():
        others = [c for s, c in g.live.items() if s != g.self_id] + g.unrecorded
        if any(c and (inside(c, repo) or inside(repo, c)) for c in others):
            skipped.append((repo, "another session is working there"))
        elif not is_git:
            skipped.append((repo, "not a git repo, so nothing shows which files belong to it"))
        elif any(inside(repo, k) for k in g.kept("path")):
            skipped.append((repo, "on your keep list"))
        else:
            try:
                items += find(g, repo)
            except Exception as e:  # noqa: BLE001 - whatever went wrong, the owner must hear that this project was not checked
                g.unchecked.append(f"{short(repo)} ({type(e).__name__}: {e})")
    return items, skipped, list(dict.fromkeys(g.unchecked))


def find(g, repo):
    maker, loose, out = None, {}, []
    for rel in untracked(repo):
        full = os.path.join(repo, rel)
        total, newest, blocked = tree(full)
        if not total:
            continue
        kind = REBUILT.get(os.path.basename(rel)) if os.path.isdir(full) else None
        if kind and (total < BIG_REBUILD or (kind == "reinstall" and quiet_for(g, repo) < DORMANT * DAY)):
            continue
        hard, soft, proof = g.holds(full), [], []
        if blocked:
            hard.append("parts of it cannot be read")
        if guard.find(full, {".git"}) if os.path.isdir(full) else False:
            hard.append("a git repo is inside")
        if kind:
            soft.append("comes back with a fresh install, which downloads it again" if kind == "reinstall" else "comes back with the next build")
        else:
            maker = maker or Maker(repo)
            made, words = maker.proof(rel)
            (proof if made else soft).append(words)
            notes, users = mentions(g, repo, rel)
            hard += notes
            soft += users
        if g.now - newest < QUIET * DAY:
            soft.append(f"changed {ago(g.now - newest)} ago")
        verdict, why = judge(hard, soft, [*proof, "nothing mentions it", f"unchanged for {ago(g.now - newest)}"])
        row = dict(rel=rel, full=full, bytes=total, verdict=verdict, why=why)
        if os.path.isdir(full):
            out.append(unit(repo, [row]))
        else:  # loose files of one kind in one folder are one decision
            key = (os.path.dirname(rel), os.path.splitext(rel)[1].lower(), verdict, tuple(re.sub(r"[\d.]+|on \w+ ", "#", w) for w in why))
            loose.setdefault(key, []).append(row)
    return out + [unit(repo, rows) for rows in loose.values()]


def unit(repo, rows):
    rows.sort(key=lambda r: r["rel"])
    first = rows[0]
    folder, ext = os.path.dirname(first["rel"]), os.path.splitext(first["rel"])[1]
    title = first["rel"] if len(rows) == 1 else f"{len(rows)} {ext or 'plain'} files in {folder or 'the top folder'}"
    return item("leftovers", "|".join(r["full"] for r in rows), first["verdict"], f"{os.path.basename(repo)}: {title}", first["why"],
                bytes=sum(r["bytes"] for r in rows), repo=repo, paths=[r["full"] for r in rows],
                detail=", ".join(os.path.basename(r["rel"]) for r in rows[:6]) + (" …" if len(rows) > 6 else "") if len(rows) > 1 else "")


def state(name):
    return claude_dir() / "declutter" / name


def scan(args):
    items, skipped, unchecked = look(args.folders)
    items.sort(key=lambda i: (("safe", "ask", "keep").index(i["verdict"]), -i["bytes"]))
    plan = dict(made=time.time(), folders=args.folders, items=items, skipped=skipped, unchecked=unchecked)
    write_private(state("plan.json"), json.dumps(plan))
    if args.json:
        print(json.dumps(plan, indent=1))
        return 0
    for verdict, title in (("safe", "Claude made these and nothing needs them  (all: leftovers:safe)"), ("ask", "Ask about these")):
        rows = [i for i in items if i["verdict"] == verdict]
        if rows:
            print(f"{title}: {size(sum(i['bytes'] for i in rows))}")
        for i in rows if args.all else rows[:25]:
            print(f"  {i['id']}  {size(i['bytes'])}  {i['title']}\n        " + "; ".join(i["why"]) + (f"\n        {i['detail']}" if i["detail"] else ""))
        if len(rows) > 25 and not args.all:
            print(f"        and {len(rows) - 25} smaller ones (--all shows them)")
    kept = [i for i in items if i["verdict"] == "keep"]
    if kept:
        print(f"Kept: {len(kept)}" + ("" if args.all else " (--all shows why)"))
        for i in kept if args.all else ():
            print(f"  {i['title']}: {'; '.join(i['why'])}")
    for repo, why in skipped:
        print(f"Skipped {short(repo)}: {why}")
    for u in unchecked:
        print(f"COULD NOT CHECK: {u}")
    if not [i for i in items if i["verdict"] != "keep"] and not unchecked:
        print("Nothing to clean in the projects that were checked.")
    return 0


def clean(args):
    plan = guard.load_plan(state("plan.json"))
    if not plan:
        print(f"No scan from the last {PLAN_HOURS} hours. Scan, show the owner what it found, then clean what they pick.", file=sys.stderr)
        return 2
    picked, stranger = guard.pick(plan, args.ids)
    if stranger:
        print(f"{stranger} is not in the last scan. Nothing was moved.", file=sys.stderr)
        return 2
    if not guard.trash_tool():
        print("This machine has no Trash command, so nothing was moved. Needs macOS 15, or gio or trash-cli on Linux.", file=sys.stderr)
        return 2
    repos = sorted({i["repo"] for i in picked.values()})
    before = {r: git(r, "status", "--porcelain", "--untracked-files=no") for r in repos}
    fresh = {i["id"]: i for i in look(repos)[0]}
    good = freed = 0
    for key, was in picked.items():
        outcome = objection(was, fresh.get(key))
        if not outcome:
            left = trash(was["paths"])
            outcome = f"{len(left)} of {len(was['paths'])} could not be moved" if left else "in the Trash"
        done = outcome == "in the Trash"
        good, freed = good + done, freed + (was["bytes"] if done else 0)
        print(f"{'done' if done else 'NOT DONE'}  {key}  {was['title']}: {outcome}")
        guard.record(state("log.jsonl"), dict(when=time.strftime("%Y-%m-%d %H:%M:%S"), what=was["title"], paths=was["paths"], why=was["why"], outcome=outcome))
    for r in repos:
        if git(r, "status", "--porcelain", "--untracked-files=no") != before[r]:
            print(f"WARNING: tracked files in {short(r)} changed while this ran. Nothing here touches tracked files; check what else is working there.")
    print(f"\n{good} of {len(picked)} done, {size(freed)}. Space comes back when the Trash is emptied.")
    return 0


def main(argv=None):
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    p = sub.add_parser("scan")
    p.add_argument("folders", nargs="*")
    p.add_argument("--all", action="store_true", help="show every row, and what was kept and why")
    p.add_argument("--json", action="store_true")
    sub.add_parser("clean").add_argument("ids", nargs="+", metavar="ID", help="ids from the last scan, or leftovers:safe")
    args = ap.parse_args(argv)
    os.nice(10)
    return scan(args) if args.do == "scan" else clean(args)


if __name__ == "__main__":
    sys.exit(main())
