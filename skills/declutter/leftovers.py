#!/usr/bin/env python3
"""leftovers: files earlier Claude sessions left in projects, with proof of who made them and whether anything needs them.

  leftovers.py scan  [FOLDER...] [--all] [--json]   look, change nothing, save a plan. No folder: every project Claude worked in
  leftovers.py clean ID...                          prove each picked item again, then move it to the Trash

Only files git does not track are ever looked at. "safe": git ignores it, Claude made it, nothing in the project mentions it, and
it has been quiet. "ask": one of those could not be shown. "keep": in use or protected; clean refuses it.
"""
import argparse
import datetime as dt
import fnmatch
import gzip
import html
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import time
from urllib.parse import quote, unquote
import zipfile
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # python3 -I leaves the script's own folder out
import guard  # noqa: E402
from guard import DAY, PLAN_HOURS, Guard, ago, claude_dir, fingerprint, git, home, inside, in_json, inside_text, item, judge, objection, plain, run, same_name, short, size, spellings, trash, tree, worked_in  # noqa: E402

DORMANT = 14         # days a project must be quiet before its installed packages are worth asking about
QUIET = 3            # days without a change before a file counts as finished with
SLACK = 2            # seconds; file times and chat times come from different clocks
BIG_REBUILD = 50e6   # bytes; smaller build output is not worth a question
BIG_FILE = 500e6     # bytes; a bigger one is not searched for secrets to its end
ROWS = 25            # rows printed per verdict without --all

# Never offered, whatever the proof: secrets, settings, notes for the next session, databases, archives, and work files of creative apps.
_SECRET = r"tokens?|secrets?|passwords?|passwd|credentials?|api[_-]?keys?|mnemonic|kubeconfig|service[_-]?account"  # by any name but a page's or picture's
_MAYBE = r"recovery|seed|wallet|vault|cookies?|o?auth|keys?|backup|passphrase|logins?|2fa|totp|pins?|env|private"  # only as a data file: "backup.png" is a picture
PROTECTED = re.compile(
    r"(?:^|/)(?:\.env[^/]*|[^/]*\.env|\.dev\.vars|\.mcp\.json|\.(?:npmrc|netrc|pypirc|htpasswd|pgpass|envrc|direnv|git|claude|vscode|idea|husky|githooks|sweep-keep)"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)[^/]*|[^/]*(?:deploy|private|secret|signing)[_-]?key[^/]*|AuthKey_[^/]*|[^/]*secrets(?:\.[^/]*)?|wg\d+\.conf"
    r"|(?:[^/]*[^a-z/])?(?:" + _SECRET + r")(?:[^a-z/][^/]*)?(?<!\.css)(?<!\.scss)(?<!\.png)(?<!\.jpg)(?<!\.svg)(?<!\.gif)(?<!\.webp)(?<!\.html)(?<!\.js)(?<!\.ts)(?<!\.tsx)(?<!\.jsx)(?<!\.py)"
    r"|(?:[^/]*[^a-z/])?(?:" + _MAYBE + r")(?:[^a-z/][^/]*)?\.(?:json|txt|ya?ml|toml|ini|cfg|csv|md)"
    r"|[^/]*hand-?off[^/]*|memory|graphify-out|CLAUDE[^/]*\.md|AGENTS\.md|project\.json"
    r"|[^/]*\.(?:pem|key|p8|p12|pfx|ppk|jks|keystore|gpg|asc|kdbx|ovpn|mobileprovision|cer|crt|tfstate|tfvars|jwt|har)(?:\.[^/]*)?"
    r"|[^/]*\.(?:sql|dump|pgdump|rdb|realm|parquet|db\d?|sqlite\d?|duckdb|mbox)(?:-(?:wal|shm|journal))?"
    r"|[^/]*\.(?:zip|tar|tgz|gz|bz2|xz|zst|7z|rar|dmg|iso|pt|pth|ckpt|safetensors|onnx|gguf|h5|npz)"
    r"|[^/]*\.(?:ipynb|docx?|xlsx?|pptx?|pages|numbers|prproj|aep|drp|fcpbundle|fcpxml|blend\d?|c4d|max|m[ab]|psd|psb|ai|sketch|fig|xd|indd|afdesign|afphoto|kra|xcf"
    r"|logicx|als|band|flp|ptx|aup3|photoslibrary|skp|dng|cr[23]|nef|arw|raf))(?:/|$)", re.I)
