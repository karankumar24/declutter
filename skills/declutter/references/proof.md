# Proving something is unused

- [Where code hides from a search](#where-code-hides-from-a-search)
- [Looks dead, isn't](#looks-dead-isnt)
- [Tools by language](#tools-by-language)
- [Docs and comments](#docs-and-comments)

## Where code hides from a search

Try each that could apply before calling something dead. Search for the bare name, not just the import path, with `git grep -n --untracked <name>` from the top of the repo. It covers hidden files such as `.eslintrc.json` and `.github/`, which `rg` skips unless you add `--hidden`. Without `--untracked` it misses new files that aren't committed yet, and from a subfolder it searches only that folder.

That search still skips two places. Look there too before you call code dead:

- **Files git ignores,** such as `.env` and generated code: `git grep -l --untracked --no-exclude-standard <name> -- ':(exclude,glob)**/node_modules/**'`, with the same kind of exclude for `dist`, `.venv` and other installed or built folders. `-l` prints only file names, so nothing secret from `.env` ends up in the chat.
- **Other branches, stashes and worktrees:** `git grep -l <name> $(git for-each-ref --format='%(refname)' refs/heads refs/remotes) $(git stash list --format=%H)`, and the first search again in each folder `git worktree list` shows. Every branch that still has the code itself shows up; what counts is a file that *uses* it. Used only there means someone is working on it: ask. Deleting it would merge without a conflict and break their code.

- **Paths built from strings:** ``import(`./pages/${name}`)``, `require(dir + file)`, `glob("handlers/*")`, `fs.readdir` on its folder, `importlib.import_module`, `getattr`, `const_get`. Look for code that loads from the folder, not for the file's name.
- **Conventions:** frameworks call files by where they sit (routes, pages, middleware, migrations, `conftest.py`, `*.stories.*`, `*.d.ts`). Nothing imports them.
- **Config and manifests:** `package.json` (`bin`, `exports`, `main`, `scripts`, `sideEffects`), plugin names without their prefix (`"react"` for `eslint-plugin-react`), `pyproject.toml` entry points, tsconfig paths, Dockerfiles, CI, cron, `vercel.json`.
- **Packages without an import:** command-line tools used in scripts or CI, peer dependencies, type packages, presets, polyfills, loaders, packages loaded by name at run time.
- **Other names:** re-exports and barrels, aliases, decorators and registries, dependency injection, template files, CSS classes assembled from parts, translation keys built from variables.
- **Outside the repo:** published packages, public endpoints, webhooks, other repos, scheduled jobs, mobile apps on an old version. Search can't see these. Ask.

## Looks dead, isn't

Never propose these as clutter: database migrations, licences and notices, lockfiles, `.env.example`, security headers and checks, error handling for rare cases, accessibility text, test fixtures a test reads by folder, generated files something regenerates, notes written for the next session (handoffs, `CLAUDE.md`, memory), and anything kept for legal or audit reasons.

## Tools by language

Run them without adding them to the project. Read the project's own config for them first.

| Language | Run | It can't see |
|---|---|---|
| JS, TS | `npx --yes knip --no-progress` (files, exports, packages) | entry points it wasn't told about (everything under a missed one looks dead), computed imports. It leaves out what the entry file exports unless you add `--include-entry-exports`. Never use `--fix` |
| Python | `uvx vulture <src>` for code, `uvx ruff check --select F401,F841` for imports and variables | `getattr`, framework hooks, `__init__.py` re-exports. vulture gives unused functions and classes 60%, so a higher `--min-confidence` hides them; expect false alarms |
| Python packages | `deptry .`, only inside the project's own environment | packages used only as plugins or commands |
| Go | `go run golang.org/x/tools/cmd/deadcode@latest ./...`, then again with `-test`: what only the first lists is used by tests alone | libraries (it starts from `main`), other build tags |
| Rust | `cargo machete` for packages (reads text, so confirm each); compiler warnings for code | macros, build scripts, features that are off |
| Swift | `periphery scan` | Objective-C, Interface Builder, public API |

No tool, or it can't run: say so, and use `git grep -n -w --untracked <name>` (always a path or a git command: plain `rg` can sit waiting for input) plus the list above. depcheck is no longer maintained; use knip.

If a tool reports a huge share of the project as dead, its setup is wrong, not the project.

## Docs and comments

A doc is stale when a claim in it is false, not when it is old. For each claim, check the command, path, flag, setting or behaviour it names against the code. Fix what is wrong, cut what the code already says, keep the why. When a doc is only history, ask: history may be the point.

For files agents read (`CLAUDE.md`, `AGENTS.md`), keep what can't be learned from the code: decisions, reasons, traps, commands that aren't obvious.
