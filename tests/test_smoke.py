"""Smoke test — confirms the package imports and its version matches pyproject."""

import pathlib
import tomllib

import mentar


def test_version_is_set():
    pyproject = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert mentar.__version__ == tomllib.loads(pyproject.read_text())["project"]["version"]
