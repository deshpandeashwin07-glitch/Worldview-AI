# Worldview AI - Progress

Plan: "Worldview AI: Architecture and Development Plan" (approved 1 December 2026).

## Decisions

| Date | Decision |
| --- | --- |
| 2026-12-01 | Architecture approved: Python app, SQLite, Task Scheduler, Streamlit, local Ollama |
| 2026-12-01 | Usage is commercial (newsletter campaign + internal research): non-commercial sources refused |
| 2026-12-01 | Categories stay at the five in the brief (AI, Cybersecurity, Business & Finance, Technology, Data Privacy & Regulations) |
| 2026-12-01 | Reuters and AP excluded (no free public feed) |
| 2026-12-01 | Code kept in a private GitHub repository |

## Phase status

| Phase | Status | Notes |
| --- | --- | --- |
| 1. Foundation | Code complete, tested in cloud; laptop check pending | See below |
| 2. Data collection | Not started | Starter 10 sources are in config/sources.yaml, unverified |
| 3. Database and de-duplication | Not started | Schema already in place |
| 4. Intelligence engine | Not started | Model choice depends on laptop benchmark |
| 5. Dashboard and search | Not started | |
| 6. Automation and email | Not started | |
| 7. Testing and documentation | Not started | |

## Phase 1 - Foundation

Built:
- Project structure, requirements.txt, README.md, .env.example, .gitignore
- Config loader with validation (sources, categories, settings); licence rule for commercial use;
  robots.txt respect cannot be disabled
- Logging to data/logs/worldview.log with rotation
- Database schema (SQLite via SQLAlchemy): sources, categories, countries, entities, articles,
  article tags, topics, topic relations, conflicts, assessments, labelled statements
  (fact / claim / assessment), trend points, daily reports, collection runs
- Full-text search index (SQLite FTS5) kept in sync by triggers
- AI provider switch: `none` (default) or `ollama`; refuses any non-local address
- Heavy-job lock so collection, AI batch and reports never overlap
- Hardware and local-AI benchmark command
- Windows setup script
- 29 automated tests

Tested:
- All 29 tests pass (Linux, Python 3.13, cloud environment).
- Not yet tested on the Windows laptop (needs Python, Git and Ollama installed).

Gate to finish Phase 1:
- [ ] Setup script runs cleanly on the laptop
- [ ] `python -m worldview benchmark` saved for the laptop
- [ ] `python -m worldview benchmark --ollama` with qwen2.5:3b saved for the laptop

Known limitations:
- Network access to news sites could not be tested from the cloud environment (blocked by its
  network policy). Feed testing happens on the laptop in Phase 2.
