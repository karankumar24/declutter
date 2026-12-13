#!/usr/bin/env python3
"""leftovers: files earlier Claude sessions left in projects, with proof of who made them and whether anything needs them.

  leftovers.py scan  [FOLDER...] [--all] [--json]   look, change nothing, save a plan. No folder: every project Claude worked in
  leftovers.py clean ID...                          prove each picked item again, then move it to the Trash

Only files git does not track are ever looked at. "safe": git ignores it, Claude made it, nothing in the project mentions it, and
it has been quiet. "ask": one of those could not be shown. "keep": in use or protected; clean refuses it.
"""
import argparse
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import re
import sys
import time
import zipfile
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # python3 -I leaves the script's own folder out
import guard  # noqa: E402
from guard import DAY, PLAN_HOURS, Guard, ago, claude_dir, fingerprint, git, home, inside, inside_text, item, judge, objection, run, same_name, short, size, trash, tree, worked_in  # noqa: E402

DORMANT = 14         # days a project must be quiet before its installed packages are worth asking about
QUIET = 3            # days without a change before a file counts as finished with
SLACK = 2            # seconds; file times and chat times come from different clocks
BIG_REBUILD = 50e6   # bytes; smaller build output is not worth a question
ROWS = 25            # rows printed per verdict without --all

# Never offered, whatever the proof: secrets, settings, notes for the next session, databases, archives, and work files of creative apps.
_PRIVATE = r"tokens?|secrets?|passwords?|passwd|credentials?|recovery|seed|wallet|cookies?|auth|kubeconfig|keys?|backup|service[_-]?account"
PROTECTED = re.compile(
    r"(?:^|/)(?:\.env[^/]*|\.dev\.vars|\.mcp\.json|\.(?:npmrc|netrc|pypirc|htpasswd|pgpass|envrc|direnv|git|claude|vscode|idea|husky|githooks|sweep-keep)"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)[^/]*|[^/]*(?:deploy|private|secret|signing)[_-]?key[^/]*|AuthKey_[^/]*|secrets?|credentials?"
    r"|(?:[^/]*[^a-z/])?(?:" + _PRIVATE + r")(?:[^a-z/][^/]*)?\.(?:json|txt|ya?ml|toml|ini|cfg|csv|md)"
    r"|[^/]*hand-?off[^/]*|memory|graphify-out|CLAUDE[^/]*\.md|AGENTS\.md|project\.json"
    r"|[^/]*\.(?:pem|key|p8|p12|pfx|ppk|jks|keystore|gpg|asc|kdbx|ovpn|mobileprovision|cer|crt|tfstate|tfvars)(?:\.[^/]*)?"
    r"|[^/]*\.(?:sql|dump|pgdump|rdb|realm|parquet|db\d?|sqlite\d?|duckdb)(?:-(?:wal|shm|journal))?"
    r"|[^/]*\.(?:zip|tar|tgz|gz|bz2|xz|zst|7z|rar|dmg|iso|pt|pth|ckpt|safetensors|onnx|gguf|h5|npz)"
    r"|[^/]*\.(?:ipynb|docx?|xlsx?|pptx?|pages|numbers|prproj|aep|drp|fcpbundle|fcpxml|blend\d?|c4d|max|m[ab]|psd|psb|ai|sketch|fig|xd|indd|afdesign|afphoto|kra|xcf"
    r"|logicx|als|band|flp|ptx|aup3|photoslibrary))(?:/|$)", re.I)
