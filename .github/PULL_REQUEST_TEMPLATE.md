## What this changes

## Why

## How it was tested
- [ ] `./scripts/test.sh` passes (backend, frontend, type check, build)
- [ ] `backend/.venv/bin/python -m pytest -q experiments/tests` passes
- [ ] Tried with a real local model (say which), if the change affects model calls

## Checklist
- [ ] No private data, keys or local paths in the change
- [ ] Data stays on the device unless the user opts in
- [ ] Docs updated (README, docs/, DEVELOPMENT_STATUS.md) where behaviour changed
- [ ] Schema changes have an Alembic migration
