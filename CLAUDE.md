# django-absurd — project instructions

Django app wrapping [Absurd](https://earendil-works.github.io/absurd/) (Postgres-native
workflow engine). Package at repo root (`django_absurd/`, no `src/`). Specs live in
`docs/specs/`, plans in `docs/plans/`.

This file is about **maintaining** the project — conventions, testing, tooling. For
how-to / integration / usage (configuring the backend, enqueuing, workers, releasing),
see [`django_absurd/AGENTS.md`](django_absurd/AGENTS.md), the user-facing guide; don't
duplicate that material here.

## Naming

- **Functions must contain a verb** (`get_declared_queues`, `sync_queues`,
  `check_absurd_queues`) — never a bare noun (`queue_policies`, `absurd_client`). Avoid
  pointless `_`-prefixed helpers; if a helper exists, give it a real verb-name.
- Exception: autouse pytest fixtures never called directly (e.g. `_enable_db`) may keep
  the `_` + plain-name form.
- **Test fixture tasks read at their call site, not their definition.** The shared ones
  in `tests/tasks.py` / `tests/atasks.py` are always reached module-qualified
  (`tasks.capped`, `tasks.routed` — see Testing conventions), so a terse adjective name
  is fine there: the module supplies the missing noun. A task defined **locally in a
  test module** has no such prefix, so it must carry the verb itself
  (`make_group_on_immediate_backend`, `echo_int`), never a bare property or provenance
  (`off_backend`, `defined_elsewhere`, `plain`, `folded`). When a test binds a resulting
  `Task` _object_ to a local name, prefix it `task_` (`task_with_folded_defaults`) — the
  object is a noun, the function is not.
- **No leading-underscore module constants or helpers** — use plain names
  (`MUTABLE_OPTION_KEYS`, not `_MUTABLE_OPTION_KEYS`).
- **Module layout:** put helper functions BELOW the public function(s) that use them.

## Imports

- **Always `import typing as t`** — never `from typing import X`. Use `t.Any`,
  `t.TYPE_CHECKING`, `t.Sequence`, etc.
- **Absolute imports only** — no relative imports. Enforced by ruff
  (`ban-relative-imports = "all"`).

## Comments

- **A comment answers "why this, not the obvious alternative" — in ≤2 lines.** Longer
  reasoning goes in the commit message (why we changed it), `docs/WHY.md` (why the
  design is this shape), or a spec.
- **Delete-test:** if removing it costs a reader nothing the code already tells them,
  delete it. Never restate what the code does, narrate rejected alternatives, or
  describe what the code used to be.
- **Exception: write it out when the reason lives outside the code.**
  `names_a_queue_table` in `queues.py` explains that Postgres populates no
  `diag.table_name` for that error, which is why the match reads `message_primary`.
  Nothing in the code says that, so deleting the comment invites the next edit to undo
  it.

## Django system-check messages

- `msg` states the PROBLEM only; `hint` states the RESOLUTION. Never duplicate fix text
  in both.

## Exception hierarchy

- django-absurd raises its **own** exception types for its own failure modes, all under
  `DjangoAbsurdError`, defined in `django_absurd/exceptions.py`. Prefer a specific type
  over a bare stdlib/Django one when the condition is specific to this package.
- The type name carries the condition (`QueueNotDeclaredError`,
  `QueueNotProvisionedError`), and **the exception owns its message** — constructors
  take the data, callers never assemble text and no `format_*` helper is imported to
  build one.
- Named for the distributing package, not the upstream SDK: `DjangoAbsurdError`, never
  `AbsurdError`, because modules import from both `absurd_sdk` and `django_absurd` and
  the short name reads as the SDK's.
- Be honest about coverage: `except DjangoAbsurdError` catches the typed errors, not
  every error the package can raise — plain `ImproperlyConfigured`/`RuntimeError`/
  `TypeError` remain in `checks.py`, `connection.py`, and `test.py`'s guards for now.

## Exception chaining