PACKAGES = {"node_modules", ".venv", "venv", "Pods"}
CACHES = {".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "DerivedData", ".gradle"}
BUILDS = {"dist", "build", "out", "output", "target", "vendor", "coverage", ".cache", "static-build"}  # or somebody's real work
# What shows that a command made a file: the file is its output. Merely naming it proves nothing: it may have read it, waited for it,
# copied it or changed it. {} is the file's name, with whatever path stands before it.
OUTPUT = r"""(?:(?<![0-9&<=-])>{{1,2}}\s*|\btee\s+(?:-a\s+)?|\s-o\s*|\s--?(?:o|out|output|outfile|outdir|dest|save|screenshot)[\w-]*[=\s]\s*)["']?(?:[^\s"'=]*/)?{}"""
BRINGS = re.compile(r"(?:^|[\s;&|(`'\"/])(?:cp|mv|ln|install|rsync|ditto|scp|pbpaste|unzip|tar|gunzip|gzip|zcat|7z|rclone|curl|wget|aws|gsutil|dd|sort|base64|openssl"
                    r"|yt-dlp|git|gh)(?=\s|$)|\bcat\s+[^<>|;&\n]*[^<>|;&\s]\s*>|(?:^|\s)(?:perl|sed|ruby)\s[^|;]*-\w*i|shutil|copyfile", re.I)
YOURS = re.compile(r"^(?:IMG|DSC|DSCN|PXL|MVI|GOPR|VID)[_-]?\d|^(?:Screenshot|Screen Shot|Screen Recording|Photo|Scan|WhatsApp) |^CleanShot ", re.I)  # named by a camera or the Mac


def projects(folders):
    """({repo: folders inside it to look at}, [(folder, why it was skipped)]). No folders given: everywhere Claude has worked."""
    found, skipped = {}, []
    for f in folders or [w for w in worked_in() if "/scratch-workspaces/" not in w]:  # those belong to the Claude app
        f = os.path.realpath(os.path.expanduser(f))
        if not os.path.isdir(f):
            if folders:
                skipped.append((f, "not a folder"))
            continue
        top, ok = git(f, "rev-parse", "--show-toplevel")
        if ok:
            found.setdefault(os.path.realpath(top), []).append(f if folders else top)
            continue
        try:
            below = [e.path for e in os.scandir(f) if e.is_dir(follow_symlinks=False) and os.path.exists(e.path + "/.git")]
        except OSError:
            skipped.append((f, "cannot be read"))
            continue
        for repo in below:
            found.setdefault(os.path.realpath(repo), []).append(repo)
        if not below:
            skipped.append((f, "not a git repo, so nothing shows which files belong to it"))
    return found, skipped


def quiet_for(g, repo):
    """Seconds since git last did anything in repo."""
    folder, _ = git(repo, "rev-parse", "--path-format=absolute", "--git-dir")
    marks = [os.path.join(folder, n) for n in ("HEAD", "index", "logs/HEAD", "FETCH_HEAD")]
    return g.now - max([os.path.getmtime(m) for m in marks if os.path.exists(m)], default=g.now)


def untracked(repo, spots):
    """({path git does not track: whether git ignores it}, how many protected ones were passed over). Folders are kept whole where
    nothing in them is protected."""
    todo, guarded_count = {}, 0
    for ignored in (False, True):
        listing, ok = git(repo, "ls-files", "-z", "--others", "--exclude-standard", "--directory", *(["--ignored"] if ignored else []))
        if not ok:
            raise RuntimeError("git could not list its files")
        todo.update((x.rstrip("/"), ignored) for x in listing.split("\0"))  # in both lists: all that is in it is ignored
    todo.pop("", None)
    todo = {x: i for x, i in todo.items() if not any(str(p) in todo for p in Path(x).parents)}  # git can list a folder and its files
    units = {}
    while todo:
        rel, ignored = todo.popitem()
        full, name = os.path.join(repo, rel), os.path.basename(rel)
        within = any(inside(full, s) for s in spots)
        if os.path.islink(full) or not (within or any(inside(s, full) for s in spots)):
            continue
        if PROTECTED.search(rel):
            guarded_count += not re.search(r"(?:^|/)\.(?:git|claude|vscode|idea)(?:/|$)|graphify-out", rel)
            continue
        if not os.path.isdir(full) or name in PACKAGES | CACHES or os.path.exists(full + "/.git"):
            units[rel] = ignored
            continue
        guarded = any(PROTECTED.search(os.path.relpath(os.path.join(d, n), repo)) for d, ds, fs in os.walk(full) for n in (*ds, *fs))
        if name in BUILDS and not guarded and within:
            units[rel] = ignored
            continue
        kids = [f"{rel}/{n}" for n in os.listdir(full)]
        if guarded or not within or any(os.path.isdir(os.path.join(repo, k)) for k in kids):
            todo.update(dict.fromkeys(kids, ignored))  # judge the parts: one may be protected or in use while its neighbour is not
        elif kids:
            units[rel] = ignored
    return units, guarded_count


def files_in(full):
    return [full] if not os.path.isdir(full) else [os.path.join(d, n) for d, _, names in os.walk(full) for n in names if n != ".DS_Store"]


class Calls:
    """Claude's tool calls that name any of these files or folders, each with when it started and ended. A chat also holds listings
    of files Claude only saw, so nothing but calls counts, and a call that failed or was refused made nothing."""

    def __init__(self, names):
        self.wrote, self.ran = {}, []
        names = {same_name(n) for n in names if n}
        if not names:
            return
        self.names, self.spaced = names, [n for n in names if len(self.words(n)) > 1]
        root = claude_dir() / "projects"
        for f in (*root.glob("*/*.jsonl"), *root.glob("*/*/subagents/**/*.jsonl")):
            try:
                self._read(f)
            except OSError:
                continue  # a chat that cannot be read proves nothing

    @staticmethod
    def words(text):
        return re.findall(r"[^\s/'\"`=;|&()<>{},:]+", text)

    def _matters(self, call):
        path = call.get("file_path") or call.get("notebook_path")
        if path:
            return same_name(os.path.basename(path)) in self.names
        text = same_name(call.get("command") or "")
        return not self.names.isdisjoint(self.words(text)) or any(n in text for n in self.spaced)

    def _read(self, f):
        waiting = {}
        with open(f, "rb") as lines:
            for line in lines:
                if len(line) > 5_000_000:
                    continue  # pictures and whole prompts, never a call
                if b'"type":"tool_use"' in line:
                    for d, when, b in self._blocks(line, "tool_use"):
                        if isinstance(b.get("input"), dict) and self._matters(b["input"]):
                            waiting[b.get("id")] = (when, b, d.get("cwd") or "/")
                elif waiting and (m := re.search(rb'"tool_use_id":"([^"]+)"', line)) and m[1].decode() in waiting:
                    for d, when, b in self._blocks(line, "tool_result"):
                        call = waiting.pop(b.get("tool_use_id"), None)
                        if call and not b.get("is_error"):
                            self._keep(*call, when, b, d.get("toolUseResult"))

    @staticmethod
    def _blocks(line, kind):
        try:
            d = json.loads(line)
            when = dt.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
            return [(d, when, b) for b in d["message"]["content"] if isinstance(b, dict) and b.get("type") == kind]
        except (ValueError, KeyError, TypeError, AttributeError):
            return []

    def _keep(self, start, block, cwd, end, result, extra):
        call = block.get("input") or {}
        path = call.get("file_path") or call.get("notebook_path")
        if block.get("name") == "Write" and path:
            new = extra.get("type") == "create" if isinstance(extra, dict) and "type" in extra else "created" in json.dumps(result.get("content"))[:300]
            self.wrote.setdefault(same_name(os.path.realpath(os.path.join(cwd, path))), []).append((start, end, new))
        elif block.get("name") in ("Edit", "NotebookEdit") and path:
            self.wrote.setdefault(same_name(os.path.realpath(os.path.join(cwd, path))), []).append((start, end, False))
        elif isinstance(call.get("command"), str) and not call.get("run_in_background"):
            self.ran.append((start, end, call["command"]))

    def naming(self, rel, folder=False):
        """[(start, end, whether the path is the command's output)] of commands that name it. "old-report.md" does not name
        "report.md", and "--out shots/a.png" vouches for that one file, not for everything in shots."""
        name = re.escape(os.path.basename(rel))
        after = r"(?![\w-]|\.\w" + ("|/[^/]*[^/ ]" if folder else "") + ")"
        word, output = re.compile(rf"(?<![\w.-]){name}{after}", re.I), re.compile(OUTPUT.format(name) + after, re.I)
        low = os.path.basename(rel).casefold()
        return [(start, end, bool(output.search(text)) and not BRINGS.search(text)) for start, end, text in self.ran if low in text.casefold() and word.search(text)]


class Maker:
    """Who made a file: Claude, if it appeared while one of Claude's calls that names it was running, and nobody changed it since."""

    def __init__(self, calls, repo):
        self.calls, self.repo = calls, repo

    def proof(self, rel):
        """(made by Claude, in words). In a folder every file needs the proof: someone may have put their own next to Claude's."""
        full = os.path.join(self.repo, rel)
        files = files_in(full)
        around = self.calls.naming(rel, folder=True) if os.path.isdir(full) else []
        verdicts = [(f, *self._one(f, around)) for f in files]
        strangers = [(f, words) for f, made, words in verdicts if not made]
        if not strangers:
            return bool(files), verdicts[0][2] if files else "it is empty"
        if len(files) == 1:
            return False, strangers[0][1]
        names = ", ".join(os.path.basename(f) for f, _ in strangers[:8]) + (" …" if len(strangers) > 8 else "")
        return False, f"{len(strangers)} of its {len(files)} files may not be Claude's: {names} ({strangers[0][1]})"

    def _one(self, full, around):
        try:
            st = os.lstat(full)
        except OSError:
            return False, "it vanished while we looked"
        if YOURS.search(os.path.basename(full)):
            return False, "its name looks like your own photo or screenshot"
        born, changed = getattr(st, "st_birthtime", None), st.st_mtime
        writes = self.calls.wrote.get(same_name(os.path.realpath(full)), [])
        runs = [*self.calls.naming(os.path.relpath(full, self.repo)), *around]
        during = lambda t, start, end: t is not None and start - SLACK <= t <= end + SLACK  # noqa: E731
        created = [(s, e) for s, e, new in writes if new and during(born if born is not None else s, s, e)]
        # Without a creation time (Linux) a command proves nothing: it may have changed a file that was there before.
        created += [(s, e) for s, e, could in runs if could and during(born, s, e)]
        if created:
            if not any(during(changed, s, e) for s, e in created):  # even a later edit by Claude may sit on top of one by you
                return False, "Claude made it, but it was changed later, maybe by you"
            return True, f"Claude made it on {time.strftime('%b %-d', time.localtime(created[-1][0]))}"
        if any(during(born, s, e) for s, e, _ in runs):
            return False, "it appeared while a command of Claude's that names it ran, but not as that command's output, so it may be yours"
        if writes or runs:
            return False, "Claude's commands mention it, but nothing shows Claude made it"
        return False, "nothing shows Claude made it; it may be yours"


def came_from_outside(paths):
    """Files a browser, AirDrop, Mail or another app saved. macOS marks those; it does not mark what a command makes."""
    out = []
    for i in range(0, len(paths) if sys.platform == "darwin" else 0, 200):
        listing, _ = run("/usr/bin/xattr", *paths[i:i + 200])
        if re.search("com.apple.quarantine|kMDItemWhereFroms", listing):
            out += [f for f in paths[i:i + 200] if re.search("com.apple.quarantine|kMDItemWhereFroms", run("/usr/bin/xattr", f)[0])]
    return out


def private_key(paths):
    """The first file that holds a private key, whatever it is called."""
    for path in paths:
        try:
            with open(path, "rb") as f:
                if re.search(rb"private[ _]key", f.read(4096), re.I):
                    return path
        except OSError:
            continue
    return None


class Mentions:
    """What in a project names a file: everything git tracks or would track, and the ignored places that still matter. The project
    is read once for all its leftovers."""

    OPAQUE = re.compile(r"\.(?:blend|aep|psd|psb|ai|xd|drp|indd|sketch|fig|fcpbundle|logicx|als|pages|key|numbers)(?:/|$)", re.I)
    ZIPPED = (".docx", ".pptx", ".xlsx")
    CHUNK = 16_000_000

    def __init__(self, g, repo, units):
        self.g, self.repo = g, repo
        self.words = {rel: self.spellings(rel) for rel in units}
        everything = {w for ws in self.words.values() for w in ws}
        simple = {w for w in everything if self.tokens(w) == {w}}
        odd = everything - simple  # with spaces, quotes or a slash: these need a plain text search
        self.hits = {w: [] for w in everything}  # word: [(file, "note" for what the next session reads, else "")]
        self.unread, self.opaque = [], None
        shared, ok = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        every, ok_too = git(repo, "ls-files", "-z", "--cached", "--others")
        if not (ok and ok_too):
            raise RuntimeError("git could not list its files")
        shared = {x for x in shared.split("\0") if x}
        hooks, _ = run("git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")  # git() hides them on purpose
        files = [(str(h), "") for h in Path(hooks.strip() or f"{repo}/.git/hooks").glob("*") if h.suffix != ".sample"]
        files += [(str(f), "memory") for f in claude_dir().glob("projects/*/memory/*.md")]
        for x in dict.fromkeys(every.split("\0")):
            note = "handoff" if re.search(r"hand-?off", x, re.I) and "node_modules/" not in x else ""
            if self.OPAQUE.search(x):
                self.opaque = self.opaque or x
            elif x and (x in shared or note or x.lower().endswith((".prproj", *self.ZIPPED))
                        or re.match(r"(?:.*/)?(?:\.(?:claude/|vscode/|env|mcp\.json|vercel/project)|CLAUDE[^/]*\.md|AGENTS[^/]*\.md)", x)):
                files.append((os.path.join(repo, x), note))
        for x, note in files:
            if os.path.basename(x).endswith("ignore"):
                continue
            try:
                for text in self.read(x):
                    for w in simple & self.tokens(text) if text else ():
                        self.hits[w].append((x, note))
                    for w in odd:
                        if w in text:
                            self.hits[w].append((x, note))
            except (OSError, EOFError, zipfile.BadZipFile):
                self.unread.append(os.path.relpath(x, repo))

    @staticmethod
    def tokens(text):
        """Every word of a text, also without its extension, since imports drop it, and without the marks around it."""
        found = set(re.findall(r"[^\s/\\'\"`=;|&()<>{}\[\],:#?!*“”‘’«»—–…]+", text))
        found |= {w.strip("_~.") for w in found}
        return found | {w.rsplit(".", 1)[0] for w in found if "." in w[1:]} if len(found) > 1 or "." not in text[1:] else found

    def spellings(self, rel):
        """How a project could name this path: its file names, also without the extension or URL-encoded, its folder, and the
        folders above it where something reads a whole folder."""
        full, name = os.path.join(self.repo, rel), os.path.basename(rel)
        words = {name, os.path.splitext(name)[0]}
        for parent in Path(rel).parts[:-1]:
            words |= {f"'{parent}'", f'"{parent}"', f"`{parent}`", f"{parent}/*"}
        if os.path.isdir(full):
            for f in files_in(full):
                words |= {os.path.basename(f), os.path.splitext(os.path.basename(f))[0]}
        return sorted({same_name(w) for w in {*words, *map(quote, words)} if len(w) > 2})

    def read(self, path):
        """The text of a file in lower case, piece by piece. Nothing for binaries. A link's text is where it points."""
        if os.path.islink(path):
            yield same_name(os.readlink(path))
        elif path.lower().endswith(self.ZIPPED):
            with zipfile.ZipFile(path) as z:
                yield same_name(" ".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".xml", ".rels"))))
        elif os.path.isfile(path):
            with (gzip.open if path.lower().endswith(".prproj") else open)(path, "rb") as f:
                tail = b""
                while data := f.read(self.CHUNK):
                    if not tail and b"\0" in data[:8192]:
                        return
                    yield same_name((tail + data).decode("utf-8", "replace"))
                    tail = data[-2000:]  # a name cut in two by the end of a piece

    def of(self, rel):
        """(hard reasons, soft reasons)."""
        full, hard, soft = os.path.join(self.repo, rel), [], []
        found = {hit for w in self.words[rel] for hit in self.hits[w] if not inside_text(hit[0], full)}
        named = {kind: sorted(os.path.relpath(x, self.repo) if kind != "memory" else os.path.basename(x) for x, k in found if k == kind) for kind in ("handoff", "memory", "")}
        if named["handoff"]:
            hard.append(f"a handoff names it ({named['handoff'][0]})")
        if named["memory"]:
            hard.append(f"Claude's memory names it ({named['memory'][0]})")
        if self.unread:
            hard.append(f"{self.unread[0]} could not be searched, and may name it")
        users = named[""]
        if users:
            soft.append("named in " + ", ".join(users[:3]) + (f" and {len(users) - 3} more files" if len(users) > 3 else ""))
        if self.opaque:
            soft.append(f"{self.opaque} cannot be searched, and may use it")
        return hard, soft


