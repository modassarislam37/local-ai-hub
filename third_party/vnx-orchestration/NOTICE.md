# VNX Orchestration: third-party notice

Parts of Local AI Hub's data layer are adapted from **VNX Orchestration** by Vincent van Deth
(https://github.com/Vinix24/vnx-orchestration), released under the MIT License (see `LICENSE`).
No VNX code was copied; these designs were re-implemented on SQLite/SQLAlchemy:

| In Local AI Hub | From VNX | How |
|---|---|---|
| `backend/hub/database/ledger.py` | Receipt ledger (`docs/core/11_RECEIPT_FORMAT.md`), hash chain, deterministic `compute_verdict` | One receipt per model call and dispatch transition, SHA-256 chained, accept/investigate/reject from facts only, one serialized writer. Stored in an append-only SQLite table instead of NDJSON. |
| `backend/hub/database/dispatch.py` | Runtime state machine contract (`docs/core/131_RUNTIME_STATE_MACHINE_CONTRACT.md`), leases, reconciler | Allowed-transition table, lease + heartbeat, expired leases become `stalled`, restart recovery. |
| `python -m hub doctor` | `vnx doctor` | A health report with suggested fixes; the checks themselves are the hub's own. |
| `backend/hub/orchestration/smart_router.py` | Smart router (`docs/core/110_SMART_ROUTER_DESIGN.md`) | Deterministic task classifier, hard constraints first (private stays local), ranking by recorded outcomes, decision recorded as a receipt. |
| `backend/hub/labs/service.py` review gate | Second-model review gate | A different model reviews the final report; advisory or blocking. |
| ledger seals in `ledger.py` | Chain epoch seals (ADR-029) | Chain head pinned in a file outside the database. |
