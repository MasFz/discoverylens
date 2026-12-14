"""Loading local settings from .env without overriding the real environment."""

from __future__ import annotations

import os

from discoverylens.env import load_env_file


def test_env_file_sets_only_missing_non_empty_values(tmp_path, monkeypatch):
    for name in ("DL_TEST_NEW", "DL_TEST_QUOTED", "DL_TEST_EXPORT", "DL_TEST_EMPTY", "DL_TEST_COMMENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DL_TEST_EXISTING", "from-shell")
    env = tmp_path / ".env"
    env.write_text("# comment\n\nDL_TEST_NEW=value-1\nDL_TEST_EXISTING=from-file\nDL_TEST_QUOTED=\"a # b\"\n"
                   "export DL_TEST_EXPORT='x'\nDL_TEST_EMPTY=\nDL_TEST_COMMENT=v # note\nnot a valid line\n")
    loaded = load_env_file(env)
    assert sorted(loaded) == ["DL_TEST_COMMENT", "DL_TEST_EXPORT", "DL_TEST_NEW", "DL_TEST_QUOTED"]
    assert os.environ["DL_TEST_NEW"] == "value-1"
    assert os.environ["DL_TEST_EXISTING"] == "from-shell"  # the real environment wins
    assert os.environ["DL_TEST_QUOTED"] == "a # b" and os.environ["DL_TEST_EXPORT"] == "x"
    assert os.environ["DL_TEST_COMMENT"] == "v"
    assert "DL_TEST_EMPTY" not in os.environ  # a blank template line masks nothing


def test_missing_file_and_disabled_loading_do_nothing(tmp_path, monkeypatch):
    assert load_env_file(tmp_path / "absent.env") == []
    monkeypatch.setenv("DISCOVERYLENS_ENV_FILE", "")
    assert load_env_file() == []  # how the test suite keeps a developer's real .env out


def test_env_file_location_is_configurable(tmp_path, monkeypatch):
    monkeypatch.delenv("DL_TEST_OTHER", raising=False)
    other = tmp_path / "custom.env"
    other.write_text("DL_TEST_OTHER=1\n")
    monkeypatch.setenv("DISCOVERYLENS_ENV_FILE", str(other))
    assert load_env_file() == ["DL_TEST_OTHER"]
    monkeypatch.delenv("DL_TEST_OTHER")


def test_example_file_contains_no_credentials():
    from tests.conftest import REPO_ROOT

    example = (REPO_ROOT / ".env.example").read_text()
    for line in example.splitlines():
        if line.strip() and not line.startswith("#") and "KEY" in line.split("=")[0]:
            assert line.split("=", 1)[1].strip() == "", line.split("=")[0]