def look(folders):
    """(items, skipped projects, what could not be checked)."""
    g, rows, wanted = Guard(), [], {}
    passed_over = 0
    found, skipped = projects(folders)
    for repo, spots in found.items():
        others = [c for s, c in g.live.items() if s != g.self_id] + g.unrecorded
        if inside(home(), repo):
            skipped.append((repo, "a repo of your whole home folder, so almost everything in it is yours"))
        elif any(c and (inside(c, repo) or inside(repo, c)) for c in others):
            skipped.append((repo, "another session is working there"))
        elif not git(repo, "rev-parse", "-q", "--verify", "HEAD")[1]:
            skipped.append((repo, "nothing is committed yet, so nothing shows what is finished"))
        elif any(inside(repo, k) for k in g.kept("path")):
            skipped.append((repo, "on your keep list"))
        else:
            try:
                wanted[repo], count = untracked(repo, spots)
                passed_over += count
            except (OSError, RuntimeError) as e:
                g.unchecked.append(f"{short(repo)} ({e})")
    calls = Calls(n for repo, units in wanted.items() for rel in units if os.path.basename(rel) not in PACKAGES | CACHES | BUILDS
                  for n in (os.path.basename(rel), *(map(os.path.basename, files_in(os.path.join(repo, rel))))))
    for repo, units in wanted.items():
        try:
            rows += find(g, repo, units, calls)
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the owner must hear that this project was not checked
            g.unchecked.append(f"{short(repo)} ({type(e).__name__}: {e})")
    if passed_over:
        skipped.append((f"{passed_over} protected files or folders", "secrets, databases, archives, documents or app projects are never offered"))
    return rows, skipped, list(dict.fromkeys(g.unchecked))


