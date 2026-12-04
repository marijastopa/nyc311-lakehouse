"""Writing measurement results to disk.

Only the standard library is used, so the module is available with the runtime dependencies
alone (`uv sync --no-dev`).
"""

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
    """Delete a temporary file while another error is handled; never hide that error."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete %s: %s", path, describe_error(exc))


def write_record(record: Record, path: Path) -> None:
    """Write the record as JSON via a temporary file in the same directory and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temp, path)
    except BaseException:
        discard(temp)
        raise
