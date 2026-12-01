import shutil
from pathlib import Path

import pytest

from worldview.config import DEFAULT_CONFIG_DIR, load_config


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """A private copy of the real config files that a test may edit."""
    dest = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, dest)
    return dest


@pytest.fixture
def cfg(config_dir: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORLDVIEW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("WORLDVIEW_AI_PROVIDER", raising=False)
    return load_config(config_dir)
