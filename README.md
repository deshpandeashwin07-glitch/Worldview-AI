# Worldview AI

**One Intelligence Platform. A World of Information.**

Worldview AI is an autonomous global intelligence platform. It collects news and official
information from 50 to 100 reliable sources, removes duplicates, groups related developments,
spots trends, and produces daily intelligence reports. It clearly separates **verified facts**,
**reported claims** and **AI assessments**.

It runs entirely on a Windows laptop with free, open-source software. It never uses a paid
service and never calls the Claude, OpenAI or Gemini APIs. AI analysis, when enabled, comes from a
small model running locally through [Ollama](https://ollama.com).

> Status: **Phase 3 (Database and processing) in progress.** See [PROGRESS.md](PROGRESS.md).

## Requirements

- Windows 10 or 11 (64-bit), 8 GB RAM or more, about 10 GB free disk
- Python 3.12 (3.11 or newer works)
- Internet connection while collecting
- Optional, for AI assessments: Ollama with a ~3B model (about 2 GB download)

## Installation (Windows)

1. **Install Python 3.12** from python.org/downloads. On the first installer screen, tick
   **"Add python.exe to PATH"**.
2. **Install Git** from git-scm.com (default options are fine).
3. **Download the project**:
   ```powershell
   cd $HOME\Documents
   git clone https://github.com/<your-account>/worldview-ai.git
   cd worldview-ai
   ```
4. **Run the setup script** (creates a private Python environment, installs packages, creates
   the database and runs the tests):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
   ```

### Optional: local AI model

1. Install Ollama for Windows from ollama.com/download.
2. Download the starting model (about 2 GB):
   ```powershell
   ollama pull qwen2.5:3b
   ```
3. Time it on your laptop:
   ```powershell
   .\.venv\Scripts\python.exe -m worldview benchmark --ollama
   ```
4. If the benchmark is acceptable, set `ai.provider: "ollama"` in `config/settings.yaml`.

## Commands

| Command | What it does |
| --- | --- |
| `python -m worldview init-db` | Create or update the database (safe to repeat) |
| `python -m worldview check` | Check settings, sources, database and AI setup |
| `python -m worldview benchmark` | Report CPU, RAM, disk and which AI model sizes fit |
| `python -m worldview benchmark --ollama` | Also time the local AI model |
| `python -m worldview collect` | Collect once from every active source |
| `python -m worldview collect --source krebs` | Collect from one source (repeat `--source` for more) |
| `python -m worldview sources` | Health of every source: articles, failures, last status |
| `python -m worldview run-cycle` | **The hourly job:** collect, process, then analyse |
| `python -m worldview process` | Tag new articles with categories and countries, link rewritten duplicates |
| `python -m worldview process --reprocess` | Redo all articles (after editing `categories.yaml`) |
| `python -m worldview categories` | Articles per category and top countries, last 7 days |
| `python -m worldview analyse` | Group articles into topics and update daily trend counts (`--rebuild` regroups) |
| `python -m worldview topics` | Most important current topics in the 5 categories (`--category cybersecurity`, `--all`) |
| `python -m worldview brief 123` | One topic's assessment: facts (2+ sources), claims (1 source, attributed) and system notes such as differing figures |
| `python -m worldview trends` | Unusual coverage on the last full day (`--type keyword/category/country`, `--today`) |
| `python -m worldview latest` | The 20 most recent stories (`~` marks a date the source did not give) |
| `python -m worldview latest --category cybersecurity --country IN` | Filter by category and/or country |
| `python -m worldview diagnose sebi` | Fetch one source and explain robots.txt, parsing and dates (stores nothing) |
| `python -m worldview refresh-dates sebi rbi_press` | Correct stored dates from the live feed (matches by link, deletes nothing) |
| `python -m worldview redact` | Remove PAN / Aadhaar numbers from articles already stored |
| `python -m pytest -q` | Run all tests |

Use `.\.venv\Scripts\python.exe` in place of `python` unless the virtual environment is activated
(`.\.venv\Scripts\Activate.ps1`).

## Project layout

```
worldview-ai/
  config/
    settings.yaml      main settings (schedule, AI provider, limits)
    categories.yaml    intelligence categories and keywords - add new ones here
    sources.yaml       sources with licence and reliability - add new ones here
  worldview/
    config.py          loads and validates config
    logging_setup.py   rotating log file in data/logs
    benchmark.py       hardware and local AI benchmark
    db/                database schema, full-text search, setup
    collect/           collector: polite fetcher (robots.txt), feed/API parsers, runner
    process/           category and country tagging, rewritten-duplicate detection
    publish.py         rules every output must follow (no flagged links, identifiers removed)
    ai/                AI provider switch (none | ollama), local only
    utils/lock.py      one heavy job at a time (protects 8 GB RAM)
  scripts/             Windows setup (later: scheduler setup)
  tests/               automated tests
  data/                database, logs, reports (created automatically, not in Git)
```

## Configuration

- **Sources**: each source in `config/sources.yaml` has a `licence`:
  `open`, `headlines_only` (paywalled: headline, date and link only) or `non_commercial`.
  Because content is used for a newsletter, `usage.mode` is `commercial` and non-commercial
  sources are refused automatically.
- **Categories**: add a block to `config/categories.yaml`. Removed categories are deactivated,
  never deleted, so history is kept.
- **Secrets** (email password, optional API keys) go in `.env`, created from `.env.example`.
  `.env` is excluded from Git.

## Rules the system follows

- Respects robots.txt using the official standard (RFC 9309); cannot be switched off. Sites
  that refuse bots (robots.txt HTTP 401/403) are not collected. Never bypasses paywalls or logins.
- Removes Indian PAN numbers, and Aadhaar numbers named as such (valid check digit and the word
  Aadhaar/UID nearby), from titles and summaries before storing (DPDP Act). Article links are kept
  exactly as published, because changing them would break citations; some official links (e.g.
  SEBI orders) contain identifiers, so reports and the newsletter show link text, never raw URLs.
- Stores links, metadata and permitted content with the original source and publication date.
- Newsletter and dashboard show short summaries plus links, never copied article text.
- Never invents information: if an article cannot be accessed, it says so.
- AI output is always labelled as an assessment and checked against its sources.

## Logs

All commands write to `data/logs/worldview.log` (rotated at 5 MB, 5 files kept).

## Dashboard (Phase 5)

```
.venv\Scripts\python -m pip install -r requirements.txt     # once: adds Streamlit
.venv\Scripts\python -m worldview dashboard                 # opens http://localhost:8501
```

Read-only and reachable from this computer only (127.0.0.1). Pages: Overview (counts, top topics by
category with each topic's brief and article links, coverage charts), Trends, Latest articles, Feed
health. Briefs are marked INTERNAL RESEARCH ONLY. Links containing personal data are never shown.
Press Ctrl+C in the window to stop it.