def talked_about(g, repo):
    """Words that running sessions elsewhere used in lines about this repo."""
    words = set()
    for _, live, f in g.chats(0):
        try:
            data = f.read_bytes() if live else b""
        except OSError:
            return None
        if repo.encode() in data:
            for line in data.splitlines():
                if len(line) < 200_000 and (b'"tool_use"' in line or b'"user"' in line or repo.encode() in line):
                    words |= Mentions.tokens(line.decode("utf-8", "replace").casefold())
    return words


def find(g, repo, units, calls):
    maker, loose, out, sure = Maker(calls, repo), {}, [], []
    mentions = Mentions(g, repo, [rel for rel in units if os.path.basename(rel) not in PACKAGES | CACHES | BUILDS])
    live = talked_about(g, repo)
    for rel, ignored in units.items():
        full, name = os.path.join(repo, rel), os.path.basename(rel)
        folder = os.path.isdir(full)
        total, newest, blocked = tree(full)
        rebuilt = folder and name in PACKAGES | CACHES | BUILDS
        if not total or (rebuilt and (total < BIG_REBUILD or (name in PACKAGES and quiet_for(g, repo) < DORMANT * DAY))):
            continue
        hard, soft, proof = g.holds(full), [], []
        if blocked:
            hard.append("parts of it cannot be read")
        if folder and guard.find(full, {".git"}):
            hard.append("a git repo is inside")
        if live is None or any(same_name(n) in live for n in (name, *(map(os.path.basename, files_in(full)) if not rebuilt else ()))):
            hard.append("a running session talks about it")
        if any(rel in c and inside(g.cwds.get(p, "/"), repo) for p, c in g.commands):
            hard.append("a running program was started with it")
        if rebuilt:
            soft.append("a fresh install downloads it again" if name in PACKAGES else "a cache the next build makes again" if name in CACHES else
                        "looks like build output, contents not checked: look inside, and make sure the project's own build makes it")
        else:
            if not ignored:
                soft.append("not committed and not ignored by git, so it may be unfinished work")
            made, words = maker.proof(rel)
            (proof if made else soft).append(words)
            if (key := private_key(files_in(full))):
                hard.append(f"{os.path.basename(key)} holds a private key")
            named, users = mentions.of(rel)
            hard += named
            soft += users
        if g.now - newest < QUIET * DAY:
            soft.append(f"changed {ago(g.now - newest)} ago")
        row = dict(rel=rel, full=full, bytes=total, newest=newest, hard=hard, soft=soft, proof=[*proof, "nothing in this project mentions it", f"unchanged for {ago(g.now - newest)}"])
        if not hard and not soft:
            sure.append(row)
        out.append(row)
    foreign = came_from_outside([f for r in sure for f in files_in(r["full"])])
    for row in sure:
        mine = [os.path.basename(f) for f in foreign if inside(f, row["full"])]
        if mine:
            row["soft"].append(f"a browser or another app saved {', '.join(mine[:3])}, so it may be yours")
    items = []
    for row in out:
        verdict, why = judge(row["hard"], row["soft"], row["proof"])
        if os.path.isdir(row["full"]):
            items.append(unit(repo, [row], verdict, why))
        else:  # loose files of one kind in one folder with exactly the same story are one decision
            ageless = tuple(re.sub(r"\d+ (?:minutes|hours|days)", "#", w) for w in why)  # so a minute passing does not split a group
            loose.setdefault((os.path.dirname(row["rel"]), os.path.splitext(row["rel"])[1].lower(), verdict, ageless), []).append((-row["newest"], why, row))
    for (_, _, verdict, _), rows in loose.items():
        rows.sort(key=lambda r: r[0])  # tell the story of the one that changed last
        items.append(unit(repo, [r[2] for r in rows], verdict, rows[0][1]))
    return items


