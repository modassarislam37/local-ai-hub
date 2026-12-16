"""Collect the latest complete (non-smoke) run of each experiment into results/REPORT.md."""
from __future__ import annotations

import json
from datetime import datetime

from experiments.bench.harness import RESULTS

TITLES = {"e1": "Judge reliability", "e2": "Knowledge base", "e3": "Training effect", "e4": "Feedback routing"}


def latest() -> dict[str, object]:
    found = {}
    for d in sorted(RESULTS.glob("e[1-4]-*")) if RESULTS.exists() else []:
        if "smoke" in d.name or not (d / "summary.md").exists():
            continue
        found[d.name.split("-")[0]] = d  # sorted by timestamp: the last one wins
    return found


def build() -> None:
    runs = latest()
    lines = ["# Local AI Hub · experiment report", "", f"Generated {datetime.now():%Y-%m-%d %H:%M}.", ""]
    if not runs:
        lines.append("No completed runs yet. Run e.g. `backend/.venv/bin/python -m experiments.run e1`.")
    for exp in ("e1", "e2", "e3", "e4"):
        d = runs.get(exp)
        if d is None:
            lines += [f"## {exp.upper()} · {TITLES[exp]}", "", "_Not run yet._", ""]
            continue
        m = json.loads((d / "manifest.json").read_text()) if (d / "manifest.json").exists() else {}
        mach = m.get("machine", {})
        body = (d / "summary.md").read_text().split("\n", 1)[1]
        lines += [f"## {exp.upper()} · {TITLES[exp]}", "",
                  f"Run `{d.name}` · {mach.get('chip', '?')}, {mach.get('memory_gb', '?')} GB · "
                  f"Ollama {m.get('ollama', {}).get('server_version', '?')} · hub schema {m.get('hub', {}).get('schema')}",
                  body.strip(), ""]
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / "REPORT.md"
    out.write_text("\n".join(lines))
    print(out)
