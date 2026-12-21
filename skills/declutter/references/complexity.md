# Judging complexity

- [The two kinds](#the-two-kinds)
- [What to look for](#what-to-look-for)
- [Looks needless, isn't](#looks-needless-isnt)
- [The test](#the-test)
- [Proving nothing changes](#proving-nothing-changes)
- [What to propose, and what to leave](#what-to-propose-and-what-to-leave)

## The two kinds

Some complexity belongs to the problem: tax rules, time zones, money that must not move twice, an old app still sending the old field. It stays, however ugly. The rest came from how the code was written: a layer for a second case that never arrived, a state kept in two places. Only that kind goes.

You can't tell them apart by looking at the code alone. **Find out why it is there first:** `git log -S<text> --format='%h %ad %s%n%b' -- <file>` and `git blame`, the message of the commit that added it, then comments, docs, tests and the issue it names. A commit message is often the only place the reason was written down.

- The reason still holds: it stays.
- The reason is gone, and you can show that: a candidate.
- **A plan is not a reason.** "Get ready for S3", "in case we need another one" and "the natural place for a second listener" describe a future. If it hasn't come after some months, and no branch, issue or note is working on it, it's a candidate: propose it, and name the plan and its date so I can say if it's still coming.
- No reason found: say so, and judge by what it does for the callers it has today.

## What to look for

Read the scope as a newcomer who has to change it tomorrow. Then go through it once more and answer these from the code, not from memory. Each yes is a candidate for the table and the test below:

1. **Every argument, option and setting:** what does each caller, config file and environment pass? Always the same: the choice is needless. A true/false that each caller writes out, and that picks between two jobs with little in common: that's two functions.
2. **Every class, wrapper and extra file:** what would a caller lose by using what's behind it?
3. **Every stored value:** what else has to be updated when it changes? Could it be worked out instead?
4. **Every condition and number that matters:** search for it. Where else is the same rule written?
5. **Every thread, queue, event, cache and retry:** what happens without it, and which commit says so?
6. **The functions that took you longest to follow:** can the cases that stop early leave first?

| Sign | Show that |
|---|---|
| **A layer that only passes things on:** a wrapper, service, manager or re-export that adds no rule, name or check | every method forwards unchanged, and each caller could use what's behind it |
| **Built for a second case that never came:** an interface, base class, factory, registry or plugin point with one implementation | there is one, no test swaps it, and nothing outside the repo adds another |
| **A choice nobody makes:** a parameter, option, type argument or setting that always has the same value | the value at every call, config file and environment |
| **The same fact kept twice:** a total, count or flag stored and kept in step with what it's worked out from | it can always be worked out, doing so is cheap where it's read, and nobody outside sees the stored field (in saved data, JSON or a copy of the object) |
| **Home-made standard parts:** code for something the language, the platform or an installed package already does | same result on the awkward inputs too: empty, missing, negative, dates, ties, order |
| **Handling for what can't happen:** a check the types or the caller already guarantee, a catch that only throws again | every way in, and that none needs it |
| **Machinery for a plain call:** an event, queue, class or state holder with one sender and one receiver, async around work that isn't | who sends, who listens, and that order and timing don't depend on it |
| **One rule written in several places** | they change together: past commits edited them together, or a bug was fixed in one and not the others |
| **A path that's hard to follow:** deep nesting, a flag that picks between two jobs | the simpler shape handles each case the same |

## Looks needless, isn't

- **Checks where outside data comes in,** also when the sender checks too. Escaping, permissions, limits.
- **Retries, idempotency keys, locks, queues, timeouts, a fixed order of writes.** They guard against what a test run never shows: two at once, a crash halfway, a slow network.
- **Two things that look alike but answer to different people.** If one could change without the other, they aren't one rule. Wrong sharing costs more than a repeat.
- **Own code close to a standard function,** but with another rule for rounding, sorting, time zones or text.
- **Support for old clients, old data or another system's bugs.** The callers may not be in this repo.
- **A cache or a batch that was measured.** Removing it changes nothing a test sees, and everything a user feels.
- **Places tests hold on to:** a clock, random source or client passed in.
- **Public names and shapes,** what the framework asks for, and a pattern the rest of the codebase follows. One file done differently is not simpler. Only the outside is fixed, though: what callers see stays, and the inside of public code can be simplified like any other.
- **Plain, long code.** Twenty lines anyone can read beat five that need a minute. A table with every case written out is often the simplest form there is.

## The test

Propose a simplification only when all of these hold:

1. **Same behaviour for everyone who can tell:** results, errors, order, timing under load, saved data, public names.
2. **Less to know,** not just fewer lines: fewer things to hold in mind, fewer files to open, fewer ways to get it wrong. If it only got shorter, leave it.
3. **You know why it was there,** or looked properly and can say you found nothing.
4. **Nobody would put it back.** Picture someone who sees only the new version and gets the next likely request. If they'd rebuild the old layer, it earned its place.

When one fails, it stays. Ask only when you can't settle one yourself, and say which. When all four hold, propose it, with any doubt written in the item: nothing happens without my yes anyway.

## Proving nothing changes

"Nobody calls it" proves dead code dead. It proves nothing here: this code runs. So:

- List every caller, and what each passes and relies on, errors and order included.
- Find the tests that run it, then go further than they do: in your scratchpad, call a copy of the old code and the new code with the same ordinary and awkward inputs (empty, zero, limits, ties, odd text, errors), and compare results, errors and side effects. Break the new code on purpose once, to see the check notice. Never add it to the project unless I ask.
- Say which inputs or situations you could not try, such as two callers at once.
- A difference that only broken data could bring out doesn't rule the change out, but say so in the item, and whether this app can ever produce such data.
- Make one simplification at a time, with the checks after each. A change that mixes two can't be undone by half.

## What to propose, and what to leave

Remove dead code first: half of what looks complicated is only there for something dead.

Put the few that matter most on top: much to know, in code that's read or changed often (`git log --format= --name-only -- <scope> | sort | uniq -c | sort -rn`). Old, quiet code that works earns little and risks the same. Leave out taste: naming style, one loop or another, a line saved. What the table names isn't taste: propose it, or say which part of the test it fails.

A change of design (merging modules, moving a boundary, another library) isn't decluttering. Name it in one line with what it would save, and leave it to me.
