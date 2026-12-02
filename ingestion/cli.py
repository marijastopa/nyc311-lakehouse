"""Argument types shared by the ingestion command-line tools."""

import argparse

from ingestion.soda import validate_dataset_id


def dataset_id_arg(value: str) -> str:
    """argparse type for --dataset: a clear usage error instead of a generic one."""
    try:
        return validate_dataset_id(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
