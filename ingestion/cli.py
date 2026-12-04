"""Argument types shared by the ingestion command-line tools."""

import argparse

from ingestion.soda import validate_dataset_id


def dataset_id_arg(value: str) -> str:
    """argparse type for --dataset: a clear usage error instead of a generic one."""
    try:
        return validate_dataset_id(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def positive_int(value: str) -> int:
    """argparse type for counts that must be at least 1."""
    number = int(value)  # argparse turns a ValueError into a usage error
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number
