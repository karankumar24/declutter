<div align="center">

<img src="docs/banner.png" alt="declutter" width="720">

# Less code, same app

**Name a part of your codebase, and Claude clears out what it no longer needs and simplifies what's more complicated than its job. It proves each change is safe, touches nothing until you say so, and can clean up its own leftovers too.**

<a href="#install"><img src="https://img.shields.io/badge/Claude_Code-skill-D97757?style=flat-square" alt="Claude Code skill"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT license"></a>

</div>

---

Codebases collect leftovers: a helper nothing calls since the refactor, a package nobody imports, a README section about a setting that's gone. Ask an agent to "clean up" and it either deletes something that was quietly still in use, or plays it safe and removes nothing. declutter makes it show proof for every removal and wait for your OK.

You type `/declutter src/billing`. Claude confirms which files that covers, searches, and comes back with:

```text
Remove
1. src/billing/legacy-invoice.ts: nothing imports it.
   git grep "legacy-invoice"  →  only the file itself.
2. date-fns-tz: installed, but never imported.
   git grep "date-fns-tz"  →  only package.json.
3. The README's "Billing" section explains BILLING_V1_ENDPOINT, which no code reads.

Simplify
4. ReportFactory and ReportBase serve one report type. Callers could use PdfReport directly.
   Added two years ago "to prepare for CSV reports". None came. Same output for all 3 callers.

Asking first
- applyLegacyDiscount() isn't called anywhere, but it was added last week.
  Is it unfinished, or dead?
```

You say "1 to 4". Claude removes them in small batches, fixes the README, runs the same checks it ran before it started, and tells you what went, what stayed and how to undo it.

## How it works

- **Scope first.** A folder, `branch`, `uncommitted`, `repo`, or a feature in plain words. On its own, `/declutter` means what this session added.
- **Proof for everything.** Each item shows the search it ran and what came back. A dead-code tool's report is only a lead: code hides in built paths, config and conventions, and declutter knows [where to look](skills/declutter/references/proof.md).
- **It judges complexity, not looks.** A factory for one kind of thing, a layer that only passes calls on, a total kept in two places: those can go, once it has shown that nobody can tell the difference. Retries, locks, odd rounding and support for an old app stay. It reads the commit history to learn [why something is there](skills/declutter/references/complexity.md) before it calls it needless.
- **Unsure means it asks.** Code nothing calls *yet*, a flag that's off everywhere, or anything that looks deliberate becomes a question. "It's old" never counts as proof.
- **Git is the undo.** It only edits files that are committed, puts back any batch that breaks a check, and never commits. It leaves your uncommitted work alone unless you point it there, and then it saves a copy you can go back to first.
- **It remembers.** What you approved but didn't finish is there next time, and what you declined isn't brought up again.

## Files Claude left behind

Sessions leave screenshots, test renders, reports and old builds inside projects. Git ignores most of them, so they pile up unseen.

```text
/declutter claude
```

A script goes through every project Claude has worked in, or just the folder you name. It calls a file safe only when git ignores it, one of Claude's own commands or file writes made exactly that file, you never named it in a chat, nothing in the project mentions it (not even files git ignores), and it has been quiet for 3 days. Files a handoff or Claude's memory names are never offered. If a file might be yours, it says so and asks. Projects another session is working in are skipped. What you pick goes to the Trash.

For leftovers outside your projects, like dev servers, worktrees, temporary files and old chats, there's [sweep](https://github.com/karankumar24/sweep).

## Install

Paste this in your terminal:

```bash
DIR=$(mktemp -d)
git clone --depth 1 https://github.com/karankumar24/declutter.git "$DIR"
mkdir -p ~/.claude/skills/declutter
cp -R "$DIR/skills/declutter/." ~/.claude/skills/declutter/
rm -rf "$DIR"
```

Then type `/declutter` in Claude Code, or just ask: "declutter src/billing" or "clean up the files Claude left in this project". Either way nothing changes until you say yes. Run the same lines again to update. `/declutter claude` needs Python 3.9 and macOS 15, or Linux with `gio` or `trash-cli`.

<details>
<summary>Or install it as a plugin</summary>

A plugin updates with one command (`claude plugin update declutter@declutter`), but its command becomes `/declutter:declutter`. Pick one way, not both.

```
/plugin marketplace add karankumar24/declutter
```

```
/plugin install declutter@declutter
```

</details>

## Your data

No network calls of its own and no telemetry. To find dead code, Claude may run tools like knip or vulture, which your package manager downloads without adding them to your project. `/declutter claude` reads your Claude chats on your machine to see which files Claude made. A short record per project and the last scan live in `~/.claude/declutter/`. [SECURITY.md](SECURITY.md) has the details.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says what fits. MIT licensed.
