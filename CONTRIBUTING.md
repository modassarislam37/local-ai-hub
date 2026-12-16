# Contributing to Local AI Hub

Thanks for your interest. Bug reports, ideas and pull requests are all welcome.

## Set up

Requirements: Python 3.11–3.13, Node.js 20+, macOS or Linux. A local model runtime
([Ollama](https://ollama.com)) is needed to use the app, but not to run the tests.

```bash
./scripts/setup.sh     # backend virtual environment and dependencies, frontend dependencies and build
./scripts/dev.sh       # backend on :8765 with reload, Next.js dev server on :3000
```

## Run the tests

```bash
./scripts/test.sh                                          # backend, frontend, type check, build
backend/.venv/bin/python -m pytest -q experiments/tests    # evaluation harness unit tests
```

The same tests run on every push and pull request (see `.github/workflows/ci.yml`). Tests that need a
real Ollama with models, or macOS `sandbox-exec`, skip themselves when those are missing.

## Making a change

1. Open an issue first for anything larger than a small fix, so we can agree on the approach.
2. Create a branch from `main`.
3. Keep changes focused, add or update tests, and update the docs where behaviour changes
   (README, `docs/`, `DEVELOPMENT_STATUS.md`).
4. Database changes need an Alembic migration in `backend/migrations/versions/`.
5. Open a pull request and fill in the template.

## Principles

- **Local first.** Nothing leaves the device unless the user turns it on. New cloud features must be opt-in.
- **Governed.** Tools that touch files or run commands go through the policy engine, approvals and audit log.
- **Recorded.** Model calls and automated decisions write ledger receipts; receipts never store prompt or
  reply text.
- **Measured.** Claims about quality belong in `experiments/` with objective scoring and saved per-item
  records.

## Code style

- Python: type hints, small functions, docstrings that explain *why*; follow the surrounding code.
- TypeScript: strict types; components in `apps/frontend/src/components`.
- Write comments and docs in plain English.

## Reporting security issues

Please do not open a public issue for security problems. See [docs/SECURITY.md](docs/SECURITY.md) and
contact the maintainer by email (in [CITATION.cff](CITATION.cff)).

By contributing you agree that your contributions are licensed under the [MIT License](LICENSE) and
that you follow the [Code of Conduct](CODE_OF_CONDUCT.md).
