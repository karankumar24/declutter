# Security

## What declutter does

**Cleaning code** is a set of instructions for Claude, with no script involved. Claude:

- reads files in your project, and runs searches, git and your own checks
- may run a dead-code tool through `npx`, `uvx` or `go run`. That downloads the tool, but adds nothing to your project
- edits or removes only what you approve, and only files that are committed as they stand, so `git restore` brings them back. Point it at uncommitted work and it saves a diff of it first. Files git doesn't track go to the Trash
- keeps a short record of what you approved and declined in `~/.claude/declutter/`
- never commits and makes no backup copies

**`/declutter claude`** uses a script, `leftovers.py`. It makes no network calls. It reads the projects Claude has worked in, Claude Code's chats and session list in `~/.claude`, and the keep list in `~/.claude/sweep/keep/` if you have one. It writes the last scan and a log of what it moved to `~/.claude/declutter/`, readable only by you. It moves files to the Trash only for ids you were shown in the last 2 hours, after proving each one again.

The script refuses tracked files, projects another session is working in, files a handoff or Claude's memory names, secrets and databases (`.env*`, keys, `*.sqlite` and the like), repos inside repos, links, and anything on your keep list. There is no flag that overrides this.

## Limits

The script enforces its own rules. The rules for cleaning code, and asking before anything goes, are instructions Claude follows the way it follows any prompt. Read the list before you approve it, and keep your work committed.

## Reporting a problem

If declutter removed something its rules say it must keep, or acted without your go, please open an issue with what happened. If it involves secrets or private code, report it privately instead: open this repository's **Security** tab and choose **Report a vulnerability**.