DATA = re.compile(r"\.(?:csv|tsv|jsonl|ndjson|npy|pkl|pickle|bin|mat|rds|feather|arrow|geojson)$", re.I)  # may be slow or impossible to make again
PACKAGES = {"node_modules", ".venv", "venv", "Pods"}
CACHES = {".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "DerivedData", ".gradle"}
BUILDS = {"dist", "build", "out", "output", "target", "vendor", "coverage", ".cache", "static-build"}  # or somebody's real work
# What shows that a command made a file: the file is its output, at exactly that path. Merely naming it proves nothing: the command may
# have read it, waited for it, copied it or changed it in place.
OUTPUT_FLAGS = {"-o", "--out", "--output", "--outfile", "--out-file", "--output-file", "--outputfile", "--screenshot"}
READERS = {"grep", "egrep", "rg", "ls", "find", "ssh", "ps", "set", "open", "optipng", "exiftool"}  # "-o" means something else there
# Programs whose output is something of yours: a copy, a download, an export of live data.
BRINGS = set("""cp mv ln install rsync ditto scp sftp ssh pbpaste unzip tar gunzip gzip zcat 7z rclone curl wget aria2c aws gsutil gcloud kubectl dd sort base64
    openssl gpg age sops pass ssh-keygen yt-dlp youtube-dl git gh op security osascript screencapture crontab defaults printenv pg_dump pg_dumpall psql mysqldump mysql
    mariadb mariadb-dump sqlite3 mongoexport mongodump mongosh redis-cli duckdb bq snowsql sqlcmd cqlsh supabase heroku wrangler fly flyctl railway az docker podman
    adb http https xh vault doppler infisical bw lpass journalctl launchctl plutil fc history head tail""".split())
COPIERS = {"cp", "mv", "ln", "install", "rsync", "ditto", "scp"}  # they write their last word
RUNNERS = {"sudo", "env", "xargs", "nohup", "time", "nice", "timeout", "stdbuf", "arch", "command", "exec", "caffeinate", "npx", "bunx", "uvx", "pipx", "uv", "poetry",
           "npm", "pnpm", "yarn", "bun"}  # what they run comes after
KEYWORDS = {"if", "then", "elif", "else", "do", "while", "until", "{", "!"}
ENDS = {"done", "fi", "}", "esac"}  # a ">" after one of these takes what everything before it printed
IN_CODE = re.compile(r"(?:^|[;&|(`'\"\n])\s*(?:sudo\s+)?(?:[^\s;&|(`'\"]*/)?(?:" + "|".join(sorted(BRINGS)) + r")(?=[\s)'\"`]|$)|shutil|copyfile", re.I)  # in quotes: bash -c '…'
CAT_IN_CODE = re.compile(r"(?:^|[;&|(`'\"\n])\s*(?:[^\s;&|(`'\"]*/)?cat\s+(?:<(?!<)|[^\s<>|&-])|\$\(<")
SAYS = {"echo", "printf", "cat", "bash", "sh", "zsh"}  # what they print is what they were given
QUOTED = str.maketrans({c: chr(0xE000 + i) for i, c in enumerate("<>|;&()")})  # in quotes these are not operators, but part of a name
UNQUOTED = {v: chr(k) for k, v in ((k, ord(v)) for k, v in QUOTED.items())}
DELETES = {"rm", "rmdir", "trash", "unlink", "mv"}
MOVES = {"cd", "pushd", "popd", "eval", "source", ".", "builtin"}  # may leave the shell in another folder; only a plain "cd" is followed
STAYS = re.compile(r"(?:^|/)(?:activate(?:\.\w+)?|nvm\.sh|env|\.env[^/]*|\.?(?:ba|z)sh(?:rc|env)|\.?(?:bash_|z)?profile)$")  # files people load first, which don't
TOOL_SETUP = re.compile(r"^\$?\(?(?:\S*/)?(?:fnm|direnv|pyenv|rbenv|nodenv|brew|mise|asdf|conda|opam|ssh-agent)\b")  # eval "$(brew shellenv)" doesn't either
HEREDOC = re.compile(r"(?<!<)<<(-?)\s*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([\w.-]+))")
LONG = 100_000  # characters; a longer command is not read, so it proves nothing
WORD = re.compile(r"[^\s/\\'\"`=;|&()<>{}\[\],:#?!*@\u201c\u201d\u2018\u2019\u00ab\u00bb\u2014\u2013\u2026\u2192]+")  # what a text can name, without the marks around it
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
        try:
            kids = [f"{rel}/{n}" for n in os.listdir(full)]
        except OSError:
            units[rel] = ignored  # kept later, because parts of it cannot be read
            continue
        if guarded or not within or any(os.path.isdir(os.path.join(repo, k)) for k in kids):
            todo.update(dict.fromkeys(kids, ignored))  # judge the parts: one may be protected or in use while its neighbour is not
        elif kids:
            units[rel] = ignored
    return units, guarded_count


def rebuilt(repo, rel):
    """Whether it is a folder that an install or a build makes again. A file can have the same name, and is judged like any other."""
    return os.path.basename(rel) in PACKAGES | CACHES | BUILDS and os.path.isdir(os.path.join(repo, rel))


def files_in(full):
    return [full] if not os.path.isdir(full) else [os.path.join(d, n) for d, _, names in os.walk(full) for n in names if n != ".DS_Store"]


def without_heredocs(command):
    out, ends = [], []
    for line in command.split("\n"):
        if ends:
            dash, word = ends[0]
            if (line.lstrip("\t") if dash else line) == word:
                ends.pop(0)
            continue
        ends = [(m[1], m[2] or m[3] or m[4]) for m in HEREDOC.finditer(line)]
        out.append(HEREDOC.sub(" ", line))
    return "\n".join(out)


def head(part):
    """A command without what can stand in front of it: "then", "!", "A=1"."""
    while part and (part[0] in KEYWORDS or re.match(r"\w+=", part[0])):
        part = part[1:]
    return part


def programs(part):
    """The programs a command runs: its first word, what a runner like sudo or npx starts, and what "find -exec" or "<(…)" starts."""
    part = head(part)
    inner = [i + 1 for i, w in enumerate(part) if w in ("-exec", "-execdir") or w.endswith("<(")]
    return [name for i in (*inner[:50], 0) for name in started(part[i:])]


def started(rest):
    out, option, looked = [], False, 0
    while rest and looked < 8:
        word, rest, looked = rest[0], rest[1:], looked + 1
        if word.startswith("-"):
            option = "=" not in word  # the next word may be its value, or the program
            continue
        if re.fullmatch(r"\d+[smhd]?|\w+=.*", word) or "://" in word or (out and word in ("exec", "dlx", "x", "tool")) or (word == "run" and out[-1:] and out[-1] in ("uv", "poetry", "pipx")):
            continue
        name = os.path.basename(word).lower()
        if name == "install" and out:
            break  # "npm install"
        out.append(name)
        if name not in RUNNERS and not option:
            break
        option = False
    return out


def brings(part):
    """Whether what this command writes is something of yours."""
    part = [w.translate(UNQUOTED) for w in head(part)]
    starts = set(programs(part))
    if starts & BRINGS or (starts & {"sed", "perl", "ruby"} and any(re.match(r"-\w*i", w) for w in part)):
        return True
    if "vercel" in starts and {"env", "logs"} & set(part):
        return True
    code = [w for w in part if re.search(r"[\s(`]", w)]
    return any(IN_CODE.search(w) or re.search(r"\b(?:sed|perl|ruby)\s.{0,200}?\s-\w*i", w) for w in code) or bool(starts & SAYS and any(CAT_IN_CODE.search(w) for w in code))


def prints_file(part):
    """Whether this is "cat" with a file of yours, or "< file"."""
    part = head(part)
    at = next((i for i, w in enumerate(part) if os.path.basename(w) == "cat"), None)
    if at is None or "cat" not in programs(part):
        return False
    return "xargs" in programs(part) or any(not set(w) <= set("<>&") and not w.startswith("-") and not (set(before) <= set("<>&") and ">" in before)
                                            for before, w in zip(part[at:], part[at + 1:]))


def shell_words(command):
    """A command as words and operators, without the text of heredocs, or None when it cannot be read for certain."""
    text = without_heredocs(command).replace("\\\n", " ")
    if len(text) > LONG:
        return None
    text = re.sub(r"'[^']*'|\"[^\"]*\"", lambda m: m[0].translate(QUOTED), text)
    for attempt in (text, re.sub(r"(?m)(^|\s)#.*$", "", text)):  # an apostrophe in a comment looks like an open quote
        lexer = shlex.shlex(attempt.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lexer.whitespace_split, lexer.commenters = True, ""
        try:
            return list(lexer)
        except ValueError:
            continue
    return None


def outputs(command, cwd):
    """Full paths a command writes, for those it does not also name before or beside that. Follows a plain "cd". Anything that cannot
    be read for certain (variables, patterns, loops) gives nothing."""
    words = shell_words(command)
    if words is None:
        return set()
    out, seen, gone, at, around = {}, set(), set(), cwd, []  # out: {path: what went into it}
    pipe, before, closed, i = [], False, False, 0  # pipe: [(command, whether it brings)]; before: whether anything so far did
    functions = set(re.findall(r"(?m)(?:^|[;&|\s])(?:function\s+)?([\w-]+)\s*\(\)", command)) | set(re.findall(r"\bfunction\s+([\w-]+)", command))
    full = lambda w: same_name(os.path.realpath(os.path.join(at, os.path.expanduser(w.translate(UNQUOTED)))))  # noqa: E731

    def known():
        """What is sure when the rest cannot be followed. If that rest deletes something, nothing is."""
        return set() if DELETES & {os.path.basename(w) for w in words[i:]} else set(out) - gone

    while i < len(words):
        end = next((j for j in range(i, len(words)) if set(words[j]) <= set(";&|()")), len(words))
        part, operator, i = words[i:end], words[end] if end < len(words) else ";", end + 1
        runs = programs(part)
        again = runs and (runs[0] in functions or (runs[-1] in SAYS and "$" in " ".join(part)))  # it may print what was fetched or read before
        own, group = brings(part), before and (closed or part[:1] and part[0] in ENDS or again)
        pipe.append((part, bool(own or group or (pipe and pipe[-1][1]))))
        kept = [w.translate(UNQUOTED) for w in part[:len(part) - len(head(part))]]  # DATA="$(pbpaste)"
        before = before or own or prints_file(part) or any(IN_CODE.search(w) or CAT_IN_CODE.search(w) for w in kept)
        does, program = head(part), runs[-1] if runs else ""
        if part[:1] == ["cd"]:
            if len(part) != 2 or re.search(r"[$*?`{]|^-", part[1]):
                return known()
            at = os.path.join(at, os.path.expanduser(part[1].translate(UNQUOTED)))
            part = []
        elif does and (does[0] in MOVES or does[:2] == ["command", "cd"]):
            loads = does[0] in ("source", ".") and len(does) > 1 and STAYS.search(does[1])
            sets_up = does[0] == "eval" and len(does) == 2 and TOOL_SETUP.search(does[1].translate(UNQUOTED) if does[1] != "$" else words[i] if i < len(words) else "")
            if not (loads or sets_up):
                return known()
        targets, rest, k = [], [], 0
        while k < len(part):
            flag, eq, value = part[k].partition("=")
            after = part[k + 1] if k + 1 < len(part) else ""
            if set(part[k]) <= set("<>&") and ">" in part[k]:
                targets, k = [*targets, after], k + 1
            elif part[k].isdigit() and after and set(after) <= set("<>&"):
                pass  # "2>/dev/null"
            elif (flag in OUTPUT_FLAGS or (program in ("curl", "wget") and re.fullmatch(r"-[a-zA-Z]*[oO]", flag))) and program not in READERS and (eq or flag != "--screenshot"):
                targets, k = [*targets, value if eq else after], k + (not eq)
            elif program == "tee" and k and not part[k].startswith("-"):
                targets.append(part[k])
            else:
                rest.append(value if eq else part[k])
            k += 1
        named = {full(w) for w in rest if w}
        if DELETES & set(runs) or "-delete" in rest or "rm" in rest:
            gone |= {p for p, made_from in out.items() if any(inside_text(x, d) for x in made_from for d in named)}  # its source is deleted, so this may be the only copy
        if COPIERS & set(runs) and len(rest) > 2:  # your file may replace what Claude made there before
            to, names = full(rest[-1]), {os.path.basename(w) for w in named}
            gone |= {p for p in out if p == to or (os.path.dirname(p) == to and os.path.basename(p) in names)}
        seen |= named
        copied = program == "tee" and len(pipe) > 1 and prints_file(pipe[-2][0])
        paths = {full(t) for t in targets if t and not re.search(r"[$*?`{]", t)}
        if copied or pipe[-1][1] or prints_file(part):
            gone |= paths & set(out)
        else:
            sources = {os.path.basename(w) for w in seen}  # "x/a.png > y/a.png" is a copy
            for path in paths:
                if os.path.basename(path) not in sources:
                    out[path] = set(seen)
        if operator not in ("|", "|&"):
            pipe = []
        closed = bool(re.search(r"\)(?:\|&?)?$", operator))  # not ");", which ends it
        for c in operator:
            if c == "(":
                around.append(at)
            elif c == ")" and around:
                at = around.pop()
    return set(out) - gone


def typed(text):
    """Text as people type it: curly quotes straight, special spaces plain, lower case."""
    return same_name(text).translate(STRAIGHT)


STRAIGHT = {0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"', 0xa0: " ", 0x202f: " "}


def home_ways(repo):
    """The ways to write a project's path that start at the home folder."""
    return [f"{h}{repo[len(str(home())):]}" for h in ("~", "$HOME", "${HOME}")] if inside_text(repo, str(home())) and repo != str(home()) else []


def when_was(d):
    return dt.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()


def said_by_owner(d):
    """What the owner typed in one line of a chat: a message, one typed while Claude was working, or an answer to a question. Not what
    other sessions, Claude's own summaries, skills or subagent prompts put in the same place. What they wrote when they refused a call
    is in that call's result."""
    if d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary"):
        return ""
    queued = d.get("attachment") if isinstance(d.get("attachment"), dict) else {}
    origin = queued.get("origin") or d.get("origin") or {}
    if isinstance(origin, dict) and origin.get("kind", "human") != "human":
        return ""
    if queued.get("type") == "queued_command":
        said = queued.get("prompt")
    elif d.get("type") == "user":
        said = (d.get("message") or {}).get("content")
    else:
        return ""
    result = d.get("toolUseResult")
    answers = result.get("answers") if isinstance(result, dict) else None
    texts = [said] if isinstance(said, str) else [b.get("text") for b in said or () if isinstance(b, dict) and b.get("type") == "text"]
    texts += answers.values() if isinstance(answers, dict) else ()
    for b in said if isinstance(said, list) else ():
        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
            inner = b.get("content")
            inner = inner if isinstance(inner, str) else "\n".join(str(x.get("text")) for x in inner or () if isinstance(x, dict))
            texts += [inner.split("the user said:", 1)[-1]] if inner.startswith("The user doesn't want to proceed") and "the user said:" in inner else []
    first, *rest = "\n".join(str(t) for t in texts if t).split("<system-reminder>")
    return " ".join([first, *(x.split("</system-reminder>", 1)[-1] for x in rest)])


class Calls:
    """Claude's tool calls that name any of these files, each with when it started and ended, and the files the owner named. A chat
    also holds listings of files Claude only saw, so nothing but calls counts, and a call that failed or was refused made nothing."""

    def __init__(self, names, folders=(), repos=(), picked=None):
        """picked: (session id, time of the scan, {file of a picked item: names of all its files}). What the owner wrote in that session after
        the scan was the answer to it: naming a folder, or all files of an item, was the pick. Naming only some of them still means "not those"."""
        self.wrote, self.made, self.named = {}, {}, {}  # by path, by path, by file name
        self.spoken, self.near = {}, {}  # what the owner wrote about: {file name or "folder/": folders or repos it was about}
        self.answers = []  # what each message after the scan named
        self.session, self.picked, self.repos = "", picked, {r: (*spellings(r), *home_ways(r)) for r in repos}
        self.names, self.folders = {same_name(n) for n in names if n}, {same_name(f) for f in folders}
        self.spaced = [n for n in self.names if len(self.words(n)) > 1]
        self.heard = {}  # how the owner can write it: {spelling: the names it stands for}
        for n in self.names:
            stem = os.path.splitext(n)[0]
            self.heard.setdefault(typed(n), set()).add(n)
            if stem != n and len(stem) > 2 and not stem.isdigit() and (len(stem) > 7 or re.search(r"[\d_ -]", stem)):  # "home" for home.png is everyday speech, and so is 404
                self.heard.setdefault(typed(stem), set()).add(n)
        self.odd = [w for w in self.heard if not WORD.fullmatch(w) or w.strip("_~.") != w]  # the others are found as words, which is faster
        root = claude_dir() / "projects"
        for f in (*root.glob("*/*.jsonl"), *root.glob("*/*/subagents/**/*.jsonl")) if self.names else ():
            try:
                self._read(f)
            except OSError:
                continue  # a chat that cannot be read proves nothing

    @staticmethod
    def words(text):
        return re.findall(r"[^\s/'\"`=;|&()<>{},:]+", text)

    def mentioned(self, text):
        text = same_name(text)
        return self.names.intersection(self.words(text)) | {n for n in self.spaced if n in text}

    def _read(self, f):
        waiting, self.session = {}, f.stem
        with open(f, "rb") as lines:
            for line in lines:
                if len(line) > 5_000_000 and (not re.search(rb'"type":"user"|"queued_command"', line[:5000] + line[-5000:]) or b'"tool_use_id"' in line):
                    continue  # long output, never a call. A message of the owner can be this long: it holds their pictures
                try:
                    self._line(line, waiting)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # a damaged or foreign line proves nothing

    def _line(self, line, waiting):
        if b'"type":"tool_use"' in line:
            for d, when, b in self._blocks(line, "tool_use"):
                call = b.get("input") if isinstance(b.get("input"), dict) else {}
                path, command = call.get("file_path") or call.get("notebook_path"), call.get("command")
                named = self.mentioned(os.path.basename(path)) if isinstance(path, str) else self.mentioned(command) if isinstance(command, str) else ()
                if named:
                    waiting[b.get("id")] = (when, b, d.get("cwd") or "/", named)
        elif b'"tool_use_id"' in line:
            for d, when, b in self._blocks(line, "tool_result") if waiting else ():
                call = waiting.pop(b.get("tool_use_id"), None)
                if call and not b.get("is_error"):
                    self._keep(*call, when, b, d.get("toolUseResult"))
        if b'"type":"user"' in line or b'"queued_command"' in line:
            d = json.loads(line)
            later = bool(self.picked and self.session == self.picked[0] and d.get("timestamp") and when_was(d) >= self.picked[1])
            self._heard(said_by_owner(d), d.get("cwd") or "/", later)

    def _heard(self, text, cwd, later=False):
        """Remember what a message names, and for which projects: the one the owner was in, and those whose path it gives."""
        if not text:
            return
        here = {repo for repo, ways in self.repos.items() if any(w in text and re.search(re.escape(w) + r"(?![\w-])", text) for w in ways)}
        ours = tuple(w for repo in here for w in self.repos[repo])
        text = re.sub(r"(?<![\w.~-])/(?:private/)?(?:tmp|var)/\S*", lambda m: m[0] if ours and m[0].startswith(ours) else " ", text)  # the system's own tmp is not the project's
        low = typed(text)
        words = set(WORD.findall(low))
        words |= {w.strip("_~.") for w in words}
        found = {n for w in (self.heard.keys() & words if len(self.heard) > len(words) else [w for w in self.heard if w in words]) for n in self.heard[w]}
        found |= {n for w in self.odd if w in low for n in self.heard[w]}
        if later:
            self.answers.append(found)
            return
        if found or self.folders:
            named = self._folders(re.sub(r"(<command-args>\s*claude)(?:(?:\s+\S*/\S*)+|\s+\S+)", r"\1 ", low) if "declutter</command-name>" in low else low)  # where to look
            found |= {f"{f}/" for f in self.folders if typed(f) in named or (" " in f and typed(f) in low)}
        for x in found:
            self.spoken.setdefault(x, set()).update((cwd, *here))

    @staticmethod
    def _folders(low):
        """Folders a text names: a path that ends there ("shots/", "src/shots", "shots/*.png"), "the shots folder", or a name that is no
        everyday word ("client-renders")."""
        out, near = set(), [w.strip(".,;:!?()'\"`*_@") for w in low.split()]
        out |= {w for w in near if re.search(r"[\d_-]", w)}
        for i, w in enumerate(near):
            if w in ("folder", "folders", "directory", "directories", "dir"):
                out.update(near[max(0, i - 4):i + 4])  # "the shots and cards folders", "the folder called shots"
        for path in (x for x in re.split(r"[\s'\"`(<>]+", low) if "/" in x):
            path = path.strip("*_@")
            glob = re.search(r"[*{\[]", path)  # "shots/*.png" is about all of shots
            path = path[:glob.start()].rpartition("/")[0] + "/" if glob else re.split(r"[,;:!?)]|\.$", path, maxsplit=1)[0]
            if "/" in path:
                out.add(path.rstrip("/").rpartition("/")[2])
        return out

    def asked_about(self, full, repo):
        """Whether the owner named this file, or a folder it is in, while working in this project or with its path."""
        names = [same_name(os.path.basename(full)), *(f"{same_name(p)}/" for p in Path(os.path.relpath(full, repo)).parts[:-1])]
        if any(self._about(n, repo) for n in names):
            return True
        return any(names[0] in said and not self.picked[2].get(full, {None}) <= said for said in self.answers)

    def _about(self, name, repo):
        if (name, repo) not in self.near:
            self.near[name, repo] = any(inside(c, repo) or inside(repo, c) for c in self.spoken.get(name, ()))
        return self.near[name, repo]

    @staticmethod
    def _blocks(line, kind):
        d = json.loads(line)
        when = when_was(d)
        return [(d, when, b) for b in d["message"]["content"] if isinstance(b, dict) and b.get("type") == kind]

    def _keep(self, start, block, cwd, named, end, result, extra):
        call = block.get("input") or {}
        path = call.get("file_path") or call.get("notebook_path")
        if path:
            extra = extra if isinstance(extra, dict) else {}
            new = block.get("name") == "Write" and not extra.get("userModified") and (
                extra["type"] == "create" if "type" in extra else "created" in json.dumps(result.get("content"))[:300])
            self.wrote.setdefault(same_name(os.path.realpath(os.path.join(cwd, path))), []).append((start, end, new))
            return
        for name in named:
            self.named.setdefault(name, []).append((start, end))
        for full in () if call.get("run_in_background") else outputs(call["command"], cwd):
            self.made.setdefault(full, []).append((start, end))


class Maker:
    """Who made a file: Claude, if it appeared while one of Claude's calls that writes exactly that path was running, and nobody
    changed it since."""

    def __init__(self, calls, repo):
        self.calls, self.repo = calls, repo

    def proof(self, rel):
        """(made by Claude, in words). In a folder every file needs the proof: someone may have put their own next to Claude's."""
        files = files_in(os.path.join(self.repo, rel))
        verdicts = [(f, *self._one(f)) for f in files]
        strangers = [(f, words) for f, made, words in verdicts if not made]
        if not strangers:
            return bool(files), verdicts[0][2] if files else "it is empty"
        if len(files) == 1:
            return False, strangers[0][1]
        names = ", ".join(os.path.basename(f) for f, _ in strangers[:8]) + (" …" if len(strangers) > 8 else "")
        return False, f"{len(strangers)} of its {len(files)} files may not be Claude's: {names} ({strangers[0][1]})"

    def _one(self, full):
        try:
            st = os.lstat(full)
        except OSError:
            return False, "it vanished while we looked"
        name, path = same_name(os.path.basename(full)), same_name(os.path.realpath(full))
        if YOURS.search(os.path.basename(full)):
            return False, "its name looks like your own photo or screenshot"
        born, changed = getattr(st, "st_birthtime", None), st.st_mtime
        writes, runs = self.calls.wrote.get(path, []), self.calls.named.get(name, [])
        during = lambda t, start, end: t is not None and start - SLACK <= t <= end + SLACK  # noqa: E731
        created = [(s, e) for s, e, new in writes if new and during(born if born is not None else s, s, e)]
        # Without a creation time (Linux) a command proves nothing: it may have changed a file that was there before.
        created += [(s, e) for s, e in self.calls.made.get(path, []) if during(born, s, e)]
        if created:
            if not any(during(changed, s, e) for s, e in created):  # even a later edit by Claude may sit on top of one by you
                return False, "Claude made it, but it was changed later, maybe by you"
            if self.calls.asked_about(full, self.repo):
                return False, "Claude made it, and you wrote about it in a chat, so you may want to keep it"
            return True, f"Claude made it on {time.strftime('%b %-d', time.localtime(created[-1][0]))}"
        if any(during(born, s, e) for s, e in runs):
            return False, "it appeared while a command of Claude's that names it ran, but nothing shows that command made it, so it may be yours"
        if writes or runs:
            return False, "Claude's commands mention it, but nothing shows Claude made it"
        return False, "nothing shows Claude made it; it may be yours"


def came_from_outside(paths):
    """(files a browser, AirDrop, Mail or another app saved, files that could not be checked). macOS marks those; it does not mark what
    a command makes."""
    saved, unknown = [], []
    look = lambda some: run("/usr/bin/xattr", "-s", *some)  # noqa: E731 - -s: a link itself, not what it points to
    for i in range(0, len(paths) if sys.platform == "darwin" else 0, 200):
        listing, ok = look(paths[i:i + 200])
        for f in paths[i:i + 200] if not ok or OUTSIDE_MARK.search(listing) else ():
            listing, ok = look([f])
            if not ok or OUTSIDE_MARK.search(listing):
                (saved if ok else unknown).append(f)
    return saved, unknown


OUTSIDE_MARK = re.compile("com.apple.quarantine|kMDItemWhereFroms")
# {what a key starts with: what follows}. Looking for the fixed part first is far faster than one pattern for all.
KEYS = {start: re.compile(rb"(?<!\w)" * (not start.startswith((b"-", b":", b"P"))) + re.escape(start) + rest) for start, rest in (
    (b"-----BEGIN ", rb"[A-Z ]{0,40}PRIVATE KEY"), (b"AGE-SECRET-KEY-1", rb""), (b"sk_live_", rb"\w{10}"), (b"rk_live_", rb"\w{10}"),
    (b"sk-", rb"(?:(?:ant|proj|or|svcacct|admin)-\w|[A-Za-z0-9]{40})"), (b"AKIA", rb"[0-9A-Z]{16}\b"), (b"ASIA", rb"[0-9A-Z]{16}\b"),
    *((b"gh%c_" % c, rb"\w{30}") for c in b"pousr"), (b"github_pat_", rb"\w{20}"), (b"glpat-", rb"[\w-]{16}"), (b"xox", rb"[abeprs]-[\w-]"), (b"xapp-", rb"\d-\w"),
    (b"AIza", rb"[\w-]{35}"), (b"ya29.", rb"[\w-]{20}"), (b"hf_", rb"[A-Za-z0-9]{30}"), (b"npm_", rb"[A-Za-z0-9]{36}"), (b"pypi-AgE", rb"[\w-]{20}"),
    (b"SG.", rb"[\w-]{16,100}\.[\w-]{16}"), (b"whsec_", rb"\w{24}"), (b"sbp_", rb"[0-9a-f]{40}"), (b"dop_v1_", rb"[0-9a-f]{40}"), (b"vcp_", rb"\w{24}"),
    # a password in an address, but not an example or one for this Mac only
    (b"://", rb"[^\s:/@'\"<>]{0,200}:(?!(?i:password|passwd|pass|pwd?|secret|example|postgres|root|admin|test|changeme|user|token|x+|\*+|\.+|\$[A-Z_]{3,})@|<|\$[{(]|%[(s]|[{\[])"
             rb"[^\s@/'\"<>]{3,200}@(?!(?:localhost|host|127\.[\d.]+|\[::1\])(?![\w.-])|example\.)"))}


def secret_in(data):
    return any(start in data and pattern.search(data) for start, pattern in KEYS.items())


def holds_secret(paths):
    """The first file that holds a private key or an access token, whatever it is called. Of pictures and films only the beginning."""
    for path in paths:
        try:
            if stat.S_ISREG(os.stat(path).st_mode):  # reading a pipe would wait forever
                with open(path, "rb") as f:
                    tail = b""
                    while data := f.read(5_000_000):
                        if secret_in(tail + data):
                            return path
                        if Mentions.MEDIA.search(path) or f.tell() > BIG_FILE:
                            break
                        tail = data[-500:]  # a key cut in two by the end of a piece
        except OSError:
            continue
    return None


SETTINGS = (".zshrc", ".zprofile", ".zshenv", ".zlogin", ".bashrc", ".bash_profile", ".bash_aliases", ".profile", ".aliases", ".config/fish/config.fish", ".claude.json",
            ".codex/config.toml", ".cursor/mcp.json", "Library/Application Support/Claude/claude_desktop_config.json")


def servers(text):
    """The parts of Claude Code's own state file that start programs, each after the project it is for. The rest is history, which names
    everything."""
    def walk(x, at=""):
        if isinstance(x, dict):
            return [y for k, v in x.items() for y in ([f"{at} {json.dumps(v, ensure_ascii=False)}"] if k in ("mcpServers", "hooks") else walk(v, k))]
        return [y for v in x for y in walk(v)] if isinstance(x, list) else []
    try:
        return walk(json.loads(text))
    except ValueError:
        return [text]


def helpers(g):
    """The owner's own commands, skills, agents and hook scripts, as texts."""
    out, limit = [], 5000
    for name in ("commands", "agents", "hooks", "skills"):
        for folder, dirs, files in os.walk(claude_dir() / name, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in PACKAGES | CACHES | {".git"})
            for f in (Path(folder, n) for n in sorted(files) if not Mentions.MEDIA.search(n)):
                if len(out) >= limit:
                    g.unchecked.append(f"whether your own skills use something (more than {limit} files)")
                    return out
                try:
                    if f.is_file() and f.stat().st_size <= Mentions.SMALL:
                        out.append(f.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    g.unchecked.append(f"whether {short(f)} uses something (it cannot be read)")
    return out


def stands_alone(word, text):
    """Whether word is in text with no letter, digit, "_" or "-" on either side. A pattern per word says the same, many times slower."""
    joined = lambda c: c == "-" or c == "_" or c.isalnum()  # noqa: E731
    at = text.find(word)
    while at >= 0:
        if not (at and joined(text[at - 1])) and not joined(text[at + len(word):at + len(word) + 1]):
            return True
        at = text.find(word, at + 1)
    return False


class Mentions:
    """What names a file: everything git tracks or would track, small ignored text files, the repos around and inside this one, and the
    few places outside that run things. All of it is read once for all the leftovers of a project."""

    OPAQUE = re.compile(r"\.(?:blend|aep|psd|psb|ai|xd|drp|indd|sketch|fig|fcpbundle|logicx|als|pages|key|numbers|flp|band|max|m[ab]|c4d|afdesign|afphoto|skp|kra|xcf)(?:/|$)", re.I)
    MEDIA = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|heic|tiff?|bmp|ico|mp[34]|m4[av]|mov|webm|avi|mkv|wav|flac|ogg|woff2?|ttf|otf|eot|zip|t?gz|bz2|xz|7z|wasm|so|dylib|a|o|class|jar|pyc)$", re.I)
    ZIPPED = (".docx", ".pptx", ".xlsx")
    PROSE = (".md", ".mdx", ".txt", ".rst", ".adoc")
    CHUNK = 16_000_000
    SMALL = 1_000_000  # bytes; bigger ignored files are output, not something that uses a file
    MANY = 5000
    UNPACKED = 200_000_000  # bytes; a small packed file can hold any amount

    def __init__(self, repo, units, helpers=()):
        self.repo, self.unread, self.opaque, self.unsearched = repo, [], None, 0
        self.full, self.loose, self.around, self.short = {}, {}, {}, {}  # word: items. Whole names; without extension; folders above; tiny ones
        self.folders, self.numbered = {}, {}  # "shots/" and "/shots"; "frame-" for frame-001.png
        self.hits = {rel: {} for rel in units}  # item: {file that names it: (kind of file, whether it was the whole name)}
        for rel in units:
            self._spell(rel)
        self.plain = {w for ws in (self.loose, self.around) for w in ws if w in self.tokens(w)}  # the others need a plain text search
        self.spaced = any(" " in w for w in self.full)
        # Most files hold none of these. Words that share an ending or a beginning are skipped together when a text does not have that.
        self.groups = []
        for words, key, kind in ((self.full, lambda w: os.path.splitext(w)[1], "whole"), (self.folders, lambda w: w[:4], "folder"), (self.numbered, lambda w: w[:4], "numbered"),
                                 ({w: r for ws in (self.loose, self.around) for w, r in ws.items() if w not in self.plain}, lambda w: w[:4], "odd")):
            together = {}
            for w in words:
                together.setdefault(key(w), []).append(w)
            self.groups += [(k, ws, kind) for k, ws in together.items()]
        self.names = sorted({(n, rel) for rel in units for n in self._files(rel)})
        self.every_name = "\n".join(n for n, _ in self.names)
        for path, kind in self._files_to_read():
            try:
                for text in self.read(path):
                    self._search(path, kind, text)
            except (OSError, EOFError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):  # damaged, locked, or made to fill the memory
                self.unread.append(os.path.relpath(path, repo))
        written = lambda text: re.sub(r"(?<![\w/])~(?=/)|\$HOME\b|\$\{HOME\}", lambda _: str(home()), text)  # noqa: E731
        there, settings = guard.naming(repo), [written(x) for x in self._settings()]
        self.outside, self.helpers = "\n".join(settings), [written(x) for x in helpers]  # helpers talk about many files, so there only a path counts
        # "cd ~/code/app", and "python3 tmp/a.py" further on
        self.from_here = "\n".join(x for x in (*settings, *self.helpers) if there(x))

    def _settings(self):
        """The owner's own settings that run things: shell startup files, Claude's settings, and the servers Claude and other apps start."""
        claude = [d / n for d in dict.fromkeys((home() / ".claude", claude_dir())) for n in ("settings.json", "settings.local.json", "CLAUDE.md", ".claude.json")]
        for f in (*(home() / n for n in SETTINGS), *claude):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                self.unread.append(short(f))
                continue
            yield from servers(text) if f.name == ".claude.json" else [text]

    def _files(self, rel):
        full = os.path.join(self.repo, rel)
        return {same_name(os.path.basename(f)) for f in files_in(full)} | {same_name(os.path.basename(rel))}

    def _spell(self, rel):
        """How a project could name this item: each file name whole, or without its extension as imports do, or in a web address; and the
        folders it is in, for code that reads a whole folder."""
        def add(where, word):
            if word:
                (where if len(word) > 2 else self.short).setdefault(same_name(word), set()).add(rel)
        folder = os.path.isdir(os.path.join(self.repo, rel))
        for name in self._files(rel):
            whole = "." in name[1:] or (len(name) > 6 and re.search(r"[\d_-]", name))  # "screenshots" is also an everyday word
            for x in {name, quote(name), quote(name, safe="()"), re.sub(r"@\dx(?=\.)", "", name)}:  # logo@2x.png
                add(self.full if whole and len(x) > 4 else self.loose, x)
            add(self.loose, os.path.splitext(name)[0])
            add(self.loose, name.split(".")[0])  # types.d.ts
            before = re.match(r"(.{3,}?)\d+$", os.path.splitext(name)[0])
            if before:
                add(self.numbered, before[1])
        if folder:
            for x in (f"{os.path.basename(rel)}/", f"/{os.path.basename(rel)}"):
                add(self.folders, x)
        for parent in Path(rel).parts[:-1]:
            add(self.around, parent)

    def _files_to_read(self):
        repo, files = self.repo, {}
        listed, ok = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        ignored, ok_too = git(repo, "ls-files", "-z", "--others", "--ignored", "--exclude-standard")
        if not (ok and ok_too):
            raise RuntimeError("git could not list its files")
        hooks, _ = run("git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")  # git() hides them on purpose
        files.update((str(h), "") for h in Path(hooks.strip() or f"{repo}/.git/hooks").glob("*") if h.suffix != ".sample")
        own = re.sub(r"[^A-Za-z0-9]", "-", repo)  # how Claude Code names a project's folder
        for f in claude_dir().glob("projects/*/memory/**/*.md"):
            files[str(f)] = "memory" if f.relative_to(claude_dir() / "projects").parts[0].startswith(own) else "other memory"
        above, _ = git(repo, "rev-parse", "--show-superproject-working-tree")
        inner, _ = git(repo, "ls-files", "-z", "--stage")
        related = [above] if above else []
        related += [os.path.join(repo, x.split("\t", 1)[1]) for x in inner.split("\0") if x.startswith("160000 ")]
        for other in related:
            names, _ = git(other, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
            files.update((os.path.join(other, x), "") for x in names.split("\0") if x and not self.OPAQUE.search(x) and not x.endswith("ignore"))
        extra = []
        for x in ignored.split("\0"):
            parts = x.split("/")
            if x and not (PACKAGES | CACHES | BUILDS).intersection(parts[:-1]) and parts[-1] != ".DS_Store":
                path = os.path.join(repo, x)
                important = re.match(r"(?:.*/)?(?:\.(?:claude/|vscode/|env|mcp\.json|vercel/project)|CLAUDE[^/]*\.md|AGENTS[^/]*\.md)|.*hand-?off", x, re.I)
                if important or x.lower().endswith((".prproj", *self.ZIPPED)) or self.OPAQUE.search(x):
                    listed += "\0" + x
                elif not self.MEDIA.search(x) and os.path.isfile(path) and os.path.getsize(path) <= self.SMALL:
                    extra.append(path)
        self.unsearched = max(0, len(extra) - self.MANY)
        files.update((p, "ignored") for p in extra[:self.MANY])
        for x in listed.split("\0"):
            if self.OPAQUE.search(x):
                self.opaque = self.opaque or x
            elif x and not os.path.basename(x).startswith("~$") and not x.endswith("ignore"):
                files[os.path.join(repo, x)] = "handoff" if re.search(r"hand-?off", x, re.I) and "node_modules/" not in x else ""
        return files.items()

    def _search(self, path, kind, text):
        more = text  # the same text with what shells, JSON, web pages and addresses escape written out
        if "\\" in text:
            more = re.sub(r"\\u([0-9a-f]{4})", lambda m: chr(int(m[1], 16)), more).replace("\\n", "\n").replace("\\t", "\t")
            more = re.sub(r"\\([^A-Za-z0-9])", r"\1", more)
        more = unquote(html.unescape(more) if "&" in more else more)
        text += ("\n" + same_name(more) if more != text else "") + ("\n" + more.replace("+", " ") if self.spaced and "+" in more else "")
        prose = path.lower().endswith(self.PROSE)
        present = [(w, how) for key, words, how in self.groups if key in text for w in words if w in text]
        if len(text) < self.SMALL // 4:
            tokens = self.tokens(text)
            found = {w for w in self.plain if w in tokens} if len(self.plain) < len(tokens) else self.plain & tokens
            found |= {w for w, how in present if how == "odd"}
            alone = found.__contains__
        else:  # splitting a huge file into words takes longer than looking for each
            alone = lambda word: stands_alone(word, text)  # noqa: E731
        for word, how in present:
            if how == "whole":
                self._hit(self.full[word], path, kind, True)
            elif how == "folder" and kind != "other memory":  # "/tmp" in another project's notes is another folder
                self._hit(self.folders[word], path, kind, True)
            elif how == "numbered" and re.search(re.escape(word) + r"['\"`{%$#*]", text):  # "frame-" + str(n)
                self._hit(self.numbered[word], path, kind, False)
        for word, rels in self.loose.items():
            if alone(word):
                self._hit(rels, path, kind, False)
        for word, rels in self.around.items():
            if word in text and (re.search(rf"""[/'"`]{re.escape(word)}(?![\w-])|(?<![\w-]){re.escape(word)}/""", text) if prose else alone(word)):
                self._hit(rels, path, kind, False)
        if self.short:  # "./x1" or "icons/1.png": only as the last part of a path, or "1" would be everywhere
            for word in set(re.findall(r"/([^\s/'\"`]{1,2})(?=['\"`\s.,;)]|$)", text)) & self.short.keys():
                self._hit(self.short[word], path, kind, False)
        patterns, end = set(), r"[\s'\"`(),;=]"
        for m in re.finditer(r"\*|%\d*[sdi]|[$#]?\{[^\s{}]{0,40}\}", text):
            before, after = re.split(end, text[max(0, m.start() - 100):m.start()])[-1], re.split(end, text[m.start():m.start() + 100], maxsplit=1)[0]
            patterns.add(before + after)
        for pattern in patterns:
            last = re.sub(r"%\d*[sdi]|[$#]?\{[^}]*\}?", "*", pattern).rsplit("/", 1)[-1]
            if len(re.sub(r"\*|\.\w+$", "", last)) > 2 and all(x in self.every_name for x in last.split("*")):  # "*.png" alone could mean any picture
                self._hit({rel for name, rel in self.names if fnmatch.fnmatchcase(name, last.replace("[", "[[]"))}, path, kind, False)

    def _hit(self, rels, path, kind, whole):
        for rel in rels:
            if not inside_text(path, os.path.join(self.repo, rel)):
                before = self.hits[rel].get(path, (kind, False))
                self.hits[rel][path] = (kind, whole or before[1])

    @staticmethod
    def tokens(text):
        """Every word of a text, also the parts between dots, since imports use those, and without the marks around it."""
        found = set(WORD.findall(text))
        found |= {w.strip("_~.") for w in found}
        dotted = [w for w in found if "." in w[1:]]
        return found | {w.rsplit(".", 1)[0] for w in dotted} | {p for w in dotted for p in w.split(".")}

    def read(self, path):
        """The text of a file in lower case, piece by piece. Of a binary, whatever text it holds. A link's text is where it points."""
        low = path.lower()
        if os.path.islink(path):
            yield same_name(os.readlink(path))
        elif not os.path.isfile(path) or self.MEDIA.search(path):
            return
        else:
            with open(path, "rb") as f:
                start = f.read(8192)
            if low.endswith(self.ZIPPED) and start and not start.startswith(b"version https://git-lfs"):
                with zipfile.ZipFile(path) as z:
                    parts = [x for x in z.infolist() if x.filename.endswith((".xml", ".rels"))]
                    if sum(x.file_size for x in parts) > self.UNPACKED:
                        raise OSError("too big")
                    yield same_name(" ".join(z.read(x).decode("utf-8", "replace") for x in parts))
                return
            with (gzip.open if low.endswith(".prproj") and start[:2] == b"\x1f\x8b" else open)(path, "rb") as f:
                tail, total = b"", 0
                while data := f.read(self.CHUNK):
                    total += len(data)
                    if total > self.UNPACKED and low.endswith(".prproj"):
                        raise OSError("too big")
                    yield same_name((tail + data).decode("utf-8", "replace"))
                    if b"\0" in data[:8192]:
                        yield same_name((tail + data).decode("utf-16-le", "replace"))
                    tail = data[-2000:]  # a name cut in two by the end of a piece

    def of(self, rel):
        """(hard reasons, soft reasons). Being named in full by a handoff or Claude's memory is hard: the next session needs it. A bare
        word there, like "home" for home.png, is only a reason to ask."""
        hard, soft, users = [], [], []
        for path, (kind, whole) in sorted(self.hits[rel].items()):
            name = os.path.relpath(path, self.repo) if "memory" not in kind else os.path.basename(path)
            if whole and kind == "handoff":
                hard.append(f"a handoff names it ({name})")
            elif whole and "memory" in kind:
                hard.append(f"Claude's memory names it ({name})")
            elif kind != "other memory":
                users.append(f"{name} (ignored by git too)" if kind == "ignored" else f"Claude's memory ({name})" if kind == "memory" else name)
        if users:
            soft.append("named in " + ", ".join(users[:3]) + (f" and {len(users) - 3} more files" if len(users) > 3 else ""))
        full, beside = guard.naming(os.path.join(self.repo, rel)), re.compile(r"(?<![\w./-])(?:\./)?" + re.escape(rel) + r"(?![\w.-])")
        if full(self.outside) or any(map(full, self.helpers)) or beside.search(self.from_here) or any(len(n) > 7 and "." in n and n in self.outside.casefold() for n in self._files(rel)):
            soft.append("named in your shell or Claude settings")
        if self.unread:
            soft.append(f"{self.unread[0]} could not be searched, and may name it")
        if self.opaque:
            soft.append(f"{self.opaque} cannot be searched, and may use it")
        if self.unsearched:
            soft.append(f"{self.unsearched} ignored files were too many to search")
        if len(os.path.splitext(os.path.basename(rel))[0]) < 3:
            soft.append("its name is too short to search for")
        return hard[:1], soft


def look(folders, picked=None):
    """(items, skipped projects, what could not be checked). picked: see Calls."""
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
    worth = [(repo, rel) for repo, units in wanted.items() for rel in units if not rebuilt(repo, rel)]
    calls = Calls([n for repo, rel in worth for n in (os.path.basename(rel), *map(os.path.basename, files_in(os.path.join(repo, rel))))],
                  {part for _, rel in worth for part in Path(rel).parts}, wanted, picked)
    own = helpers(g) if worth else []
    for repo, units in wanted.items():
        try:
            rows += find(g, repo, units, calls, own)
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the owner must hear that this project was not checked
            g.unchecked.append(f"{short(repo)} ({type(e).__name__}: {e})")
    if passed_over:
        skipped.append((f"{passed_over} protected files or folders", "secrets, databases, archives, documents or app projects are never offered"))
    return rows, skipped, list(dict.fromkeys(g.unchecked))


def talked_about(g, repo, names):
    """(which of these file names, which paths in this repo) running sessions elsewhere used in lines about it. None: a chat could not be read."""
    found, paths = set(), set()
    plain_names = {n: typed(n) for n in names}
    odd = [n for n in names if not WORD.fullmatch(typed(n)) or n.strip("_~.") != n]
    for sid, live, f in g.chats(0):
        try:
            data = f.read_bytes() if live else b""
        except OSError:
            return None
        at = g.live.get(sid)
        ways = {*spellings(repo), *home_ways(repo), *([os.path.relpath(repo, at)] if at and os.path.isabs(at) and not inside(home(), at) else [])}  # "../app"
        coded = {x for w in ways for x in in_json(w)}
        if not any(w in data for w in coded):
            continue
        within = re.compile("(?:" + "|".join(re.escape(typed(w)) for w in ways) + r")/((?:\\ |[^\s'\"`,;:()\\])+)")
        for line in data.splitlines():
            about = any(w in line for w in coded)
            if len(line) < 5_000_000 and (about or b'"tool_use"' in line or b'"user"' in line):
                text = typed(re.sub(r"\\[nrt]", " ", line.decode("utf-8", "replace")))  # or "\nhero.png" reads as "nhero.png"
                found |= names & Mentions.tokens(text) if len(line) < 200_000 else {n for n, t in plain_names.items() if t in text}
                found |= {n for n in odd if plain_names[n] in text}
                for x in within.findall(text) if about else ():
                    x, glob = x.replace("\\ ", " "), re.search(r"[*?{\[]", x)
                    paths.add((x[:glob.start()].rpartition("/")[0] if glob else x).rstrip("/."))
    return found, paths - {""}


def find(g, repo, units, calls, own=()):
    maker, loose, out, sure = Maker(calls, repo), {}, [], []
    mentions = Mentions(repo, [rel for rel in units if not rebuilt(repo, rel)], own)
    called = {rel: {same_name(n) for n in (os.path.basename(rel), *(() if rebuilt(repo, rel) else map(os.path.basename, files_in(os.path.join(repo, rel)))))} for rel in units}
    live = talked_about(g, repo, set().union(*called.values()))
    for rel, ignored in units.items():
        full, name = os.path.join(repo, rel), os.path.basename(rel)
        folder = os.path.isdir(full)
        total, newest, blocked = tree(full)
        output = rebuilt(repo, rel)
        if not total or (output and (total < BIG_REBUILD or (name in PACKAGES and quiet_for(g, repo) < DORMANT * DAY))):
            continue
        hard, soft, proof = g.holds(full), [], []
        if blocked:
            hard.append("parts of it cannot be read")
        if folder and guard.find(full, {".git"}):
            hard.append("a git repo is inside")
        if live is None or called[rel] & live[0] or any(inside_text(typed(rel), p) for p in live[1]):
            hard.append("a running session talks about it")
        if g.scheduled(full, repo) and not any("starts by itself" in w for w in hard):
            hard.append("something that starts by itself (a login item or a cron job) uses it")
        if any(rel in c and inside(g.cwds.get(p, "/"), repo) for p, c in g.commands):
            hard.append("a running program was started with it")
        if output:
            recipe = any(os.path.exists(os.path.join(os.path.dirname(full), x)) for x in ("package.json", "requirements.txt", "pyproject.toml", "Podfile", "uv.lock"))
            soft.append(("a fresh install downloads it again" if recipe else "no list of packages next to it, so nothing shows it could be installed again") if name in PACKAGES else "a cache the next build makes again" if name in CACHES else
                        "looks like build output, contents not checked: look inside, and make sure the project's own build makes it")
        else:
            if not ignored:
                soft.append("not committed and not ignored by git, so it may be unfinished work")
            made, words = maker.proof(rel)
            (proof if made else soft).append(words)
            if (key := holds_secret(files_in(full))):
                hard.append(f"{os.path.basename(key)} holds a private key or an access token")
            if (big := next((f for f in files_in(full) if os.path.lexists(f) and os.lstat(f).st_size > BIG_FILE and not Mentions.MEDIA.search(f)), None)):
                soft.append(f"{os.path.basename(big)} is too big to search for secrets")
            if (data := next((f for f in files_in(full) if DATA.search(f)), None)):
                soft.append(f"{os.path.basename(data)} is data, which may be slow or impossible to make again")
            named, users = mentions.of(rel)
            hard += named
            soft += users
        if g.now - newest < QUIET * DAY:
            soft.append(f"changed {ago(g.now - newest)} ago")
        row = dict(rel=rel, full=full, bytes=total, newest=newest, hard=hard, soft=soft, proof=[*proof, "nothing in this project mentions it", f"unchanged for {ago(g.now - newest)}"])
        if not hard and not soft:
            sure.append(row)
        out.append(row)
    saved, unknown = came_from_outside([f for r in sure for f in files_in(r["full"])])
    for row in sure:
        for files, what in ((saved, "a browser or another app saved {}, so it may be yours"), (unknown, "could not check whether a browser or another app saved {}")):
            mine = [os.path.basename(f) for f in files if inside_text(f, row["full"])]
            if mine:
                row["soft"].append(what.format(", ".join(mine[:3])))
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
    lines += [plain(f"Skipped {short(repo)}: {why}") for repo, why in skipped] + [plain(f"COULD NOT CHECK: {u}") for u in unchecked]
    if not shown and not unchecked:
        lines.append("Nothing to clean in the projects that were checked.")
    plan = dict(folders=args.folders, items=items, skipped=skipped, unchecked=unchecked, shown=shown)
    print(json.dumps(plan, indent=1) if args.json else "\n".join(lines), flush=True)  # first: the disk may be too full to save anything
    try:
        guard.save_plan(guard.plan_file(state("")), plan)
    except OSError as e:
        print(f"\nThis scan could not be saved ({e}), so `clean` will not work until there is room.", file=sys.stderr)
        return 1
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
    # Picking an item by name is no wish to keep it. After "all the safe ones" a name can still mean "but not that one".
    asked = None
    if not any(x.endswith(":safe") for x in args.ids):
        items = [[f for p in i["paths"] for f in files_in(p)] for i in picked.values()]
        asked = os.environ.get("CLAUDE_CODE_SESSION_ID", ""), plan["made"], {f: {same_name(os.path.basename(x)) for x in files} for files in items for f in files}
    fresh, skipped, unchecked = look(plan["folders"] or repos, asked)
    fresh, good, freed = {i["id"]: i for i in fresh}, 0, 0
    trouble = [f"{short(r)}: {why}" for r, why in skipped if r in repos] + unchecked
    for key, was in picked.items():
        outcome = objection(was, fresh.get(key), trouble) or ("left alone, it changed a moment ago" if fingerprint(was["paths"]) != was["mark"] else "")
        if not outcome:
            left = trash(was["paths"])
            outcome = f"{len(left)} of {len(was['paths'])} could not be moved" if left else "in the Trash"
        done = outcome == "in the Trash"
        good, freed = good + done, freed + (was["bytes"] if done else 0)
        print(f"{'done' if done else 'NOT DONE'}  {key}  {was['title']}: {plain(outcome)}", flush=True)
        try:
            guard.record(state("log.jsonl"), dict(when=time.strftime("%Y-%m-%d %H:%M:%S"), what=was["title"], paths=was["paths"], why=was["why"], outcome=outcome))
        except OSError as e:
            print(f"  (not written to the log: {e})", file=sys.stderr)
    for r in before:
        if state_of(r) != before[r]:
            print(f"WARNING: tracked files in {short(r)} changed while this ran. Nothing here touches tracked files; check what else is working there.")
    print(f"\n{good} of {len(picked)} done, {size(freed)}. Space comes back when the Trash is emptied. "
          f"Where each file was is in {short(state('log.jsonl'))}.")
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
    if args.do == "scan":
        args.folders = [os.path.abspath(os.path.expanduser(f)) for f in args.folders]  # clean may run from another folder
    os.nice(10)
    return scan(args) if args.do == "scan" else clean(args)


if __name__ == "__main__":
    sys.exit(main())
