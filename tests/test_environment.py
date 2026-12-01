"""Smoke tests: the Python environment matches the project setup."""

import sys


def test_python_version() -> None:
    assert sys.version_info[:2] == (3, 12)


def test_core_dependencies_import() -> None:
    import duckdb
    import httpx
    import pandas

    assert duckdb.sql("SELECT 42").fetchall() == [(42,)]
    assert httpx.__version__
    assert pandas.__version__
