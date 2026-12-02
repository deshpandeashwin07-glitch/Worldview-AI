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
| 1. Foundation | Done | 29 tests pass on the laptop; Ollama deferred to Phase 4 |
| 2. Data collection | Done, pending 24-hour run | 60 verified sources, 2,819 articles collected on the laptop |
| 3. Database and processing | In progress | Tagging, countries, rewrite detection built; laptop test pending |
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
- [x] Setup script runs cleanly on the laptop (2026-12-01, Python 3.12.10, 29 tests pass)
- [x] `python -m worldview benchmark` saved for the laptop: 7.3 GB RAM total, only 0.7 GB free
      with normal apps open; 6 cores / 12 threads; 260 GB free disk
- [ ] Ollama benchmark: deferred to Phase 4 (try 1.5B and 3B with other apps closed)

Laptop notes: project lives at C:\Users\Ashwin\Projects\worldview-ai (outside OneDrive, which
can corrupt SQLite). Use `py -3.12` or `.venv\Scripts\python.exe`; plain `python` opens the
Microsoft Store stub on this laptop.

Known limitations:
- Network access to news sites could not be tested from the cloud environment (blocked by its
  network policy). Feed testing happens on the laptop in Phase 2.

## Phase 2 - Data collection

Built:
- Polite fetcher: robots.txt checked before every request (missing = allowed, 401/403/5xx or
  unreachable = not allowed), clear User-Agent, conditional requests (ETag / Last-Modified),
  retries with backoff for network errors, 429 and 5xx, 15 MB size cap, no cookies or logins
- Parsers: RSS / Atom (including arXiv) and the CISA Known Exploited Vulnerabilities JSON
- Runner: parallel downloads (6 at a time), one database transaction per source, one bad source
  never stops the run, heavy-job lock, sources failing 5 times in a row are retried every 6 hours
- Storage: original URL, cleaned URL, source, original publication date (marked "estimated" if
  the feed gives none), snippet only (no summary at all for headlines-only sources)
- Duplicate protection: same cleaned URL is never stored twice; the same headline from another
  source within 3 days is stored but linked to the first copy (it counts as corroboration)
- Source health per run (collection_runs table) and per source (last status, failures)
- Commands: `collect`, `sources`, `latest`
- 72 candidate sources in config/sources.yaml (60 enabled after the first laptop runs), all `verified: false`
- 76 automated tests

First laptop run (2026-12-01): 2,637 articles from 59 of 71 sources in 47 s, peak memory about
85 MB; second run added 13 (duplicate protection works). Fixes made after it:
- robots.txt now follows RFC 9309 (longest rule wins, wildcards). Python's built-in parser
  wrongly blocked feeds that sites allow; messages now say whether rules forbid a URL or
  robots.txt could not be read
- Non-standard dates (SEBI, RBI style) are parsed instead of being replaced by collection time
- PAN and Aadhaar numbers removed before storage; `redact` command cleans earlier rows
- Disabled: venturebeat (HTTP 429), msrc_blog (invalid feed), and five sites whose robots.txt
  refuses bots (HTTP 403): marketwatch, wsj_world, business_standard, moneycontrol, pib_india
- New `diagnose` command explains a single source

Second laptop run (2026-12-01): 74 tests; findings and fixes:
- Aadhaar rule matched figures in an RBI bond-auction table -> now needs a valid Verhoeff check
  digit AND the word Aadhaar/UID nearby (test added)
- RBI publishes Indian times without a zone -> per-source `timezone` setting (+05:30 for RBI, SEBI)
- Stored dates are corrected in place with `refresh-dates` (matches by link, deletes nothing)
  instead of deleting and re-collecting
- Also disabled after reading their robots.txt: arxiv_ai API (Disallow: /), cisa_kev and
  cisa_advisories (HTTP 403 to bots), the_register (Disallow: /), un_news (Disallow: */news/).
  arXiv is now collected through its RSS feed (arxiv_rss)
- `latest` shows "~" before estimated dates without hiding a digit