def unit(repo, rows, verdict, why):
    rows.sort(key=lambda r: r["rel"])
    rel, paths = rows[0]["rel"], [r["full"] for r in rows]
    title = rel if len(rows) == 1 else f"{len(rows)} {os.path.splitext(rel)[1] or 'plain'} files in {os.path.dirname(rel) or 'the top folder'}"
    return item("leftovers", "|".join(paths), verdict, f"{os.path.basename(repo)}: {title}", why, bytes=sum(r["bytes"] for r in rows),
                repo=repo, paths=paths, mark=fingerprint(paths), detail=", ".join(os.path.basename(p) for p in paths) if len(paths) > 1 else "")


def state(name):
    return claude_dir() / "declutter" / name


def scan(args):
    items, skipped, unchecked = look(args.folders)
    items.sort(key=lambda i: (("safe", "ask", "keep").index(i["verdict"]), -i["bytes"]))
    lines, shown = [], []
    for verdict, title in (("safe", "Claude made these and nothing in the project mentions them  (all listed here: leftovers:safe)"), ("ask", "Ask about these")):
        rows = [i for i in items if i["verdict"] == verdict]
        if rows:
            lines.append(f"{title}: {size(sum(i['bytes'] for i in rows))}")
        for i in rows if args.all else rows[:ROWS]:
            shown.append(i["id"])
            lines.append(f"  {i['id']}  {size(i['bytes'])}  {i['title']}\n        " + "; ".join(i["why"]) + (f"\n        {i['detail']}" if i["detail"] else ""))
        if len(rows) > ROWS and not args.all:
            lines.append(f"        and {len(rows) - ROWS} smaller ones, not included in leftovers:safe (--all shows them)")
    kept = [i for i in items if i["verdict"] == "keep"]
    if kept:
        lines.append(f"Kept: {len(kept)}" + ("" if args.all else " (--all shows why)"))
        lines += [f"  {i['title']}: {'; '.join(i['why'])}" for i in kept if args.all]
    lines += [f"Skipped {short(repo)}: {why}" for repo, why in skipped] + [f"COULD NOT CHECK: {u}" for u in unchecked]
    if not shown and not unchecked:
        lines.append("Nothing to clean in the projects that were checked.")
    plan = dict(folders=args.folders, items=items, skipped=skipped, unchecked=unchecked, shown=shown)
    guard.save_plan(guard.plan_file(state("")), plan)
    print(json.dumps(plan, indent=1) if args.json else "\n".join(lines))
    return 0


