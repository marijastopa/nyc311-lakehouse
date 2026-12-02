"""Error helpers shared by the ingestion command-line tools."""


def describe_error(exc: BaseException) -> str:
    """Error type and the first line of its message, so each error is logged on one line.

    Some error messages span several lines; only the first is logged.
    """
    lines = str(exc).splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__