- Re-raising a curated error inside an `except` always chains with `from exc` — never
  `from None`. Add `as exc` to the handler if it doesn't already bind a name.
  `from None` hides the real cause exactly when the curated message turns out to be the
  wrong guess.
- Pair this with narrowing the catch: classify first, re-raise the original untouched
  when the error isn't about what your curated message claims, chain with `from exc`
  when it is. `from exc` is not a licence to relabel broadly — see `names_a_queue_table`
  in `django_absurd/queues.py` for the worked example of both together.

## Testing

Test-authoring conventions live in [`tests/CLAUDE.md`](tests/CLAUDE.md) — read it before
writing or editing any test file. Running the suites:

- Tests run on the HOST via uv/tox (no app container). Four suites, each with its own
  `pytest.toml` and settings; invoke explicitly (a bare `uv run pytest` at repo root
  exits 4: `tests/conftest.py` imports auth models with no `DJANGO_SETTINGS_MODULE` set,
  so collection dies on an `ImproperlyConfigured` conftest import error):
  - `uv run pytest tests/core` — core django-absurd; `django_absurd.pg_cron` NOT
    installed; plain `db` service (`PGPORT`, default 5442).
  - `uv run pytest tests/pg_cron` — pg_cron app installed; requires the `db_pg_cron`
    service (`PGPORT_PGCRON`, default 5443); an ORDINARY test DB (`test_absurd_pg_cron`)
    with no extension — the central `cron.database_name` on that server is `postgres`, a
    different database entirely, and jobs reach it cross-database.
  - `uv run pytest tests/multidb` — multi-DB router suite; plain `db`.
  - `uv run pytest tests/benchmarks` — the `benchmarks/` harness, driven through its
    command line at a handful of tasks per stage; plain `db`. The tuned `db_bench`
    server is for real benchmark runs and need not be up.
- Two compose services back the suites: `db` (plain `postgres:18`) and `db_pg_cron`
  (`Dockerfile.pg_cron` + `shared_preload_libraries=pg_cron`). Start both:
  `docker compose up -d db db_pg_cron`. **These must be running before any suite.** If a
  connection is refused / `pg_isready` fails, the container is stopped (they don't
  survive a machine restart or a new session) — bring it up FIRST; don't diagnose it as
  anything cleverer. The same file holds a third, `db_bench` — the server for real
  benchmark runs, on a RAM data directory behind a `bench` profile so a bare `up -d`
  leaves it alone. No suite needs it. How to run the harness is in
  [`benchmarks/README.md`](benchmarks/README.md); why it measures the way it does, and
  what its numbers can and cannot support, is in
  [`benchmarks/CLAUDE.md`](benchmarks/CLAUDE.md).
- **`PGPORT` is read by both sides** — the port `db` publishes and the port the test
  settings connect to — so one value keeps them consistent. Set it whenever a system
  Postgres already owns 5432: otherwise `tests/core` runs against that server, and a
  system cluster with pg_cron installed makes `test_central_connection.py`'s "no
  pg_cron" assertion never fire. `PGPORT_PGCRON` does the same for `db_pg_cron`. Export
  both in a worktree — published ports are host-global, so a compose project name does
  not keep a worktree off the main checkout's 5442/5443.
- **The two gates to run before a commit** — not five separate commands:
  - `uvx --with tox-uv tox -e dev,bench_harness` — all four suites at one Python and one
    Django. `tests/benchmarks` has an env of its own, `bench_harness`, so CI runs it as
    a parallel job; naming both envs is what covers everything, and the order matters
    for coverage, below. Reach for the bare `uvx --with tox-uv tox` (full Python×Django
    matrix + min-max ty) only when a change could plausibly break on another version,
    not while iterating.
  - `uv run pre-commit run --all-files` — owns ruff-check, ruff-format, **ty**, and
    prettier. Never invoke `ruff` or `ty` directly; pre-commit already runs them, and a
    hand-rolled invocation drifts from the hook's flags and exclusions.
  - Iterating on one file is still `uv run pytest <path> -v`.
