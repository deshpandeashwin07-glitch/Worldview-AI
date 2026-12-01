"""Worldview AI command line.

    python -m worldview init-db          create / update the database
    python -m worldview check            check config, database and AI setup
    python -m worldview benchmark        hardware report
    python -m worldview benchmark --ollama [--model qwen2.5:3b]   also time the local AI
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict

from sqlalchemy import func, select

from worldview import __version__
from worldview.config import ConfigError, load_config
from worldview.logging_setup import setup_logging

log = logging.getLogger("worldview")


def cmd_init_db(cfg) -> int:
    from worldview.db.session import init_db
    init_db(cfg)
    print("Database ready:", cfg.database_url)
    return 0


def cmd_check(cfg) -> int:
    from worldview.ai.provider import get_provider
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    print(f"Worldview AI {__version__}")
    print(f"Usage mode:   {cfg.usage_mode}")
    print(f"Categories:   {', '.join(c.name for c in cfg.categories)}")
    active, refused = cfg.active_sources(), cfg.refused_sources()
    print(f"Sources:      {len(active)} active, {sum(not s.verified for s in active)} not yet verified")
    for s in refused:
        print(f"  REFUSED by licence ({s.licence}): {s.name}")

    engine = init_db(cfg)
    with make_session_factory(engine)() as s:
        n_articles = s.scalar(select(func.count()).select_from(models.Article))
        n_sources = s.scalar(select(func.count()).select_from(models.Source).where(models.Source.enabled))
    print(f"Database:     OK ({n_sources} enabled sources, {n_articles} articles)")

    provider = get_provider(cfg)
    ok, msg = provider.available()
    print(f"AI provider:  {provider.name} -> {msg}")
    return 0


def cmd_benchmark(cfg, use_ollama: bool, model: str | None) -> int:
    from worldview.ai.provider import OllamaProvider
    from worldview.benchmark import hardware_report, ollama_benchmark, save_report

    report = hardware_report(cfg.data_dir)
    if use_ollama:
        o = cfg.settings["ai"]["ollama"]
        provider = OllamaProvider(o["base_url"], model or o["model"], o.get("timeout_seconds", 300),
                                  o.get("max_output_tokens", 600), o.get("temperature", 0.2))
        print(f"Timing local model {provider.model} (first run includes loading, ~1-3 min)...")
        report.ollama = ollama_benchmark(provider)
    path = save_report(report, cfg.data_dir)
    print(json.dumps(asdict(report), indent=2))
    print(f"\nSaved to {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="worldview", description="Worldview AI")
    parser.add_argument("--config-dir", help="folder with settings.yaml, categories.yaml, sources.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="create or update the database")
    sub.add_parser("check", help="check config, database and AI setup")
    bench = sub.add_parser("benchmark", help="hardware report and optional local AI timing")
    bench.add_argument("--ollama", action="store_true", help="also time the local Ollama model")
    bench.add_argument("--model", help="Ollama model to time (default: from settings.yaml)")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config_dir)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    lg = cfg.settings["logging"]
    setup_logging(cfg.data_dir / "logs", lg["level"], lg["max_file_mb"], lg["backup_count"], console=False)
    log.info("Command '%s' started", args.command)
    try:
        if args.command == "init-db":
            return cmd_init_db(cfg)
        if args.command == "check":
            return cmd_check(cfg)
        if args.command == "benchmark":
            return cmd_benchmark(cfg, args.ollama, args.model)
    except Exception as exc:  # last-resort handler: log full detail, show a short message
        log.exception("Command '%s' failed", args.command)
        print(f"Error: {exc} (details in {cfg.data_dir / 'logs' / 'worldview.log'})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
