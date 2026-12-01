from worldview.__main__ import main


def test_check_command(cfg, config_dir, capsys):
    assert main(["--config-dir", str(config_dir), "check"]) == 0
    out = capsys.readouterr().out
    assert f"{len(cfg.active_sources())} active" in out and "AI provider:  none" in out


def test_bad_config_exits_cleanly(tmp_path, capsys):
    assert main(["--config-dir", str(tmp_path / "missing"), "check"]) == 2
    assert "Configuration error" in capsys.readouterr().err