Third laptop run (2026-12-01): 74 tests pass; `redact` cleaned PANs from 10 SEBI articles (no
Aadhaar false matches); `refresh-dates` corrected all 40 SEBI/RBI dates with nothing deleted;
collection: 60 sources, 0 failed or blocked, 156 new, peak memory about 92 MB; 2,819 articles.
Follow-up fixes:
- Links containing a PAN (9 SEBI order URLs, lower case) are kept as the citation but flagged
  `link_has_identifier`; reports and the newsletter must never publish those links
- Older databases are upgraded automatically (new columns added, nothing dropped)
- feedparser deprecation warning removed
- All 60 enabled sources marked `verified: true`

Open items carried to Phase 3:
- arxiv_rss publishes about 1,700 papers a day; only 150 are kept per run, unranked. Phase 3 will
  rank papers by relevance to the categories before the cap is applied
- CISA (vulnerabilities and advisories) is not collected because cisa.gov refuses bots; look for
  a permitted alternative (for example the NVD API) in Phase 3
- Commercial-use terms of each publisher still need a human check before newsletter use

Deferred: full article text extraction (trafilatura) moves to Phase 4, where the analysis needs it.

Gate to finish Phase 2:
- [x] All tests pass in the cloud (76)
- [x] Real collection on the laptop; broken sources disabled, 60 working ones marked verified
- [ ] 24 hours of hourly collection without errors (runs with Phase 6 scheduling, or manually)

## Phase 3 - Database and processing

