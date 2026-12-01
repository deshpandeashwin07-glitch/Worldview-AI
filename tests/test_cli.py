from worldview.__main__ import main


def test_check_command(cfg, config_dir, capsys):
    assert main(["--config-dir", str(config_dir), "check"]) == 0
    out = capsys.readouterr().out
    assert f"{len(cfg.active_sources())} active" in out and "AI provider:  none" in out


def test_bad_config_exits_cleanly(tmp_path, capsys):
    assert main(["--config-dir", str(tmp_path / "missing"), "check"]) == 2
    assert "Configuration error" in capsys.readouterr().err


def test_redact_command_cleans_existing_rows(cfg, config_dir, capsys):
    from sqlalchemy import select
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory, session_scope
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        src = s.scalar(select(models.Source).limit(1))
        s.add(models.Article(source_id=src.id, url="https://x/1", canonical_url="https://x/1", url_hash="h1",
                             title="Order (PAN: AAACU1234K)", title_hash="t1"))
    assert main(["--config-dir", str(config_dir), "redact"]) == 0
    assert "from 1 stored articles" in capsys.readouterr().out
    with factory() as s:
        assert "AAACU1234K" not in s.scalars(select(models.Article.title)).one()
