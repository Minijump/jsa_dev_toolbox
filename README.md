# jsa dev toolbox

A command line toolbox for Odoo developers: get a production database running locally in one command, see the state
of your custom addons (tests, coverage, dependencies), find the commit that broke a test.

## Install
Linux or WSL, Python 3.10+, PostgreSQL.
```bash
sudo apt install pipx postgresql-client graphviz && pipx ensurepath
git clone https://github.com/Minijump/jsa_dev_toolbox.git jsa_dev_toolbox && cd jsa_dev_toolbox
pipx install -e .
cp config.example.toml config.toml
```

## Set up
In `config.toml`: the folders of your addons (`[codebase] addons_roots`), one profile per Odoo installation
(`[profiles.19]`: its Python, `odoo-bin` and addons paths), and what a restore does to a database (the usual steps
are already there: 2FA off, every password `admin`, ...). Put your dumps in `dumps/`, then check it all with
`jsa doctor`.

Several projects (one repository of addons per company, say): `jsa init` in each one. Its `.jsa/` folder holds only
what differs from the toolbox's `config.toml` (its addons, its restore steps...) and its own reports; jsa uses it when
run from that folder or below, or with `jsa -P <folder> <command>`.

## Commands
| Command | What it does | Options |
|---|---|---|
| **Databases** | | |
| `jsa restore <db> [zip]` | restores a backup zip of `dumps/` with its filestore, runs the restore steps, saves a snapshot, lists the addons to update | `--neutralize -p <profile>`: run `odoo-bin neutralize` (odoo.sh dumps already are)<br>`--ignore-sql-errors`: go on when the SQL restore reported errors<br>`--ignore-pg-version`: restore a dump from a newer PostgreSQL than yours<br>`--no-snapshot`: keep the previous snapshot<br>`--postgres-user`: system user for the superuser-only extensions (default `postgres`) |
| `jsa snapshot <db>` | saves a copy of the database and its filestore | |
| `jsa reset <db>` | puts the database back to its snapshot, in seconds | |
| `jsa clone <db> <new>` | copies a database and its filestore into a new one | `--no-snapshot`: do not save the copy as its snapshot |
| `jsa list` | the local databases | |
| `jsa remove <db>` | deletes a database, its filestore, its snapshot and its scan of `jsa structure -d` | |
| `jsa pending-upgrades <db>` | the addons whose code version differs from the installed one, with the `-u` argument to paste | |
| `jsa enterprise <db>` | the enterprise modules installed, and which of your modules need them | |
| `jsa exp-date <db>` | pushes the expiration date to 2135 (`restore` already does it) | |
| **Codebase** | | |
| `jsa structure` | the report of your addons: lines of code, dependency graph, enterprise dependencies, security review, trends; also as text for an AI agent (`codebase_analysis/ai/`, see the [guide](docs/guide.md#working-with-an-ai-agent)) | `-c`: install and test the addons, measure their coverage: per module (each one alone with its dependencies) and whole (all together)<br>`-p <profile>`: the profile running them (by default the only one running the Odoo version of your addons)<br>`--standard-tests`: also run the tests of the standard modules they need (long)<br>`--mutation`: run `jsa mutation` first, on the same addons as without a name (Linux / WSL)<br>`-f`, `--force`: with `-c` or `--mutation`, also measure the addons whose last result is up to date<br>`--changed`: with `-c` or `--mutation`, only measure the addons whose own code changed, not those that depend on them (their last values stay in the report, marked ≈), no whole run<br>`-d`, `--database <db>`: also scan a database, read only: what it holds that the code does not, its enterprise modules, its groups and access rights (an explorer)<br>`--compare` (with `-d`): also install the same modules from the code in a temporary database and list the records of the modules that differ in it (minutes)<br>`-o`, `--open`: open the report when it is ready |
| `jsa report` | opens the last report | |
| `jsa coverage <addon>` | runs the tests of one addon and shows its coverage in the terminal: per file, the percentage and what is not covered, then the total; why each failing test failed | `-d`, `--database <db>`: in this database, where the addon is updated (without it: in a temporary one, minutes)<br>`-p <profile>`: the profile running them (by default the only one running the Odoo version of your addons)<br>`--data-dir`: see below |
| `jsa mutation [addon]...` | mutation testing: the small changes of the code of your addons that no test notices, in the report (Linux / WSL). Without a name: `[mutation] addons` of `config.toml`, else every addon. Only those never measured or out of date run | `-p <profile>`: the profile running them (by default the only one running the Odoo version of your addons)<br>`-v`, `--verbose`: list in the terminal the changes no test notices, then the summary<br>`--only <file, class, function or id>`: with one addon, only the changes of that code, e.g. to check a new test: shown in the terminal, not saved<br>`-w`, `--workers N`: tests run in parallel (default: half the processors, 4 at most)<br>`-f`, `--force`: also measure the addons whose last result is up to date<br>`--changed`: only measure the addons whose own code changed, not those that depend on them |
| `jsa backfill` | records in the history of the report (its trend) the commits listed in `backfill.toml`, each measured like `structure -c` with the profile of its Odoo version, with your events; `jsa structure` never adds to it | `--dry-run`: show the commits, their Odoo version and profile, what would be forgotten or counted; measure nothing<br>`--mutation`: also run the mutation testing on each commit, those already recorded included (hours); its score is drawn in the trend |
| `jsa bisect <test> <good> [bad]` | finds the commit that broke a test (`/module.test_name`), even a test written today: it is taken from your checkout | `-p <profile>` (required): the Odoo that runs the test<br>`--fast`: install the other modules once and copy that database for each commit |
| **Plugins** (shipped as examples, in `plugins/`) | | |
| `jsa quote-pdfs <db>` | puts back the PDF files of the quotation headers and footers (Odoo 18+), from `plugins/quote_pdfs/` | `-p <profile>` (required): the Odoo of the database<br>`--list`: only list them, with their id |
| **jsa** | | |
| `jsa init [folder]` | makes a folder a project: its settings (only what differs from the toolbox's `config.toml`), reviewed findings and reports in its `.jsa/` | |
| `jsa doctor` | checks PostgreSQL, graphviz, Chrome (for the tours), `config.toml`, the profiles and the plugins; says what jsa keeps on your disk (dumps, snapshots, reports) and what killed runs left there | |
| `jsa version` | which code runs, and whether the repository has newer commits | `--no-fetch`: do not ask the remote |
| `jsa update` | pulls and reinstalls jsa | |

`-P <folder>` before the command (`jsa -P ~/work/acme structure -c -p 19`): the project to work on, instead of the
one of the current folder. `--data-dir` (`restore`, `snapshot`, `reset`, `clone`, `remove`, `coverage`, `doctor`): Odoo's data folder, where the filestores
are, when it is not `~/.local/share/Odoo`. `jsa <command> --help` describes every argument and option.

## More
The [guide](docs/guide.md) covers the configuration, each command in detail, your own commands (plugins) and the
development of jsa. License: [MIT](LICENSE).