- **Codecov gates the MERGED coverage at 100%** (`codecov.yml`, project + patch status).
  The target is on the project status only, never per-flag: a single flag cannot reach
  100% because some branches exist on one Django version and not another (the
  central-extension check's `databases` guard is reachable on 6.0, skipped on 6.1), so
  only the union across the matrix is exact. Nothing equivalent sits in
  `[tool.coverage.report]` — a local run is one env, where those gaps are legitimate.
- **The combined coverage number only exists after all four suites run in order.**
  `tests/core` passes `--cov` (no append, truncating `.coverage`); the rest append. So a
  suite run alone leaves `.coverage` holding a partial picture, and `coverage.xml` is
  overwritten by whichever suite ran last. Read a total only after a full
  `tox -e dev,bench_harness`, in that order — `dev` runs `tests/core` first, so it is
  the run that truncates. A single-suite percentage means nothing on its own, and
  `benchmarks` alone leaves `.coverage` holding that suite only.
- **Coverage config lives in two files; keep them in step.** `pyproject.toml` measures
  `django_absurd/` and `tests/`; `tests/benchmarks/coverage.toml` adds `benchmarks/`,
  which only that suite runs (an unrun module reports different lines per Python
  version). Both use `source_dirs`, never `source` or `--cov=<dir>`: those strip the
  directory from XML filenames, and Codecov then merges same-named files.
- **Every tox test env runs the suites under `pytest-xdist`** (`-n auto` on each
  `pytest` command line, ty envs excluded), so parallel safety is exercised on every
  push instead of only when someone remembers to pass `-n`. Worker count is xdist's own
  `PYTEST_XDIST_AUTO_NUM_WORKERS`, which applies to `auto` only: CI pins it to 2 in
  `test.yml`, and unset it takes every core. **Pin it in your environment too** —
  `tests/multidb` creates a pair of databases per worker, and an unpinned `auto` on a
  many-core box times that out. `tox -e dev,bench_harness -- -n0` gives a serial
  baseline for telling a real failure from an xdist-only one. A bare
  `uv run pytest <path>` is unaffected — `-n` is in no suite's `addopts`, so pass it
  there yourself.
- Each suite runs with `--reuse-db` (addopts); add `--create-db` to rebuild after a
  migration change — including `tests/pg_cron`: its test DB is an ordinary one that
  pg_cron's launcher holds no session on (the launcher only ever connects to the central
  `cron.database_name` database, `postgres`), so `--create-db`'s DROP+CREATE just works,
  same as any other suite. No eviction dance needed. (Per-test isolation is separate and
  automatic: the pytest plugin's auto-cleanup hook
  (`django_absurd.test.install_absurd_cleanup`, wrapping
  `TransactionTestCase._post_teardown`) calls `flush_absurd_state()` after every
  DB-committing test, whose pg_cron branch runs the SCOPED
  `teardown_crons(include_admin=True)` — unschedules django-absurd's own
  settings-and-admin-authored jobs, never touching an unrelated cluster job. Files that
  vary queue/schema topology additionally apply the non-autouse `_isolate_queues`
  fixture (`tests/conftest.py`), which hard-drops the schema before AND after via
  `flush_absurd_state(drop_schema=True)`.)

## Typing is an extra layer, not the contract

- **Type checking is optional for our users.** They may run mypy, pyright, ty, or
  nothing at all. Downstream projects are under no obligation to type-check.
- **Our own gate is ty** (the pre-commit hook, plus the tox `-ty` envs at lowest and
  highest resolution). Its Django support reads models through `django-stubs`, but
  unlike the mypy plugin it does not type settings, lookup or constructor kwargs, or
  `values()` rows — tests carry those.
- **Suppress with `# ty: ignore[<rule>]`**, narrowest rule, on the offending line.
  `# type: ignore` does nothing (`respect-type-ignore-comments = false`), and
  `unused-ignore-comment` fails the run once the error stops occurring.
