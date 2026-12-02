"""Compare topic grouping with and without the optional meaning check. Saves nothing.

Run on a COPY of the database (set WORLDVIEW_DATA_DIR to the copy's folder), after
`python -m worldview embed` has stored vectors in that copy:

    .venv\\Scripts\\python scripts\\eval_embeddings.py --checks checks.json --thresholds 0.84 0.86 0.88 0.90

checks.json (article ids from earlier hand reviews):
    {"must_apart": [[101, 202], ...], "must_together": [[303, 404], ...]}

For each threshold it regroups the last 7 days in a dry run (rolled back) and prints:
- must-apart pairs wrongly joined (must be 0 to pass),
- must-together pairs joined,
- every pair of articles that the meaning check joined but the strict rules did not,
  with both headlines, so a person can judge them.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from worldview.__main__ import _separate_sources  # noqa: E402
from worldview.config import load_config  # noqa: E402
from worldview.db import models  # noqa: E402
from worldview.db.session import init_db, make_session_factory  # noqa: E402
from worldview.intel.embed import embed_settings  # noqa: E402
from worldview.intel.topics import assign_topics  # noqa: E402


def _pairs(placements: dict) -> set[tuple[int, int]]:
    groups: dict[int, list[int]] = {}
    for aid, tid in placements.items():
        groups.setdefault(tid, []).append(aid)
    return {p for ids in groups.values() for p in combinations(sorted(ids), 2)}


def _together(placements: dict, a: int, b: int) -> bool:
    return a in placements and placements.get(a) == placements.get(b)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--checks", type=Path, help="JSON file with must_apart / must_together id pairs")
    ap.add_argument("--thresholds", type=float, nargs="+", default=[0.84, 0.86, 0.88, 0.90])
    ap.add_argument("--now", help="ISO time to treat as now (default: newest article), so old checks stay in range")
    ap.add_argument("--show", type=int, default=40, help="max new joined pairs to print per threshold")
    args = ap.parse_args(argv)

    cfg = load_config()
    print(f"Database: {cfg.database_url}")
    factory = make_session_factory(init_db(cfg))
    es = embed_settings(cfg)
    checks = json.loads(args.checks.read_text()) if args.checks else {}
    apart = [tuple(p) for p in checks.get("must_apart", [])]
    together = [tuple(p) for p in checks.get("must_together", [])]

    with factory() as s:
        if args.now:
            now = datetime.fromisoformat(args.now)
        else:
            now = s.scalar(select(func.max(models.Article.published_at)))
        now = now.replace(tzinfo=now.tzinfo or timezone.utc)
        n_vec = s.scalar(select(func.count()).select_from(models.Article)
                         .where(models.Article.embedding_model == es.model))
        titles = dict(s.execute(select(models.Article.id, models.Article.title)).all())
        srcs = dict(s.execute(select(models.Article.id, models.Article.source_id)).all())
    print(f"Treating {now.isoformat()} as now. Articles with {es.model} vectors: {n_vec}")

    sep = _separate_sources(cfg)
    base = assign_topics(factory, now=now, rebuild=True, separate_sources=sep, dry_run=True).placements
    base_pairs = _pairs(base)
    print(f"\nSTRICT RULES: must-apart wrongly joined {sum(_together(base, a, b) for a, b in apart)}/{len(apart)}, "
          f"must-together joined {sum(_together(base, a, b) for a, b in together)}/{len(together)}")

    for th in args.thresholds:
        pl = assign_topics(factory, now=now, rebuild=True, separate_sources=sep, dry_run=True,
                           embed_model=es.model, embed_threshold=th).placements
        bad = [(a, b) for a, b in apart if _together(pl, a, b)]
        good = sum(_together(pl, a, b) for a, b in together)
        new = sorted(p for p in _pairs(pl) - base_pairs if srcs.get(p[0]) != srcs.get(p[1]))
        verdict = "FAIL" if bad else "ok"
        print(f"\nTHRESHOLD {th:.2f}: must-apart wrongly joined {len(bad)}/{len(apart)} [{verdict}], "
              f"must-together joined {good}/{len(together)}, new cross-source pairs {len(new)}")
        for a, b in bad:
            print(f"  WRONGLY JOINED #{a} {titles.get(a, '')[:90]!r}\n                 #{b} {titles.get(b, '')[:90]!r}")
        for a, b in new[:args.show]:
            print(f"  new: #{a} {titles.get(a, '')[:90]!r}\n       #{b} {titles.get(b, '')[:90]!r}")
        if len(new) > args.show:
            print(f"  ... {len(new) - args.show} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
