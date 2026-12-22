# Cross-Component Tests & Evaluation Suite (Planned: Phases 3–6)

Directory layout for tests across the repository:

- `backend/tests/`: FastAPI, database, schema validation, ingestion, auth, and Commerce API tests (Phase 1 already includes `backend/tests/test_ingestion.py` with 9 passing tests).
- `tests/` (this folder): Cross-component tests added in later phases:
  - Phase 3: Remote MCP protocol compatibility & Streamable HTTP tool tests.
  - Phase 4: End-to-end safety & prompt-injection adversarial tests.
  - Phase 6: Automated evaluation runner across 25+ intents from `data/raw/intents.json`.
