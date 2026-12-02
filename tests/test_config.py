import pytest
import yaml

from worldview.config import ConfigError, load_config


def _edit(path, fn):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_real_config_loads(cfg):
    assert cfg.usage_mode == "commercial"
    assert {c.key for c in cfg.categories} == {"ai", "cybersecurity", "business_finance",
                                               "technology", "data_privacy"}
    assert len(cfg.active_sources()) >= 10
    assert all(s.licence != "non_commercial" for s in cfg.active_sources())
    assert cfg.ai_provider == "none"


def test_non_commercial_source_refused_in_commercial_mode(config_dir, monkeypatch, tmp_path):
    monkeypatch.setenv("WORLDVIEW_DATA_DIR", str(tmp_path))
    def enable_guardian(d):
        for s in d["sources"]:
            if s["key"] == "guardian_api":
                s["enabled"] = True
    _edit(config_dir / "sources.yaml", enable_guardian)
    cfg = load_config(config_dir)
    assert "guardian_api" in {s.key for s in cfg.refused_sources()}
    assert "guardian_api" not in {s.key for s in cfg.active_sources()}


@pytest.mark.parametrize("field,value,message", [
    ("licence", "free-ish", "licence"),
    ("type", "scrape", "type"),
    ("url", "ftp://x", "url"),
    ("reliability", 3, "reliability"),
    ("categories", ["sports"], "unknown categories"),
])
def test_bad_source_rejected(config_dir, field, value, message):
    _edit(config_dir / "sources.yaml", lambda d: d["sources"][0].__setitem__(field, value))
    with pytest.raises(ConfigError, match=message):
        load_config(config_dir)


def test_duplicate_source_key_rejected(config_dir):
    _edit(config_dir / "sources.yaml", lambda d: d["sources"].append(dict(d["sources"][0])))
    with pytest.raises(ConfigError, match="duplicate"):
        load_config(config_dir)


def test_robots_txt_cannot_be_disabled(config_dir):
    _edit(config_dir / "settings.yaml",
          lambda d: d["collection"].__setitem__("respect_robots_txt", False))
    with pytest.raises(ConfigError, match="robots"):
        load_config(config_dir)


def test_unknown_ai_provider_rejected(config_dir):
    _edit(config_dir / "settings.yaml", lambda d: d["ai"].__setitem__("provider", "openai"))
    with pytest.raises(ConfigError, match="ai.provider"):
        load_config(config_dir)


def test_missing_file_reported(config_dir):
    (config_dir / "categories.yaml").unlink()
    with pytest.raises(ConfigError, match="not found"):
        load_config(config_dir)
