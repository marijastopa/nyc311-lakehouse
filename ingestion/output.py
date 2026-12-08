"""Writing measurement results to disk and formatting them as text tables.

Only the standard library is used, so the module is available with the runtime dependencies
alone (`uv sync --no-dev`), and the local tools that import it (compare_snapshots) do not load
ingestion.soda or httpx.
"""

import errno
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from ingestion.errors import describe_error

logger = logging.getLogger(__name__)

Record = dict[str, Any]


def discard(path: Path) -> None:
    """Delete a temporary file if it exists; log a failure instead of raising it."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete %s: %s", path, describe_error(exc))


def write_record(record: Record, path: Path, overwrite: bool = False) -> None:
    """Write the record as JSON via a temporary file in the same directory.

    With overwrite, os.replace moves the temporary file into place. Without it, an existing
    path raises FileExistsError and is left unchanged. No temporary file remains.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
            f.write("\n")
        if overwrite:
            os.replace(temp, path)
        else:
            link_new(temp, path)
    finally:
        discard(temp)


def link_new(temp: Path, path: Path) -> None:
    """Give temp the name path, failing if path exists; never replaces a file."""
    # A check followed by os.replace could still replace a file created in between; os.link
    # refuses an existing target atomically.
    try:
        os.link(temp, path)
    except FileExistsError:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path)) from None
    except OSError as exc:
        raise OSError(
            f"Could not create {path} without the risk of replacing a file: {describe_error(exc)}"
        ) from exc


def aligned(rows: list[list[str]], indent: str = "") -> list[str]:
    """Rows of cells as left-aligned columns, without trailing spaces."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        (indent + "  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True))).rstrip()
        for row in rows
    ]
