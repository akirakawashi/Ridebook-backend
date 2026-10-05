# AGENTS.md — Ridebook backend

Entry point for an agent: only what matters in every task. Setup, environment variables,
CI/CD and the MVP scope are covered in [README.md](README.md) — don't restate them here.

## Always

- **Checks before you call it done:** first run `pdm run ruff check --fix .` and
  `pdm run ruff format .`, then run `pdm check` (ruff + ruff format + pyrefly + OpenAPI
  generation) and `pdm test`. The tests spin up real PostgreSQL and MinIO via Testcontainers,
  so they are not instant — that's normal. If something failed, say so.
- **Documentation is part of the change, not a follow-up.** Before calling anything done,
  re-read [README.md](README.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
  `.env.example` against what you just changed, and fix whatever the change made untrue —
  deleting what no longer exists, not appending a correction below it. A document that lies
  costs more than a missing one: the next reader trusts it and builds on something gone.
- **Python lines are at most 110 characters.** Ruff is the source of truth for enforcement;
  do not bypass the limit with ad-hoc ignores.
- **Layering is not negotiable: `api → application → infrastructure`.** The API layer never
  imports `infrastructure`. An endpoint reads the request, calls one use-case service and
  returns what it got back; it does not touch a repository, a bucket or a transport. Use
  cases import those directly, and that is the intended direction, not a shortcut. The rule
  is executable: `.importlinter` states it as five contracts and `pdm check` runs them, so a
  wrong direction fails the build rather than a review. Turn the dependency round rather than
  adding an exemption.
- **A port exists only where a config flag picks the implementation.** One qualifies:
  `SmsService` (`API_SMS_MODE`). Everything with a single implementation is imported
  directly — wrapping it in an abstraction buys nothing and hides where the work happens.
  That is why Redis, object storage and the repositories are all called straight from the
  use case and have no port of their own.
- **What `infrastructure` may import from `application`:** a port it implements, an error
  from `application/errors`, and the shared vocabulary in `application/types`. Never a use
  case.
- **State with a deadline lives in Redis, everything else in PostgreSQL.** A verification
  code cannot be recomputed and dies in minutes, so it expires on its own instead of being
  a row somebody has to clean up. Anything that must survive a restart, or that will be
  asked about later, is a table.
- **`session.commit()` lives in exactly one place: `commit_now`.** Call it from a use case
  where the client acts on the returned value — the request's own commit runs after the
  response has already gone out, where a failure can be reported to nobody.
- **A rule written into a model raises `RequestInvalidError`, never `ValueError`.** Pydantic
  wraps a `ValueError` into a `ValidationError` of its own, where the project's own words
  become one entry of a list; anything else it passes straight out of validation, so the rule
  reaches the boundary as an ordinary error of this project and leaves in the common envelope.
  A `ValueError` is right only where the caller parses defensively and translates the failure
  itself — the feed cursor does.
- **Only Alembic changes the schema.** No hand-written `CREATE`/`ALTER` anywhere, tests
  included: they run the same `upgrade head` as production.
- **ORM table names are singular.** Every table has exactly one primary-key column named
  `<__tablename__>_id`.
- **Docstrings and comments are in English, tests included.** Explain *why*, don't restate
  the signature. Russian stays where it is data: quoted names, messages a user reads.

## Rules for this file

- No longer than ~50 lines. It carries what applies to every task; what applies to one
  feature belongs in the code next to that feature.
- **Only write down what the code doesn't already say:** decisions and their reasons,
  non-obvious constraints, agreements. File listings and restated signatures go stale first.
- Delete what's outdated instead of appending below it. A file nobody trusts is worse than
  no file at all.