Built:
- Category tagging without AI: whole-word keyword rules from `config/categories.yaml` (title counts
  double, the source's own categories add a small bonus, per-category threshold). An article can
  have several categories; the strongest is its primary one
- Country tagging from country names, demonyms, cities and institutions (case-sensitive, so "us"
  and "china" the material do not count); the source's own country is not assumed
- Rewritten-duplicate detection: headlines from different sources within 3 days that share most
  of their words are linked to the first copy (kept as corroboration, hidden from `latest`)
- Large feeds can be ranked by relevance before the per-run cap (`rank_by_relevance`), used for
  arXiv's ~1,700 papers a day
- `worldview/publish.py`: the single place outputs get links and text; links flagged as
  containing identifiers are never returned, and identifiers are removed again from text
- Commands: `process`, `process --reprocess`, `run-cycle` (collect + process), `categories`,
  `latest --category/--country/--all`
- Database upgrades itself (new `processed_at` column)
- 112 automated tests

First laptop run (2026-12-01): 2,819 articles processed in 35 s (about 72 MB); tagging checked by
hand on the newest 12 per category: Cybersecurity 12/12, AI 11/12, Business 10/12, Technology
9/12, Data Privacy 2/12, India 10/10. Fixes made:
- Supporting keywords ("+"): general words such as fine, penalty, compliance, regulation,
  consent, surveillance, scientists, researchers, GitHub, bank only count alongside a main keyword
- Excluded phrases per category (West Bank, bank locker, bank holiday ...) for Business
- New Business phrases (public listing, MCLR, lending rates, tariffs, GDP); India adds "Keralam"
- Duplicate grouping rewritten: the first PUBLISHED article is the original, every copy points
  at it directly (no chains), the 3-day window is checked per pair, explainers / opinion /
  "why ..." pieces are never linked to news, and `--reprocess` rebuilds all links
- Every mistake from the review is now a regression test

Second laptop review (random samples of 20 per category, 2026-12-01): Cybersecurity 95%, AI 90%,
India 93%, Business 80%, Technology 70%, Data Privacy 60% (only 10 tagged). Fixes made:
- More supporting-only words (shares, takeover, banking, Nvidia, operating system) with precise
  phrases added (share price, shares jump, hostile takeover, data protection authority/law/act ...)
- "AI Act" matched case-exactly (plain "AI act" is ordinary wording); "rocket" narrowed to rocket
  launches/engines; banking malware and Android TV box phrases excluded
- `default_category` for specialist feeds when no keyword matches: arXiv -> AI, SEBI and RBI ->
  Business & Finance
- aws_whats_new capped at 15 a run (it was 37% of Technology)
- Duplicates: every copy is compared directly with its original (no transitive grouping),
  reworded headlines must be within 24 hours (identical ones 3 days), previews ("to host",
  "set to meet") are never grouped with the event
- 129 automated tests

Third laptop review (fresh random samples, 2026-12-01): every category scored at least 85%, and
the duplicate links checked out (no chains, no same-source links, no original newer than its
copy, no window violations). Phase 3 meets its target. Small fixes from that review:
- Data Privacy adds "differential privacy"; Business adds foreign investment, FDI, board or
  director resignations, and "investor" as a supporting word
- Cybersecurity no longer counts "GDPR breach" or "breach of contract/trust/privilege"
- Technology excludes "Android fraud"; Business excludes "Nasdaq-listed"
- 137 automated tests

Open items carried to Phase 4:
- Technology leans on AWS announcements (the cap applies per run, so it eases with new collections)
- Very few Data Privacy stories and none on India's DPDP Act: PIB's robots.txt refuses bots, so
  permitted DPDP sources (MeitY / Data Protection Board pages) are needed
- arXiv papers fall back to AI; using each paper's own arXiv category would be more precise
- Each publisher's terms for commercial newsletter use still need a human check

## Phase 4 - Intelligence engine (in progress)

Built so far (no AI, no new dependencies):
- Topics (`worldview/intel/topics.py`): related articles from different sources are grouped by
  rarity-weighted word overlap. A match also needs two shared headline words, one of them an
  ordinary word rather than a name, so two unrelated Apple stories stay apart. Duplicate copies
  join their original's topic. Topics close after 3 quiet days. Importance favours the number of
  independent sources and recent activity
- Trends (`worldview/intel/trends.py`): per day, how many different sources mention each headline
  term, category and country, compared with the previous 7-day average
- Commands: `analyse [--rebuild]`, `topics`, `trends`; `run-cycle` now also analyses
- 146 automated tests

First laptop review (2026-12-01): groups that formed were mostly right (20 of 25), but many
same-event articles were split (22 of the 28 closest split pairs were one event). Wrong groups were
shopping guides and unrelated SEBI orders; trend scores were meaningless without history. Fixes:
- Event words now come from a list of news verbs and nouns (breach, shuts, detects, fined ...)
  matched on a light stem, whatever the capitalisation; very close matches with 4+ shared
  headline words may join without one
- Open topics about the same development are merged, but only when every article of the smaller
  topic matches the larger one (no chaining)
- Regulator boilerplate ("Adjudication Order in the matter of") is ignored; shopping round-ups
  are left out of topics and trends
- Topic titles: the headline closest to the whole topic, never a live blog or explainer if
  avoidable
- `topics` shows only the 5 categories by default (`--all` for everything)
- Trends: numbers, months, common headline verbs, "UN" and country names removed from keywords;
  earlier days scaled by how many sources were collected; `trends` shows the last full day and
  says "building baseline" until 7 days of regular collection exist; rows are updated, never
  deleted
- `analyse --rebuild` only regroups the last 7 days
- 152 automated tests

Second laptop review (new sample, 2026-12-01): 22 of 25 groups right (88%, up from 80%); React2Keys,
Estonia and WP Rocket now whole. But the shopping filter treated any "deal" as shopping and hid 14
real stories (India-US trade deal, takeovers, share deals), and big stories (Canada cyberattack,
Nvidia hearing, Anthropic delay) were still split. Fixes:
- Shopping needs a clear shopping phrase ("Cyber Monday deals", "best ... deals", "deals under $",
  coupons, "up to 50% off"); "deal" alone is news. Horoscopes are also left out. `analyse` lists
  what it left out
- Topic vectors use word stems (suspects/suspected, cyberattacks/cyberattack); hyphens joined
  (cyber-attack); country adjectives mapped (Canadian -> Canada)
- "lose/loss" removed from event words (its stem matched "Los Angeles"); vague words (against,
  board, government ...) no longer count as event words
- Four or more shared headline words plus an event word allow a lower similarity; very close
  topics may merge without an event word; rejected merges are logged with their scores
- SEBI "Order for Compliance" / "General Remittance Order" / appeal numbers ignored
- Topic category chosen by total keyword evidence (not a tie on article counts)
- "Who is / What is ..." headlines are not used as topic titles when a news headline exists
- Trends: more vague words removed; a day only counts towards the baseline when collection ran in
  at least 12 different hours and reached at least half the usual sources
- 182 automated tests

Third laptop review (2026-12-01): the filter fix worked (all 54 left-out titles were shopping or
horoscopes), but looser matching dropped accuracy to 13 of 25 (52%): big topics pulled in other
stories (four separate breaches in one topic, Nvidia board news inside the hearing topic). Joining
two stories is worse than splitting one, so matching was redesigned around article pairs:
- Two articles match only if their headlines share a name or number (an "anchor", e.g. Canada,
  React2Keys, 182) AND an event word, and enough of the shorter headline; or they are the same
  headline reworded. A shared company alone or a shared theme alone ("hackers exploit") is never
  enough. Words other articles use in lower case count as ordinary words, which handles Title Case
- A topic of 3+ articles accepts a new article only if it matches two members; topics merge only
  when two article pairs across them match
- `group_own_items: false` for AWS, SEBI, RBI and arXiv: their items never group with each other
- Subject nouns (bill, law, model, policy, rate) and reporting verbs no longer count as events
- `analyse --dry-run` regroups in memory and saves nothing, for comparing rules
- After a rebuild, topics left empty are marked merged with zero counts; dormant counts are fixed
- Left-out articles are recorded once (`topic_excluded`), not re-checked and re-logged every run
- Horoscopes get no category ("Gemini" the sign is not the AI model); `cyber-attack*` added
- Country adjectives come from a fixed list (no more eurozone -> EU); more vague trend words removed
- A day counts towards the trend baseline with collection in at least 8 different hours
- 186 automated tests, including one realistic mix of every right and wrong group from the review

Fourth laptop review (2026-12-01): the pair-based rules kept more stories together but joined
separate ones (36% of sampled topics right; 5 of 13 must-apart checks). Comparing all four
versions on the same database: must-together went 8 -> 14 -> 18 -> 22 of 30 while must-apart went
11 -> 9 -> 5 -> 5 of 13. Headline word rules cannot tell "same event" from "same subject".
Decision: STRICT mode by default. Topics only group copies and reworded headlines (4+ shared
words, 60% overlap); a newcomer must match half the topic; merges obey the same rule per article
(closes the merge gap); AWS/SEBI/RBI/arXiv items appear at most once per topic. Source counts are
therefore conservative (stories are split rather than wrongly joined). Must-apart cases are hard
tests; must-together cases are marked expected-to-fail until meaning comparison is added.
Next: a small free local text-comparison model (needs the owner's approval to download).
- 183 automated tests pass, 4 expected failures (must-together, strict mode)
- Strict-mode laptop check: 13 of 13 must-apart checks passed; 21 of 25 sampled topics right
  (84%), 18 of 19 multi-source topics right. One wrong group came from dates ("October 28, 2026")
  counting as shared words. Fixes: dates (months, years, day numbers next to a month) are ignored
  in headline matching; same-source matches need 80% overlap; a duplicate copy cannot bring a
  second AWS/SEBI/RBI/arXiv item into a topic; topics regrouped by a rebuild go dormant at once
  if their last article is older than 3 days; must-apart checks are now ordinary tests
- 188 automated tests pass, 4 expected failures (must-together, strict mode)
- Reports must treat topic source counts as "at least N sources": strict grouping splits
  big stories, so counts are often too low and a story can appear more than once
- Laptop check of 9cbb1d9 (2026-12-01): all 13 must-apart and 9 extra checks pass; real database
  rebuilt with strict topics; random sample 24 of 25 right (96%), 0 wrong (existing articles, so
  a sample of newly collected articles is still needed). Date matching now finds full dates in
  the raw headline ("28-29 May 2026", "May 28", "October 19 and October 28, 2026"), so the verb
  "may" is not a month and "28 killed in October floods" keeps 28

Assessments (rule-based, no AI) - `worldview/intel/assess.py`:
- For each active topic with 2+ sources: statements from the opening sentences of feed snippets
  (headline if none). The same statement from 2+ different sources is labelled FACT (meaning
  corroborated); from one source CLAIM, attributed; the system's own notes ASSESSMENT
- Differing figures (e.g. "5 million customers" vs "6 million customers") between sources are
  stored as conflicts with source and time; a source updating its own figure is not a conflict;
  percentages are ignored (too often about different things). Worded as "sources report
  different figures ... may reflect updates over time"
- "Why it matters" is left empty rather than invented; it is for the optional local AI step
- Statements quote short feed snippets and are internal; newsletter text must be our own wording
- Rebuilt only when a topic's articles change; `brief <topic id>` prints it; `topics` shows ids,
  "at least N sources" and a flag for differing figures; `run-cycle` and `analyse` include it
- 192 automated tests

Assessment review on the laptop (2026-12-01): only 7 of 26 FACT statements were fully supported by
every listed source; 13 credited a source with details it did not report (word overlap merged a
short related sentence into a longer one). Sentences themselves were never invented, and every
single-source CLAIM was attributed correctly. Changes:
- FACT labels, merged statements and generated summaries are switched OFF. A brief now lists
  each source's own headline and first clean sentence, attributed, marked "not verified"
- Text cleaning: "Mr." / "U.S." no longer split sentences; feed footers ("The post ... appeared
  first on"), "[...]", newsletter intros and cut-off sentences are dropped
- Figure comparison is disabled until it can tell totals from single incidents, killed from
  injured, and estimates from minimums
- Wording: "Earliest article in this group" (not "first reported"), "Countries mentioned" (not
  "where"), "at least N feeds" (feeds are not independent publishers)
- Briefs rebuild when a topic's articles, their text, or the rules change (RULES_VERSION), so the
  50 saved briefs are replaced on the next run; `brief` refuses to show an out-of-date brief and
  says INTERNAL RESEARCH ONLY
- 193 automated tests
- Laptop check of 15278e8: all 229 reports in 50 rebuilt briefs were one article's own words with
  the right source (0 misattributions, 0 FACTs, 0 summaries). Follow-ups (RULES_VERSION 3):
  Fortune's "Everything you need to know..." opener and IEEE's "also appeared in ... newsletter"
  line removed; The Hindu's feeds (`snippet_complete: true`) keep whole sentences that have no
  final full stop unless they look cut off (nothing is added to the text); every headline is
  always shown and sentences fill the remaining room; `topics` says "feeds"
- 196 automated tests
- Follow-ups (RULES_VERSION 4): IEEE's "This article is crossposted from ... newsletter" line
  removed; the "Everything you need to know" opener is removed only for feeds marked
  `newsletter_feed: true` (Fortune); feed settings are part of the brief fingerprint, so changing
  them in sources.yaml rebuilds affected briefs
- Laptop check of af631db: real briefs replaced (247 reports, 0 misattributions, 0 FACTs);
  new-article topic check has 7 eligible topics so far (all right; too few to score)

### Optional local model for same-event grouping (owner approved testing, 2026-12-01)

Code is in place but OFF (`ai.embeddings.enabled: false`). Nothing is downloaded until the owner
confirms the list below. Strict word rules stay as the fallback; the meaning check only adds
cross-source joins (same 48 h window, at least one shared headline word, quorum and
one-per-topic rules unchanged). Same-source pairs never join on meaning.

- `python -m worldview embed [--limit N] [--force]` stores vectors (skips if free memory < `min_free_mb`, 800 MB).
- `python -m worldview analyse --dry-run --embed-threshold 0.88` previews grouping with vectors.
- `scripts/eval_embeddings.py --checks checks.json --thresholds ...` compares thresholds with the
  must-apart / must-together checks on a database copy and lists every new join for hand review.

Download list for the laptop (Windows, Python 3.12), checked 2026-12-01:

| Item | Size | Licence |
|---|---|---|
| Model Qdrant/bge-small-en-v1.5-onnx-Q (BAAI bge-small-en-v1.5, quantised) | ~67 MB | MIT |
| onnxruntime 1.32.0 | 15.9 MB | MIT |
| numpy 2.5.5 | 12.0 MB | BSD-3-Clause (+ permissive bundled parts) |
| pillow 13.0.0 | 6.9 MB | MIT-CMU |
| hf_xet 1.8.0 | 3.7 MB | Apache-2.0 |
| tokenizers 0.23.3 | 2.7 MB | Apache-2.0 |
| huggingface_hub 1.33.0 | 0.8 MB | Apache-2.0 |
| fastembed 0.9.1 and 20 small packages (protobuf, fsspec, filelock, loguru, mmh3, py_rust_stemmers, tqdm, click, requests, urllib3, certifi, charset_normalizer, idna, packaging, flatbuffers, typing_extensions, anyio, h11, httpcore; plus colorama / win32_setctime on Windows) | ~3 MB | Apache-2.0, MIT, BSD, MPL-2.0, PSF-2.0 |

Total about 112 MB (packages ~45 MB, some already installed). All free and open source; no account,
key or paid service. Model test needs normal apps closed (laptop had only 0.2 GB free with apps open).

#### Laptop test result (2026-12-02, database copy, 1,678 articles from the last 7 days)

Owner approved the download in writing. pip installed exactly the listed 20 packages; model revision
aa8f8b060edb (67 MB). Embedding took 83 s, peak 519 MB, free memory never below 1,238 MB.
Tests on laptop: 203 passed, 4 xfailed. Real database unchanged; model still OFF in settings.

| Rules | Must-apart pairs joined (of 305) | Must-together pairs joined (of 260) | New cross-source pairs |
|---|---|---|---|
| Strict only | 0 | 110 | - |
| meaning 0.82 | 7 (fail) | 193 | 207 |
| meaning 0.85 | 5 (fail) | 170 | 124 |
| **meaning 0.88** | **0** | **146** | **64** (63 right, 1 borderline, 0 wrong by hand review) |
| meaning 0.90 | 0 | 126 | 39 |
| meaning 0.92 | 0 | 114 | 16 |

Failures below 0.88 were separate Nvidia stories (board changes vs compliance chief vs Huang hearing)
and two Cyber Monday headphone deals the shopping filter missed. 0.88 was chosen on the same reviewed
stories, so before switching it on: review a fresh sample of newly collected articles (whole topics,
not just pairs), and keep the must-apart checks automatic.

## Phase 5 - Dashboard (in progress)

- `worldview/dashboard/data.py`: read-only queries (overview, topics, topic detail with brief, trends,
  category and daily counts, latest articles, feed health). Tested directly; a test checks they change nothing.
- `worldview/dashboard/app.py`: Streamlit pages Overview, Trends, Latest articles, Feed health.
  Times shown in Asia/Kolkata. Warns if no collection for 3 hours. Stale briefs are not shown.
- `python -m worldview dashboard` binds to 127.0.0.1 only, usage statistics off.
- Cloud: 210 passed, 4 xfailed; every page rendered headless on test data and on an empty database.
- Laptop: hourly collection scheduled 11:00-19:00 Mon-Sat (owner approved 2026-12-02).
- Trends baseline now uses the 7 most recent days with regular collection (looking back up to 21 days),
  so Sundays and other days the laptop is off are skipped instead of counted as zero. The default
  trends day is the latest such day. (Laptop schedule is Mon-Sat 11:00-19:00 IST.)

## Collection while the laptop is off (owner approved 2026-12-02)

- `.github/workflows/collect.yml`: GitHub Actions runs `remote-export` every 2 hours (free minutes,
  ~700-1,400 of 2,000/month). It collects into a throwaway database and keeps the last 96 hours of items
  in `inbox.jsonl.gz` on the `collected` branch, force-pushed each run so the branch never grows.
- Laptop: `run-cycle` imports that file first (`collection.remote_inbox.enabled`), through the same
  storage code (duplicate checks, redaction, headlines-only rules). `python -m worldview import-remote`
  does it by hand. A failure to read the branch is logged and the cycle continues.
- Same rules as the laptop: robots.txt respected, only headlines, links, dates and permitted summaries.