- Public API typing should stay **checker-agnostic** where it can — plain overloads and
  explicit signatures rather than checker-specific behavior — so mypy and pyright users
  get the same errors. Verify with `uvx pyright` when designing a typed surface.
- So **runtime behavior is the contract.** Every rule we enforce must raise a correct,
  self-explanatory Python error on its own — never rely on a checker having caught it
  first. Annotations, overloads, and `Never`/`NoReturn` tricks are a bonus layer that
  catches mistakes earlier for the users who opt in.
- When a nicer static message and a nicer runtime message conflict, **the runtime
  message wins**. Errors state the rule and show the fix (see the system-check
  convention above: problem in `msg`, resolution in `hint`).
- Don't lie to the checker to buy a tidier static error (e.g. hiding a method behind
  `if not t.TYPE_CHECKING` so it looks absent). Prefer a construction that is true at
  both layers.
- **Validate where it's important; don't go crazy.** Worth validating: configuration
  (`absurd.E009` on `DEFAULT_MAX_ATTEMPTS`), user-authored data that persists (pg_cron
  schedule grammar, model `full_clean`), and anything whose failure is silent or lands
  far from its cause. Not worth it: re-stating the SDK's own types at a call site when a
  wrong value blows up loudly on its own — a wrong signature or wrong type should fail
  the way Python or Postgres fails it, and duplicated policy drifts from the pinned SQL.
- Curated errors are for a **different category**: the caller is at the wrong door, not
  holding the wrong data — a param that belongs on `.using()`, a per-invocation field
  used at a definition site. Python's own message can't point at the right API, so those
  get a message naming the rule and showing the fix. Wrong _data_ gets no such
  treatment.

## Runtime

- Floor: **Django 6.0 / Python 3.12**.
- Requires the **psycopg (v3)** Django backend — the absurd SDK reuses Django's
  connection and needs psycopg3. Validate/assert this where we hand the connection to
  the SDK.
- One `AbsurdBackend` per project (deliberate). A non-default `DATABASES` alias requires
  `django_absurd.routers.AbsurdRouter` in `DATABASE_ROUTERS` (`absurd.E005`).
- No network at migrate time; Absurd SQL comes only from the pinned `absurdctl` wheel
  (dev dep).

## Changelog

`CHANGELOG.md` is rendered from the conventional-commit subjects by git-cliff
(`cliff.toml`), and the GitHub Release body is a slice of its top section — so the
commit title IS the changelog entry. Cutting a release:
`.claude/skills/release/SKILL.md`.

- `chore`, `ci`, `test`, `style` and `refactor` are dropped wholesale — including every
  Renovate commit, which is always `chore` (`renovate.json` pins `semanticCommitType`).
- **Raising a supported floor** (Django, Python, `absurd-sdk`, `croniter`) is
  user-facing: title it `feat` (or `feat!`) with the floor named in the subject — never
  `chore(deps)`, which would silently vanish from the changelog.
- `build` is kept as a **Requirements** section: the safety net for a hand-authored
  dependency change. Renovate cannot emit `build`, so a `build:` commit is always ours.
- **A breaking change is titled `feat!` or `fix!`** — never `refactor!`/`chore!`.
  Skipping happens before the Breaking-changes section is assembled, so a `!` on a
  dropped type takes the breaking change down with it, and it also goes missing from the
  `git-cliff --unreleased` summary the version decision is made from.
- **`revert:` renders**, in its own Reverts section — it is an allowed PR-title type,
  and taking a shipped feature back away is exactly what a user needs told.
- Only ever **prepend** to `CHANGELOG.md`. Regenerating it (`git-cliff -o`) destroys the
  hand-written history, `v0.1.0a2`–`a4` included.

## Workflow

- `superpowers:brainstorming` → `writing-plans` →
  `executing-plans`/`subagent-driven-development` on any non-trivial feature or bugfix.
