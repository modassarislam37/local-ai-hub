"""``python -m hub doctor``: check (and optionally repair) the hub's data and runtime health.

    python -m hub doctor            quick report
    python -m hub doctor --full     whole-file integrity check
    python -m hub doctor --fix      safe repairs (stale leases, search index, WAL, expired sessions)
    python -m hub doctor --backup   take a backup now
    python -m hub doctor --migrate  upgrade the schema (backs up first)
    python -m hub doctor --json     machine-readable output
"""
from __future__ import annotations

import argparse
import json
import sys

ICON = {"ok": "✔", "warn": "!", "fail": "✘"}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m hub doctor", description=__doc__.splitlines()[0])
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--migrate", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    from hub.core.config import get_settings
    from hub.database import maintenance
    from hub.database.engine import init_engine, run_migrations, sqlite_path

    init_engine()
    path = sqlite_path()
    out: dict = {"database": str(path) if path else get_settings().resolved_database_url}
    if path is not None and not path.exists():
        print(f"No database at {path} yet. Start the hub once (./scripts/start.sh) to create it.")
        return 1
    if a.backup:
        out["backup"] = str(maintenance.backup("doctor"))
    if a.migrate:
        out["migrated"] = {"backup": run_migrations()}
    if a.fix:
        out["fixed"] = maintenance.fix()
    out["report"] = maintenance.doctor(full=a.full)

    if a.json:
        print(json.dumps(out, indent=2, default=str))
    else:
        print(f"Local AI Hub doctor  ·  {out['database']}\n")
        for c in out["report"]["checks"]:
            print(f"  {ICON[c['status']]} {c['check']:<24} {c['detail']}")
            if c.get("fix"):
                print(f"      → {c['fix']}")
        for k in ("backup", "migrated", "fixed"):
            if k in out:
                print(f"\n{k}: {json.dumps(out[k], default=str)}")
        print(f"\nOverall: {out['report']['status'].upper()}")
    return 2 if out["report"]["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
