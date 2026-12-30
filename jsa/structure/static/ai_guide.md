# jsa, for an AI agent

jsa runs the tests of custom Odoo addons, measures what they check, and reviews the code. This folder is its report as
text ({date}).

- `summary.md`: what needs attention, then one line per addon. Start there.
- `addons/<addon>.md`: everything about one addon: why its tests fail, the lines they do not cover, the changes of its
  code that no test notices, its security findings and what each rule looks for, its dependencies.

This guide describes the usual case: use your judgement when yours is different. Only the last section, "Never without
asking the developer", has no exception.

## What to know first
- **Which code.** jsa works on the addons of these folders, wherever you run it from:
{roots}
  If you work in another copy of the repository (a git worktree), jsa does not see your changes, and says that all is
  well. Run `jsa init` at the root of your copy (then set `addons_roots` in its `.jsa/config.toml` when the addons are in
  sub-folders), and every `jsa` command from inside it. It then has its own results, starting from nothing, and its own
  `ai` folder. Do not commit `.jsa/`.
- **How old.** These files describe the code at the date above. `jsa structure` writes them again in seconds, without
  running a test: what the last changes made out of date is then marked so. ≈ in front of a value: measured before a
  change in an addon it depends on, it may no longer be exact. Notes written here would be lost.
- **One jsa command at a time**: they write in the same files.
- **Long commands** (`jsa mutation`, `jsa structure -c`): run them in the background. Each addon measured by
  `jsa mutation` is saved at once: stopped, it goes on where it was the next time.

## A database to work in
`jsa coverage` is fast in a database that already holds the dependencies of the addon, but it updates the addon there.
Any database that you did not create belongs to the developer: work in a copy.
```
jsa list                                      # the databases
jsa clone <database> <database>_ai            # a copy, seconds
jsa clone <database>__snapshot <database>_ai  # when the first one is refused: the database is in use (leave it so)
jsa reset <database>_ai                       # your copy as it was when you made it
echo y | jsa remove <database>_ai             # when you are done
```
No database to copy: `jsa coverage <addon>` without `-d` makes a temporary one (minutes).

## Working on an addon
1. Read `addons/<addon>.md`. For a bug, first write the test that shows it, and see it fail.
2. After each change: `jsa coverage <addon> -d <database>_ai`. It says why each test fails, then the lines not covered.
   10 to 30 seconds, plus the tests.
   Check the number of tests: a new test file that `tests/__init__.py` does not import never runs, and nothing says so.
3. Once they pass: `jsa mutation <addon> -v`. It changes the code one small thing at a time and lists the changes that no
   test notices: code that a test runs without checking its result. Add the missing check. Minutes.
   After adding it: `jsa mutation <addon> --only SaleOrder._compute_margin` (a function, a class, a file or an id of the
   list) runs the changes of that code only, faster. It saves nothing: `jsa mutation <addon>` once at the end.
4. The addons in "Used by" may rely on what you changed: `jsa coverage` on them too.
5. `jsa structure`, then read `summary.md`: is there something new because of you, a security finding for example?
6. Before delivering: `jsa structure -c`. It tests every addon that is out of date, alone, then all of them together.
   Minutes to hours. `jsa structure -c --changed` is the short version: only the addons whose own code changed, each
   alone; those that depend on them are not tested, so say so. Then read `summary.md` again.

## Reading the results
- *Per module*: the addon tested alone with its dependencies. *Whole*: with all the addons, like in production. Failing
  only per module: often a dependency missing from the manifest. Failing only whole: another addon changes the behavior,
  look at those in "Used by" and at those extending the same model.
- Covered = the code inside functions, run by the tests. `45-47` are lines; `60->63` means that line 60 never went to
  line 63 (one side of an `if`); `60->exit` that it never left the function there.
- The coverage only says that the code ran. A test that checks nothing raises it and is worth nothing: `jsa mutation`
  shows it.
- Not everything has to be fixed. A security finding is a place to look at, not a proven flaw. A few changes of
  `jsa mutation` cannot matter (the code does the same with them): leave them rather than write a strange test. In both
  cases say so to the developer, with the line to add to `{reviewed}`:
  ```
  [[security]]        # [[mutation]] for a change that no test notices
  id = "9574a0d263"   # the id given in addons/<addon>.md
  reason = "only called by the nightly job"
  ```
- A skipped test did not run: it is not a success. The reason is given (often no Chrome for the tours: `jsa doctor`).
- `jsa coverage` ends with exit code 1 when a test fails or the addon cannot be installed. `jsa structure` and
  `jsa mutation` end with 0 even when tests fail or changes are not noticed: read what they say.

## What jsa does not tell
All green does not mean that the work is done. jsa does not know what the developer asked for: check it yourself. It does
not measure the JavaScript, the views, the record rules and access rights (the security review only looks at some of
them), the migration scripts, nor how fast the code is.

## When something is not clear
- The reason of a failure is cut or not enough: the whole Odoo log is in `{out}`: `coverage_addon_odoo.log`
  (`jsa coverage`), `coverage_odoo.log` (`jsa structure -c`), `mutation/<addon>_tests.log`. Search in them, they are long.
- A test worked before: `jsa bisect /<addon>:<TestClass>.<test> <good commit> -p <profile>` finds the commit that broke
  it. One install of Odoo per commit tried.
- What is not in these files: `{out}/report.html`, made for people, also has the trend over time, the dependency graph, the
  tests of the standard modules and the scan of a database (`jsa structure -d <database>`, also in `database/*.json`). It
  can be very large: search in it rather than read it whole. `state.json` holds the raw results; its format may change.
- `jsa <command> --help` describes every option, `jsa doctor` says what is missing on the machine.

## Never without asking the developer
- Write in `{reviewed}`: it hides findings, and only a person decides that one is fine.
- Run `jsa restore`, or `jsa reset`, `jsa remove`, `jsa coverage -d` on a database that you did not create: they replace,
  delete or change it (`reset` without asking anything). Nor close the sessions of a database in use.
- Run `jsa backfill` or `jsa update`, or change the `config.toml` of the developer.
