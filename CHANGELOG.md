# Changelog

All notable changes to this project are recorded here. Dates are in YYYY-MM-DD.

## [Unreleased]

### Added
- Evaluation harness (`experiments/`) with four experiments: judge reliability (E1), knowledge base (E2),
  training effect (E3) and feedback routing (E4), with pilot results and per-item records.
- Paper draft (`paper/`).
- `review_batch` Training Center setting, and `--import-quantize` / `--review-batch` experiment options.
- CI workflow, contributing guide, code of conduct, citation file, issue and pull request templates.

### Changed
- **Lesson review is now solve-then-grade:** the judge answers each lesson's question itself, then grades
  the lesson against its own answer. In E1 the old batch review passed every wrong answer, and one judge
  skipped 80% of lessons.
- **Fine-tunes stay 4-bit:** LoRA output is fused at the base's 4-bit quantisation and imported into
  Ollama directly (about 4.6 GB for an 8B model instead of about 16 GB).
- Ollama models are unloaded before training and weight conversion, so 8B fine-tuning fits in 24 GB.
- E3 adds Qwen3's `/no_think` to prompts for models imported from MLX weights, which ignore the
  runtime's reasoning switch, and records whether reasoning appeared.

## [0.2.0] - 2026-12-15

### Added
- Accounts and login; agent APIs with private sessions and memory; Local Mind (merge, distill, export,
  LoRA fine-tune); Hermes Agent skills and tools; Recruitment room; connections for Claude Code, Codex,
  Gemini CLI, Qwen Code, Copilot CLI and custom agent CLIs; knowledge base; AI Training Center;
  Autopilot; smart router; receipt ledger with seals; backups and `doctor`.

See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) for details and validation notes.
