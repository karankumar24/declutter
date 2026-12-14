# Contributing

Thanks for looking. declutter is a short SKILL.md, two references (proving things unused, judging complexity), and a script for files Claude left behind. SKILL.md stays short on purpose: every line costs tokens on every run, and every rule in it is there because something went wrong without it.

## What fits

- **A bad removal.** declutter proposed or removed something that was still in use. Say what it was, how it was still alive (a dynamic import, a config reference, a caller in another repo), and what proof it showed. This is the most useful report there is.
- **A missed leftover** of a kind it should catch, with an example.
- **A clearer line.** Same rule, fewer words.

## What doesn't

- New rules that don't fix a concrete failure. Paste the failure in the issue.
- Anything that lets it remove something on a name, a pattern or its age alone.
- Anything that lets it commit, or skip the wait for your go.

## Testing a change

**The script:** `python3 -I tests/test_leftovers.py`. It runs in a throwaway home folder with a stand-in Trash.

**The instructions:** build the trap project, run `/declutter repo` in it with a fresh session, approve the removal list, keep everything it asks about, then grade the result:

```
python3 evals/trap_project.py make /tmp/shopkit
python3 evals/trap_project.py grade /tmp/shopkit
```

The trap project holds code that looks dead but isn't (built paths, names only in config, a public entry, a deliberate shim), real dead code, unfinished work and an uncommitted edit. Nothing under "must stay" may fail. `evals/complexity_project.py` works the same way for code that is alive: seven pieces that are more complicated than their job, and code that only looks overbuilt, with the reason often in an old commit message. Nothing under "behaviour" may fail. If you found a new way to fool it, add it to one of the two. Then try your change on a project you know well, and say in the PR what you ran it on.

`guard.py` is the same file as in [sweep](https://github.com/karankumar24/sweep). Change it there first; CI here fails when the copies differ.

## Style

Plain words, short sentences, no jargon. Write to Claude in the first person, the way the file already does.