def clean(args):
    plan = guard.load_plan(guard.plan_file(state("")))
    if not plan:
        print(f"No scan by this session in the last {PLAN_HOURS} hours. Scan, show the owner what it found, then clean what they pick.", file=sys.stderr)
        return 2
    picked, stranger = guard.pick(plan, args.ids)
    if stranger:
        print(f"{stranger} is not in the last scan. Nothing was moved.", file=sys.stderr)
        return 2
    if not guard.trash_tool():
        print("This machine has no Trash command, so nothing was moved. Needs macOS 15, or gio or trash-cli on Linux.", file=sys.stderr)
        return 2
    repos = sorted({i["repo"] for i in picked.values()})
    state_of = lambda r: git(r, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all")  # noqa: E731
    before = {r: state_of(r) for r in repos if not guard.runs_filters(r)}
    fresh, skipped, unchecked = look(plan["folders"] or repos)
    fresh, good, freed = {i["id"]: i for i in fresh}, 0, 0
    trouble = [f"{short(r)}: {why}" for r, why in skipped if r in repos] + unchecked
    for key, was in picked.items():
        outcome = objection(was, fresh.get(key), trouble) or ("left alone, it changed a moment ago" if fingerprint(was["paths"]) != was["mark"] else "")
        if not outcome:
            left = trash(was["paths"])
            outcome = f"{len(left)} of {len(was['paths'])} could not be moved" if left else "in the Trash"
        done = outcome == "in the Trash"
        good, freed = good + done, freed + (was["bytes"] if done else 0)
        print(f"{'done' if done else 'NOT DONE'}  {key}  {was['title']}: {outcome}", flush=True)
        guard.record(state("log.jsonl"), dict(when=time.strftime("%Y-%m-%d %H:%M:%S"), what=was["title"], paths=was["paths"], why=was["why"], outcome=outcome))
    for r in before:
        if state_of(r) != before[r]:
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
