# jsa guide

Everything the [README](../README.md) leaves out: the full setup, the configuration, how each command works, your own
commands and the development of jsa itself.

- [Installation in detail](#installation-in-detail)
- [config.toml](#configtoml)
- [Several projects](#several-projects)
- [Databases](#databases)
- [Codebase report and test coverage](#codebase-report-and-test-coverage)
- [Working with an AI agent](#working-with-an-ai-agent)
- [Finding the commit that broke a test](#finding-the-commit-that-broke-a-test)
- [Your own commands (plugins)](#your-own-commands-plugins)
- [Odoo versions](#odoo-versions)
- [Developing jsa](#developing-jsa)

## Installation in detail

**Requirements**
- Linux, or WSL on Windows (tested on Ubuntu 22.04 and 24.04), Python 3.10 or later and `pipx`.
- PostgreSQL: the client tools (`psql`, `createdb`, `dropdb`) and a server your user can connect to without a
  password, as for Odoo itself. Your role does not need to be superuser: `restore` uses `sudo -u postgres` only for
  the extensions only a superuser can create (pgvector, used by Odoo's AI features).
- Keep PostgreSQL at least as recent as your production's, minor updates included (`sudo apt update && sudo apt
  install --only-upgrade postgresql-18 postgresql-client-18`): an older PostgreSQL can refuse what a newer one wrote
  (18.7 added a column option, `pg_attver`, that older 18.x servers reject). `restore` and `doctor` check it.
- `git`, for `jsa update`, `jsa version` and `jsa bisect`.
- Optional: graphviz (`dot`) to draw the dependency graph of the report.
- For the commands that run Odoo (coverage, `--neutralize`, `bisect`, `mutation`): the Odoo sources and a
  Python environment able to run them, described as a profile in `config.toml`.

**Install**
```bash
sudo apt install pipx postgresql-client graphviz
pipx ensurepath                      # once: puts ~/.local/bin on your PATH, then open a new terminal
git clone https://github.com/Minijump/jsa_dev_toolbox.git jsa_dev_toolbox && cd jsa_dev_toolbox
pipx install -e .                    # -e: jsa runs the code of this folder
cp config.example.toml config.toml   # then adapt it, see below
jsa doctor                           # checks PostgreSQL, pgvector, graphviz, Chrome, config.toml, profiles...
```
jsa works from any folder, but always reads its dumps in `dumps/` and writes its reports in `codebase_analysis/`
inside the toolbox folder.

**What is where.** Everything in `jsa/` is the tool. Everything else at the root is yours or generated, and ignored by
git: `config.toml`, `dumps/`, `plugins/` (your commands), `codebase_analysis/` (reports).

**Updating.** `jsa update` pulls the toolbox folder and reinstalls jsa (needed when its dependencies change).
`jsa version` tells which code runs and whether the remote has newer commits. To do it by hand:
`git pull`, then `rm -rf build && pipx uninstall jsa-dev-toolbox && pipx install -e .`.

**WSL.** The reports open in the Windows browser (through `explorer.exe`).

## config.toml

`config.example.toml` holds every setting, commented. The sections:

**`[codebase]`**
- `addons_roots`: the folders of your custom addons (OCA ones included if you want them in the report). Read by
  `structure`, `pending-upgrades` and `mutation`.

**`[profiles.<name>]`**: one per Odoo installation, chosen with `-p <name>`.

| Key | |
|---|---|
| `python` | the Python that runs this Odoo (it needs `coverage` 7.6 or later installed for `structure -c`) |
| `odoo_root` | the Odoo sources |
| `enterprise` | optional: the enterprise folder. Its modules are the "enterprise modules" flagged by the report |
| `odoo_bin` | optional: default `odoo-bin` in `odoo_root` |
| `addons_paths` | optional: default your `addons_roots`, then `enterprise`, then `<odoo_root>/addons`. Give it when this Odoo uses other checkouts of your addons (two branches during a migration) |
| `db_prefix` | optional: prefix of the temporary databases of the coverage runs (default `cov`) |

**`[[restore.extra_steps]]`**: what `jsa restore` does to a restored database, after jsa's standard steps
(`jsa/db/restore_steps.toml`: 2FA off, login `admin` / password `admin`, expiration date; outgoing mail servers off,
itself switched off), one block per step, in this order.

| Key | |
|---|---|
| `label` | what is printed |
| `sql` | the SQL to run, or |
| `command` | a jsa command instead (typically one of your plugins), called with the database name at its end |
| `requires` | `["table"]` or `["table.column"]`: skipped when it does not exist (module not installed) |
| `odoo_versions` | e.g. `[19]`: skipped on the databases of the other versions |
| `enabled` | `false` keeps the step in the file without running it |

The SQL steps run in one transaction (all or nothing), then the commands one by one. A failing command is reported
and the next steps still run. A misspelled key is refused before anything starts. A step with the label of a
standard one changes it rather than adding one: `enabled = false` switches it off, `enabled = true` switches on the
mail servers step, `sql = "..."` replaces its SQL. So a `config.toml` that still holds copies of the standard steps
(from before jsa 0.34) does the same as before, and its copies can be deleted.

**`plugins_dirs`**: see [plugins](#your-own-commands-plugins).

## Several projects

When you work on several codebases (one repository of addons per company, say), each can be a project of its own:
`jsa init` in its folder (or `jsa init <folder>`) creates `.jsa/` there, with a commented `config.toml`.

- **Which project**: jsa looks for `.jsa/` in the current folder, then in the folders above it (like git finds
  `.git`), and says which one it uses (`📁 Project: ~/work/acme`). From anywhere: `jsa -P ~/work/acme <command>`.
  With no `.jsa/` found, jsa works as before, on the toolbox's own files.
- **Only what differs**: the toolbox's `config.toml` stays the base of every project (profiles, plugins, your
  measures...). The project's `.jsa/config.toml` holds what is its own: a key there replaces the same key, a table
  (`[profiles.19]`) is merged key by key, a list (`[[restore.extra_steps]]`, `[[report.measures]]`) replaces the
  toolbox's. Its addons are always its own: `[codebase] addons_roots` (relative to the project folder), by default
  the project folder itself.
- **In `.jsa/`**: its `config.toml`, `reviewed.toml` (the findings found fine), `backfill.toml` (the commits
  `jsa backfill` records), and its reports (`codebase_analysis/`: report, recorded commits, mutation results). The dumps
  stay shared, in the toolbox's `dumps/`.
- Keep `.jsa/` out of git: add it to the `.gitignore` of the repository.

## Databases

**`jsa restore <db> [zip]`** restores an Odoo backup zip (as downloaded from odoo.sh or the database manager):
1. The zip is looked for in `dumps/` (or given as a path; with a single zip in `dumps/` the name can be left out).
   If the dump comes from a newer PostgreSQL than your server (or was written by a newer `pg_dump` than your
   `psql`), restore stops before changing anything and gives the command to update (`--ignore-pg-version` goes on
   anyway). Then only `dump.sql` and `filestore/` are extracted.
2. `<db>` is dropped and created again. The extensions only a superuser can create are created first, with
   `sudo -u postgres` when your role is not superuser (`--postgres-user` for another system user).
3. The dump is loaded with a progress line. SQL errors stop it before anything is sanitized
   (`--ignore-sql-errors` goes on anyway); the harmless "must be owner of extension" ones are ignored.
4. The filestore, if any, goes to `<data-dir>/filestore/<db>` (`--data-dir`, default `~/.local/share/Odoo`).
5. `--neutralize -p <profile>` runs `odoo-bin neutralize` (Odoo 16+; odoo.sh dumps are already neutralized).
6. The steps of `config.toml` run, then the database is saved as its snapshot (`--no-snapshot` skips it: it doubles
   the disk space), and the addons whose code version differs from the installed one are listed.

```text
$ jsa restore mydb
📦 Using backup: /home/me/jsa_dev_toolbox/dumps/prod-2026-11-06.zip
🔌 Creating extension(s) vector as 'postgres' (sudo)...
📥 Restoring database...
   SQL executed in 01:42: 1154 tables, 1154 data blocks, 5520 indexes/constraints
🗂️ Restoring filestore to /home/me/.local/share/Odoo/filestore/mydb...
🔄 Sanitizing database...
✅ 2FA disabled for all users
✅ Admin login set to 'admin'
✅ All passwords set to 'admin'
✅ Expiration date set to 2135-12-31
📸 Saving 'mydb' to 'mydb__snapshot'...
⏫ 2 addon(s) of 'mydb' have a different version in the code:
   acme_sale: 19.0.1.4 → 19.0.1.5
   acme_stock: 19.0.2.0 → 19.0.2.1
   To update them:  -u acme_sale,acme_stock
🎉 Database 'mydb' restored
```

**Snapshots.** `jsa snapshot <db>` saves `<db>` and its filestore as `<db>__snapshot` (a PostgreSQL template copy:
seconds). `jsa reset <db>` puts it back, e.g. to replay a migration script, then lists the addons to update.
`jsa clone <db> <new>` copies a database and its filestore, and saves the copy as its snapshot. One snapshot per
database; it shows in `jsa list`; `jsa remove <db>` deletes the database, its filestore, its snapshot and its scan (`jsa structure -d`),
`jsa remove <db>__snapshot` the snapshot only. Stop Odoo on a database before copying it: PostgreSQL refuses to copy
a database in use.

**Disk space.** `jsa doctor` says what jsa keeps on your disk, with the sizes: the dumps, the snapshots (each one is a full
copy), the reports. It also lists what should not be there, with the command deleting it: the temporary databases and
folders of a run that was killed (Ctrl-C and closing the terminal leave nothing), the filestores whose database is gone.
It deletes nothing itself.

**`jsa pending-upgrades <db>`** compares the version of each custom addon's manifest with the version installed in
the database (`1.2` in a manifest is `19.0.1.2` for Odoo 19). It only lists them, with the `-u` argument to paste.

**`jsa enterprise <db>`** lists the Odoo enterprise modules installed (license `OEEL-1`): first those your code needs,
then the other applications and modules. Useful before moving a database to the community edition.

**`jsa exp-date <db>`** pushes the expiration date of a database to 2135 (also a step of `restore`).

## Codebase report and test coverage

`jsa structure` writes `codebase_analysis/report.html`, a single page that works offline (`jsa report` opens it).
From the top: the tiles, what needs attention, the security review (folded), the table of the addons (everything
about an addon is in its line), the dependency graph, then the trends.

![Overview of the report](images/report_overview.png)

- **Tiles**: addons, lines of code (without tests, translations and migrations), coverage (branch coverage: each
  line, and each direction of each `if`, of the code inside functions run by the tests: see below), tests, addons
  that cannot be installed, dependencies on Odoo enterprise (the addons depending directly on an enterprise module,
  and which modules); the measures per module, with the whole one under them (see "Measuring the coverage"), and
  their change since the last run.
- **Needs attention**, open: what got worse since the previous report, tagged *new* and first (tests failing now,
  per module or with all the addons; an addon that does not install anymore; coverage going down, per addon and in
  total; new security findings; new changes no test notices, from `jsa mutation`; a new dependency on Odoo
  enterprise; a new addon without tests), then what is still to fix, and in one line what got better (tests fixed,
  coverage up, findings gone). A link opens the line of the addon, or the section. "The previous report" is the last
  one where something changed: a report made again without any change (`jsa mutation`, `jsa structure` without `-c`)
  keeps saying the same.
- **Security review**, folded: one line per rule (see below). Also folded when you have them: the tests of the
  standard modules, the database (`-d`).
- **A table of the addons**, sortable and filterable (by status, needing Odoo enterprise, with changes no test
  notices or security findings to review): coverage per module (its change since the previous report) then whole,
  the mutation scores once `jsa mutation` measured the addon, one column for the tests (passed, or how many failed
  and how many of them since the previous report, the whole run when it differs), lines of code, enterprise
  dependencies, security findings to review (+ the new ones). A new addon is tagged. A click on a line shows
  everything about the addon: the failed tests (alone and with all the addons), the lines not covered, its mutation
  testing and its security findings (below), the Odoo enterprise modules it needs (directly, or through another
  custom addon), its dependencies and who uses it.

![Table of the addons](images/report_table.png)

- **The dependency graph**, with or without the standard modules. Color = coverage, size = lines of code, ✖ = not
  installable, ! = failing tests. "Duplicate links" (A → C when A → B → C already shows it) are hidden unless asked.
  Once `jsa mutation` was run, "Color by" offers the mutation score instead of the coverage (of all the changes, the
  same colors). An addon without a value for the measure chosen is blank with a dashed border: no coverage
  (never measured, or out of date), or no mutation score (never measured, out of date, or nothing to change); its
  tooltip says which. ≈ on an addon: measured before a change in an addon it depends on, its value may no longer be
  exact. "Download image" saves the graph as shown.

![Dependency graph](images/report_graph.png)

- **Trends**, at the end, commit after commit, one chart under the other: coverage, mutation score (once
  `jsa backfill --mutation` was used) and lines of code open, the others folded
  (tests, failed tests, security findings to review, addons not installable, addons without tests, addons, enterprise
  dependencies, your own measures), each titled with its last value. Coverage, failed tests and addons not
  installable have two lines: per module, and whole (dashed); the mutation score too: of all the changes, and of those
  the tests reach (dashed). Each chart is zoomed on its values (coverage going from
  80% to 82% shows); its button "Axis from 0" draws it from 0 instead. Each point is a commit recorded with
  `jsa backfill` (below), placed at its date: the x axis is at scale, a month without a recorded commit is a
  gap, a few dates are written along it; only the commits of your current branch are drawn (the others are
  counted in the summary). Under the title, in small: the branch, the commit and its date of the code measured.

**The history: recording commits.** The trend draws the commits recorded with `jsa backfill`, and only them:
`jsa structure` never adds to the history, recording is done on purpose. The tiles compare the measures with the most
recent recorded commit of your branch. List the commits to record in `backfill.toml` (copy `backfill.toml.sample` at
the root of the toolbox; in a project, in its `.jsa/` folder): a commit hash, a tag or a branch, with an optional
`event`, and events at a date of their own (`[[events]]`). To record today's code, add its commit (or a tag). Then run
`jsa backfill` (`--dry-run` first: it shows each commit with its Odoo version and profile). For each commit, in a temporary checkout (yours is not touched): the Odoo version is read
in the manifests (`17.0.1.0.0`: Odoo 17), the profile running that version is used (or the one given in `[profiles]`
of the file), and the addons are measured like `jsa structure -c`: per module, then whole. One difference with
`jsa structure`: in the whole run, an addon that does not install (or needs a module found in no addons path) makes
all the addons count as not installable together, as in production: whole coverage 0%, a single install per commit
(the broken addon's note says why, the others say "not tested"); the measures per module stay. A test that gets stuck
is still skipped and counted failed, the others run. Each commit is recorded in a small file,
`codebase_analysis/runs/<commit>.json`: what the trend draws (the totals, your measures, the security findings), not
a whole report; when nothing could be measured, Odoo's log is kept next to it (`<commit>.log`). A commit already
recorded is skipped, so a backfill that stopped goes on where it was, and a commit added to the file (anywhere: the
charts follow the dates) is the only one measured; to measure one again, delete its file. `backfill.toml` decides what
the history holds: a commit taken out of it is forgotten (`--dry-run` says how many), the event of a commit follows
the file. A measure added to `config.toml` (`[[report.measures]]`) is counted on the commits already recorded, in
seconds: their code only, no install, no test. Each commit is a full measure: count hours for many commits. The mutation testing is not part of it: it is
only made with `jsa backfill --mutation` (below). Needs all the `addons_roots` in one
git repository. In a terminal, a block stays at the bottom while the messages scroll above it: which measure of how
many (which commit, time elapsed and left), what Odoo does (the addon, its tests so far) and the test that
runs, with how long it has been running.

**The mutation score of the commits.** `jsa backfill --mutation` also runs the mutation testing (`jsa mutation`) on each
commit of `backfill.toml`, those already recorded included (their coverage is not measured again), and the trend gets
the chart "Mutation score", all the addons together. The addons measured: `[mutation] addons` of `config.toml` (those
that exist in the commit), else every addon. It is long, a few minutes per addon and per commit: `jsa backfill
--mutation --dry-run` says how many addons there are to measure, and a short `[mutation] addons` list makes it much
faster. An addon whose code (and the code of the custom addons it depends on) is the same in several commits is
measured once, and not at all when `jsa mutation` already measured that code. Each addon is saved as soon as it is
measured: Ctrl-C, then the same command goes on; a commit is drawn once all its addons are there. An addon that cannot
be installed counts as changes no test notices, like its coverage counts as 0%. An addon that could not be measured is
named at the end and left out of the score; the next `jsa backfill --mutation` tries it again.
Without `--mutation`, nothing of this runs, and a new commit has no point on that chart until you use it.

**Which charts.** By default every chart is shown (your measures last), coverage, mutation score and lines of code
unfolded. To
choose, in `config.toml`:
```toml
[report]
trends = ["coverage", "loc", "tests", "TODO comments"]  # the charts shown
trends_open = ["TODO comments", "coverage"]             # unfolded at first
```
The unfolded charts come first, in the order of `trends_open`, then the folded ones in the order of `trends`.
The charts: `coverage`, `mutation`, `loc` (lines of code), `tests`, `failed`, `security`, `not_installable`, `no_tests`,
`addons`, `enterprise`, and the labels of your measures. Either key can be left out (it keeps its default).

![Trends](images/report_trend.png)

**Your own measures.** A pattern counted in the code of your addons, drawn as a trend: TODOs going down, a deprecated
call disappearing during a migration, `sudo()` calls, ... In `config.toml`:
```toml
[[report.measures]]
label = "TODO comments"
pattern = '\bTODO\b'              # a regular expression; single quotes keep the backslash
files = ["*.py", "*.js", "*.xml"] # optional: only these files
```
It is counted in the files of the lines of code (no tests, translations, migrations) and recorded by each run that
measures the coverage (`-c`).

**Security review.** Each `jsa structure` (with or without `-c`) reads the code of your addons (no tests,
translations, migrations, upgrades) and lists the places to look at, in seconds, without Odoo. Eight rules, from the
pitfalls of Odoo's security documentation:

| Kind | Rule |
|---|---|
| Access control | `sudo()` in a public method of a model (anyone who can read its records can call it over RPC) |
| | `sudo()` in a web route open to visitors who are not logged in (`auth='public'` or `'none'`) |
| | a web route with `csrf=False` |
| | an access right of `ir.model.access.csv` with no group that allows to write, create or delete |
| | a model with a `company_id` and no record rule about the company |
| Injection | a query given to `cr.execute()` built with values (an f-string, `%`, `+`, `.format()`) |
| | HTML not escaped: `Markup()` around a built string, `t-raw`, an `Html` field with `sanitize=False` |
| | `eval()` or `exec()` |

In the page, the section has one line per rule: how many findings it has to review and what changed since the
previous report (`+2 new`, `−1 gone`; the section's title gives the totals), how many are reviewed, and the addons
holding them. A click on a rule shows what it looks for and what it leaves out (the same text as in the code:
`jsa/structure/security.py`, one function per rule); a click on an addon opens its line of the table, where its
findings are, by rule, the new ones first (each with a link back to what its rule looks for). A rule you do not want
can be switched off in `config.toml`:
```toml
[security]
skip = ["csrf_off", "company_rule"]   # the keys of the rules (each fold gives its key); ["*"] = no review at all
```

![Security review](images/report_security.png)

A finding is a place to look at, not a proven flaw. When it is fine, "Copy for reviewed.toml" gives its lines: paste
them into `reviewed.toml`, next to `config.toml` (yours: ignored by git), and say why in `reason`:
```toml
[[security]]
id = "2703320406"  # sudo() in a method callable over RPC | my_addon/models/sale.py | Sale.action_confirm
reason = "only managers reach it: the method checks the group"
```
It then leaves the list (it is shown folded under "Reviewed" in the line of its addon, with its reason) and the chart. Its id stays the same
when lines move, and changes when its code changes (to look at again). The lines of `reviewed.toml` whose finding is
gone are pointed out; a line without a reason stops the command. The chart "Security findings to review" counts, for
each run, the findings not reviewed in today's `reviewed.toml`: reviewing one lowers the whole curve. Like your
measures, it is recorded with the commits (`jsa backfill`), which adds it to the commits already recorded, in seconds.

**Events.** To see the trends before and after a release, someone joining the team, ..., add it to `backfill.toml`:
`event = "Release 2.0"` on a commit, or `[[events]]` with a `date` and an `event`. It is drawn as a dashed vertical
line on every chart, once commits were recorded before and after it.

**Measuring the coverage.** `jsa structure -c` installs the addons in temporary databases (dropped afterwards, also when you stop it with Ctrl-C or close the terminal), runs
their tests under `coverage`, and puts the results in the report. The profile is the only one of `config.toml` running
the Odoo version your addons are written for (the most common major of their manifests' `version`, `19.0.x.y.z` -> 19);
with several (or none) for that version, give one with `-p <profile>`, which always wins. Two measures, both every
time:

| Measure | What it does | Catches |
|---|---|---|
| per module | each addon on a database holding only its dependencies (built from snapshots of the dependencies already installed), with its own tests | undeclared dependencies; whether an addon tests itself |
| whole | then all addons installed and tested together, in one database | what fails in production conditions; the tests of an addon also run the code of those it depends on, a test overridden in another addon counts |

The report shows both: the value per module first, then the whole one (tiles, table, charts of two lines).

- An addon that fails to install is left out with the addons depending on it, and the others are tried again. One
  needing a module found in no addons path is left out before the install. (In its whole run, `jsa backfill` stops
  there instead: all or nothing.)
- A test, or the `setUpClass` of a test class, taking more than 10 minutes (`test_timeout` of `[codebase]` in
  `config.toml`) is stopped and fails; a class whose `setUpClass` fails runs none of its tests, and each of them is
  marked failed. A test catching every error cannot keep running. The database gives up a lock waited for longer
  than the limit: the test fails with that error. When no test starts for 1 minute more, the queries still running
  are cancelled: the test fails, the run goes on. Only what neither stops (stuck elsewhere): Odoo is stopped and the
  tests run again without that test (or that class), counted as failed; the rest of the addon is measured. Stopped
  while installing (no test running, 5 minutes more), the addon is left out (it counts as 0%, its note says "Odoo
  stopped answering while installing it") and the others are tested again. `test_timeout` can be below a minute (`0.5`), but a slow test or setUpClass would then fail too. The run says the limit it uses ("each test and setUpClass 10 min at most");
  `test_timeout` written in another table of `config.toml` is reported, as it is not read there.
- An addon that does not install (or is marked not installable) counts as 0% covered in the total: its tests never
  ran. Its lines and branches are counted as coverage would have measured them, so the coverage goes up when it
  becomes installable, never down.
- `--standard-tests`: also runs the tests of the standard modules your addons need, with your addons installed (in
  the whole run), like odoo.sh does. Long (`base` alone has about 1000 tests).
- Demo data is always installed: tests written for a database with demo data keep passing on Odoo 19.
- What counts: **the code inside functions, run by the tests**. Imports, field definitions, class and `def` lines,
  decorators run when Odoo imports the module, tested or not: they are left out (they made an addon without tests
  show 40% and more). Code run while installing (demo data running computes and `create` overrides) does not count
  either: only what runs from the `setUpClass` of a test class to its `tearDownClass`. So an addon without tests is
  at 0%. Tests that run code without checking it still count it: that is the limit of any coverage. Needs coverage.py
  7.6 or later in the Python of the profile (`jsa doctor` says it; `<python> -m pip install -U coverage`).
- Skipped tests are not counted as passed: they are shown apart, with the reason. **Tours** need Chrome (or Chromium)
  where Odoo runs, so in WSL, and `websocket-client` in the Python of the profile: without them Odoo skips every tour,
  and the code only they run counts as not covered. `jsa doctor` says what is missing. Chrome on Ubuntu:
  `wget https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb`, then
  `sudo apt install ./google-chrome-stable_current_amd64.deb`. Then measure again with `--force`.
- Not measured: tests, manifests, `__init__.py`, hooks and migration scripts, which only run when a module is
  installed, upgraded or uninstalled.
- **What is measured again** (`jsa structure -c`, and `jsa mutation` below): only the addons whose last result is out
  of date, or that have none. jsa says which ones and why before running:
  ```
  📊 Coverage, 45 addons: 41 up to date, 4 to measure
     never measured: acme_new
     changed: acme_base
     an addon they depend on changed: acme_sale, acme_stock
  ```

  | What changed | What is measured again | With `--changed` |
  |---|---|---|
  | the tests of an addon (its `tests/` folder) | that addon (and those that use these tests, e.g. `from odoo.addons.acme_base.tests.common import ...`) | that addon |
  | another file of an addon (any of them, a translation too) | that addon, and the custom addons that depend on it | that addon |
  | the Odoo or enterprise code (`git pull`) | every addon | nothing |
  | how jsa measures (after some `jsa update`) | every addon | every addon |
  | the profile (coverage), `[mutation] skip` (mutation testing) | every addon | every addon |

  With `-c`, the whole run is also made again when anything changed, an addon added or removed included (the addons
  interact); never with `--changed`. `-f`, `--force`: also measure the addons that are up to date (with `-c` and `--mutation` together: both).
  `jsa coverage <addon>` always runs, and saves nothing.
- **An addon that others depend on.** When its code changes, the results of the addons above it may change too: their
  tests run its code. Their last values stay in the report, in the totals and in the graph, marked ≈: "measured before a
  change in an addon it depends on, may no longer be exact". Working on such an addon: `jsa structure -c --changed` (and
  `jsa mutation --changed`) measures it alone; once done, `jsa structure -c` measures those above it again, the ≈ go.
  When only its tests changed, the values above are still exact: nothing is marked.
- The last result of an addon is kept when its own code changes (another branch, a commit), but not shown: the report
  says "out of date". It is shown again when the code is back, or replaced once measured again.

**The coverage of one addon, in the terminal.** While you write its tests:
```
jsa coverage acme_sale -d my_database

File                  Cover  Not covered
models/sale_order.py    62%  45-47, 52, 60->63
wizard/send.py         100%
TOTAL                   71%

✅ 14 tests passed (25s)
```
It updates the addon in that database (`-u`; installs it when it is not there), runs its tests and shows what they do
not run, written like `coverage report --show-missing`: `45-47` are lines, `60->63` is a branch (line 60 ran but never
went to line 63; `60->exit`: never left the function there). The percentages are counted like the report's: only the
code inside functions, run by the tests; the standard `coverage report` also counts the imports and the fields, so it
says more. A file with nothing but fields is not listed. A database of another Odoo version than the profile's is
refused, nothing done to it. Without `-d`, the addon is measured in a temporary database holding only its
dependencies, like `jsa structure -c` does per module (minutes). The report is not changed.

When a test fails, the command says why and ends with exit code 1: the error, then the lines of your addons it went
through (not those of Odoo). The whole traceback is in Odoo's log, whose path is given.
```
❌ 1 of 14 tests failed (25s): TestSaleOrder.test_margin

   TestSaleOrder.test_margin
      AssertionError: 12.0 != 10.0
        acme_sale/tests/test_sale_order.py:41 in test_margin: self.assertEqual(order.margin, 10)
```

**Files** next to the report: `ai/` (the report as text, see [Working with an AI agent](#working-with-an-ai-agent)),
`state.json` (the last results, also the cache), `runs/` (one small file per commit
recorded with `jsa backfill`: the trend), `coverage_odoo.log` (the full Odoo log of the last measure). Every recorded
commit is on the same charts, every Odoo version on the same curve, so the coverage on Odoo 17 and on 19 compare; a
dashed line marks where the version changes. The `history.jsonl` of jsa 0.39 and older is no longer read.

**A database: what it holds that the code does not.** `jsa structure -d <database>` also scans a database, a
restored copy of production for example: read only, SQL, no Odoo run, a few seconds. Three parts are added to the report
(the last database scanned stays in it, also in a report made again without `-d`):
- What is not in the code: the records no addon defines (no XML id, or one of `__export__`, `__import__`,
  `studio_customization`), most to look at first: Python code stored in the database (server, scheduled and automated
  actions: not in git, not reviewed, not tested), what was made with Studio, the views of the modules edited by hand
  (the next update of their module puts the code's version back, unless their record is noupdate), fields and models
  added by hand, groups, access rights and record rules made there, views, actions, menus, reports and mail templates
  made there, and the modules out of step with the code (installed but in no addons path of the profile, or in your
  addons but not installed). What is new since the previous scan of the same database is tagged, and said in Needs
  attention. Left out, Odoo makes them itself: the website pages and their edits, the fields of the analytic plans.
- With `--compare` (`jsa structure -d <database> --compare`, minutes): the records of the modules that differ from the
  code. The modules installed in the database are installed again from the code checked out, in a temporary database
  without demo data (dropped at the end; Odoo's log in `codebase_analysis/database/<database>_compare.log`), and their
  records are compared by XML id: groups (their name, what they imply), access rights, record rules, views (active,
  priority, what they inherit), menus, window actions, server and scheduled actions, mail templates, automated actions.
  Each one says what differs ("active: yes → no", "implies: + made here: Billing", "deleted in the database") and what
  the next update of its module does: a noupdate record keeps its value (it was edited here, or its module changed it
  since this database installed it), the others get back the values their module's files give. Odoo's settings change
  some of them (what Role / User implies). Check out the code that runs on that database first: otherwise what changed
  in the code since shows too. The comparison stays in the report until the next `--compare`.
- Odoo enterprise: the enterprise modules installed, and the modules that need them (what `jsa enterprise` says).
- Groups and access: what looks wrong (a group of your addons or made in the database implying an administrator group;
  a duplicate link; a record rule that never restricts, because Odoo needs only one of a user's group rules to match
  and another one lets every record through; a group nobody has (no active user, portal users included): with what
  still uses it (access rights, rules, menus, views, actions, other groups, the code of your addons: removing it
  would break that), or unused when nothing was found; the groups made
  in the database), then an explorer: the graph of your groups and those made in the database, with the standard
  groups linked to them (A → B: A implies B); type a model to see the groups with an access right of their own and
  those that get it through the groups they imply; type part of a user's name to see their groups and, with a model,
  why they can or cannot read, write, create, delete it, and which records (the rules: all of those for every user,
  and one of those of their groups); click a group for what it implies, its users, menus, access rights (filter on
  R/W/C/D) and rules, click it again to let it go. Only the active internal users; the report then holds their names:
  mind it when you share it. `jsa remove <database>` deletes its scan too.

**Mutation testing: what the tests run without checking it.** Coverage says which code the tests run, not whether they
check what it does. `jsa mutation <addon>...` (the profile chosen like `jsa structure -c`, or `-p <profile>`) changes the code of an addon one small change at a time (a
mutant: `>` becomes `<=`, `and` becomes `or`, a `not` is removed, a condition is negated (`if lines`), `+` becomes `-`,
a number changes, a call or an assignment to a field is removed, records returned are returned empty, ...) and runs
the tests that reach it. A change that no test notices is listed in the
report: "If `move._post()` is removed, no test fails". Linux only (WSL).
- Which addons: those named; without a name, those of `[mutation] addons` in `config.toml` (your critical ones), or
  every addon when there is no such list. Only those never measured or out of date run (see "What is measured again"
  above; `--force` runs the others too). The first run on every addon can take hours: each result is saved as soon as
  it is there, so stop it with Ctrl-C and run it again later, it goes on where it was. `jsa structure --mutation`
  runs the same (add `-c` for the coverage too), then makes one report.
- One function only: `jsa mutation <addon> --only SaleOrder._compute_margin` runs the changes of that function (or of a
  class, `SaleOrder`; a file, `models/sale_order.py`; an id of the list below), e.g. to see whether the test you just
  wrote notices them. The result is only shown in the terminal: the report changes with the next complete run.
  A complete run also remembers which tests run which function, so `--only` runs these tests and not all of them (plus
  those of the test files changed since). It is only trusted while nothing but test files changed: once the code of the
  addon, one it depends on or Odoo changed, every test runs, and jsa says why. Each complete run replaces it; `--force`
  ignores it.
- In the terminal: `jsa mutation <addon> -v` lists the changes no test notices, then the summary, to work on an addon
  without opening the report:
  ```
  🔎 acme_sale: no test fails if... (between brackets: the id for reviewed.toml)
     models/sale_order.py
     new    45  SaleOrder._compute_margin: `line.price > line.cost` becomes `line.price <= line.cost`  [83a4f05145]
            52  SaleOrder.action_confirm: `move._post()` is removed  [5fd998aed7]

  🔎 acme_sale: 41 change(s) noticed by the tests, 2 not noticed, 3 not reached by any test: score 95% (2m10s)
  ```
  `new`: not in the previous result of the addon. Those reviewed in `reviewed.toml` are only counted. An addon that is
  up to date is not measured again: its last list is shown, in seconds. The code no test reaches is not listed: `jsa
  coverage <addon>` shows it. With several addons, their summaries are together at the end.
- Out of date: when the code of an addon changed since its result (another branch, a commit), the report shows no score
  for it and says it is out of date (in its Mutation column and its line); the result is kept, and shown again once
  measured again or when the code is back (the branch it was measured on). When only an addon it depends on changed, its
  score stays, marked ≈, like the coverage; `--changed` leaves such addons as they are.
- How long: Odoo is loaded once, then each mutant runs in a copy of it (fork), with only the tests that reach it, on
  several workers (`-w`, each an Odoo with its own database). Measured: 2 minutes for an addon of 800 lines, 3 when
  its test classes build a lot of data (accounting). The addons up to date keep their
  results: running it again costs nothing.
- Tours and tests of web pages (`HttpCase`) are run too, on Odoo's web server. Being long, they run last, only for the
  changes the other tests do not notice; an addon that has some takes 1 to 2 minutes more, plus a few seconds for each
  of these changes. Without Chrome the tours are skipped (see the coverage above): what only they check shows as not
  noticed, jsa says which ones. After installing it: `jsa mutation <addon> --force`.
- What is never changed: text (error messages, strings), `raise`, logging, `_()`, `ensure_one()`, `super()` calls,
  field definitions; the kinds of changes that cannot matter (the id of `(0, 0, vals)`, the default of
  `.get(k, 0.0)`, `return True` of a button, the number of a comparison) or that nobody tests (the action a method
  returns to the web client, chatter messages and activities, names taken from a sequence); the methods matching
  `[mutation] skip` (globs: `"action_view_*"`, `"SaleOrder._compute_display_name"`).
- A value returned is emptied only when its kind is sure, so that the empty one is always valid: the records of
  `browse`, `search`, `filtered`, `filtered_domain`, `sorted`, `mapped` (no records), `sum(x)` and `len(x)` (0), a
  list comprehension (`[]`). Not `return res` or `return x.field`: what they hold is not known. A change not noticed
  then says that no test looks at what the method returns.
- No false alarm, as far as it can: the tests run twice first, and those failing or flaky are left out; a change
  that survives but whose code also runs while installing (values computed then, on the demo data) is checked again
  by a real install with that change (without the tours: a minute more each time). Some changes cannot matter at all (a fast and a slow path giving the same result): in
  the prototype, about 3 in 100; when one is listed, copy its lines into `reviewed.toml` and say why in `reason`
  (`[[mutation]]`, like the security review): it is shown folded. Its id stays the same when lines move or the code
  is reformatted; it changes when the code of the change itself, its method or its file changes (then it is listed
  again, to review). A line that matches no change the tests miss anymore (its code changed or was removed, or a
  test notices it now) is pointed out at the end of "Needs attention": it can go.
- In the report, in the line of the addon (no section of its own): its two scores, of the changes reached (the share
  of the changes its tests run that a test noticed: how well they check what they run) and of all its changes (those
  in code no test runs count as not noticed: what other tools call the mutation score); the changes not noticed, by
  function, those new since its previous `jsa mutation` first and tagged (also in "Needs attention"); both scores run
  after run. The table's Mutation column shows both too, and its filter lists the addons with changes to review. "Not
  reached by any test" is the coverage's job. "How the scores are computed", next to the scores, opens the formulas
  and, folded, "How the changes are made": every rule (what becomes what, with an example) and what is left alone,
  taken from the code itself.

![The line of an addon: its tests, mutation testing, security findings](images/report_mutation.png)

- Files: `codebase_analysis/mutation/<addon>.json` (the results), `<addon>_odoo.log` (installing), `<addon>_tests.log`
  (the tests of the workers).

## Working with an AI agent

Each time the report is made, `codebase_analysis/ai/` gets the same content as text, for an AI agent that develops in
your addons (Claude Code, Codex...):
- `README.md`: how to use jsa (which command when, how long it takes, how to read the results, what jsa does not tell), how
  to work in a copy of your database, and what the agent must never do without asking you: write in `reviewed.toml`,
  replace, delete or change a database it did not create, change your configuration;
- `summary.md`: Needs attention, then one line per addon;
- `addons/<addon>.md`: everything about an addon: why its tests fail, the lines they do not cover, the changes no test
  notices, the security findings to review and what their rule looks for, the dependencies.

Tell the agent it exists, in the instructions of the repository of your addons (`CLAUDE.md`, `AGENTS.md`...):
```
The tests, their coverage and the security review of these addons are run with jsa.
Read <toolbox>/codebase_analysis/ai/README.md before changing an addon.
```
In a project made with `jsa init`, the folder is `.jsa/codebase_analysis/ai/`. The files say the date and the commit they
describe; `jsa structure` (without `-c`: seconds) writes them again. Do not edit them: they are replaced. Those of
addons that are gone are deleted.

These rules are instructions, not locks: an agent that runs commands on your computer can still run any of them. Keep
its permissions to what it needs.

## Finding the commit that broke a test

```bash
jsa bisect /acme_sale.test_margin_rounding <good commit> [bad commit] -p 19
```
`git bisect`, with Odoo trying the test at each commit. The test is usually one you just wrote to reproduce a bug, so
it exists in none of the commits searched: it comes from your checkout, committed or not.
- The `tests/` folder of the module is copied into each commit tried (its helpers come along); only the file holding
  the test is loaded, so another test needing newer code cannot get in the way. The test is written as in
  `--test-tags`: `/module.test_name` or `/module:TestClass.test_name`.
- The commits are checked out in a temporary git worktree (submodules included): your checkout is never touched, you
  can keep working.
- Each commit gets a new database, deleted afterwards. `--fast` installs the modules from outside the repository once
  and copies that database: faster, but every commit then gets the modules needed by the bad commit.
- Both ends are tried first: the test must fail at the bad commit (default: the current one) and pass at the good one.
- A commit where the module does not install, or the test cannot be loaded, is skipped; if only skipped commits are
  left, the possible ones are listed.
- Ctrl-C stops it cleanly: no database, worktree or temporary folder is left.

## Your own commands (plugins)

A plugin is a `*.py` file of `plugins/` (ignored by git) with a `register(app)` function, like jsa's own features:
```python
import typer

from jsa import config, pg


def users(db: str):
    """Count the users of a database."""
    count = pg.psql(db, "SELECT count(*) FROM res_users;").strip()
    typer.echo(f"👋 {db} has {count} users")


def register(app: typer.Typer):
    app.command()(users)      # jsa users <db>
```
- A plugin can also be a folder of `plugins/` with an `__init__.py`: its own files (settings, data) then live next to
  its code, and its modules can import each other.
- Take jsa's helpers from `jsa` itself (`from jsa import pg, config, addons, ui`): that import keeps working whatever
  the folders inside jsa become.
- To version your plugins privately, keep them in another repository and list its folder in `plugins_dirs` of
  `config.toml`.
- A plugin's command can be a step of `restore`: `command = "users"` in a `[[restore.extra_steps]]`.
- A broken plugin is reported and skipped: jsa's own commands keep working. Files starting with `_` are not plugins.

The examples:
- `plugins/quote_pdfs/` puts back the PDF files of the quotation headers and footers (Odoo 18+, quotation builder),
  lost with a dump without filestore: `jsa quote-pdfs <db> -p <profile>` (`--list` shows the ids). Its
  `documents.toml` (id = file, see `documents.toml.sample`) and your PDFs go in that folder, ignored by git.

## Odoo versions

Used daily on Odoo 19, tested on 17 and 19; 18 and later versions should work, nothing being tied to a version number
except:
- `quote-pdfs`: Odoo 18 and later; `restore --neutralize`: Odoo 16 and later (both say so otherwise);
- demo data, loaded by default up to Odoo 18 and on request from 19: the coverage and test databases always get it.

## Developing jsa

**Layout.** One folder per feature in `jsa/`, built on `core/`:

| | |
|---|---|
| `cli.py` | the entry point: registers every feature and plugin through its `register(app)` |
| `core/` | config, PostgreSQL, addons on disk, running Odoo, plugins, terminal output (no command) |
| `db/` | restore, databases, modules |
| `structure/` | codebase report, coverage, bisect |
| `project.py`, `doctor.py`, `self_update.py` | `init`, `doctor`, `version`, `update` |

A feature never imports another one: what two of them share goes in `core/`.

**Conventions.** Output through `typer.echo` with an emoji prefix (✅ ❌ ⚠️ 🔄 ...); an error ends with
`typer.Exit(code=1)`. Only use what `typer` exposes: recent versions of Typer bundle click, there is no `click` to
import.

**Tests.** `pip install -e ".[dev]"`, then `pytest`: unit tests, no database or Odoo needed, a few seconds.

**License.** MIT, see [LICENSE](../LICENSE).
