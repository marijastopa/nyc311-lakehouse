"""Smoke tests: the Python environment matches the project setup."""

import sys


def test_python_version() -> None:
    assert sys.version_info[:2] == (3, 12)


def test_runtime_and_dev_dependencies_import() -> None:
    """httpx (runtime) and duckdb and pandas (dev group, used by the notebooks) import and work.

    The dev group is part of the default `uv sync`, which is what the tests run with.
    """
    import duckdb
    import httpx
    import pandas

    assert duckdb.sql("SELECT 42").fetchall() == [(42,)]
    assert httpx.__version__
    assert pandas.__version__
