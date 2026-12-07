"""Map NYC 311 complaint types to a small set of stable categories (#11).

The mapping is the reviewed file complaint_categories.toml next to this module, loaded with
importlib.resources so that it travels with the code. Its keys are normalised complaint types;
every type that is not listed, and a missing complaint type, maps to the default category
"other".

Normalisation: casefold, strip and collapse inner whitespace to one space. Casing differs
between agencies (PLUMBING and Plumbing) and changes when a record is re-published (HEAT/HOT
WATER became Heat/Hot Water in the HPD re-publication of 2026-12-03, docs/data-dictionary.md).
Every key in the file is ASCII, so casefold equals lower(); a Spark job can apply the same
normalisation with lower(regexp_replace(trim(x), '\\s+', ' ')) for ASCII input (Java's \\s
covers only ASCII whitespace, Python's str.split() all Unicode whitespace).

load_mapping() validates the file and raises MappingError (a ValueError) when:
  - the TOML is invalid, including a duplicate key;
  - schema_version is not 1, or a top-level, category or type entry has an unknown key;
  - a category ID does not match [a-z][a-z0-9_]*, or a label or description is empty;
  - the default category is not defined;
  - a type key is empty, not ASCII or not normalised;
  - a type maps to an undefined category or explicitly to the default;
  - a category other than the default is never used.

Usage (local and read-only: no API, no token):
  uv run python -m jobs.categories data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl [--top 40]
  uv run python -m jobs.categories data/sample/erm2-nwe9_2026-07-01_2026-08-01.jsonl [--top 40]

Prints the number of rows, raw spellings and normalised types, the types with more than one
spelling, the ranked types (count, share, cumulative share, category), the requests per
category and the coverage: the share of requests in a category other than the default.

Exit codes:
  0  The table was printed.
  1  The input could not be read or parsed, or the mapping file is invalid.
  2  Usage error (argparse exits with 2).
"""

import argparse
import json
import logging
import re
import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAPPING_PACKAGE = "jobs"
MAPPING_RESOURCE = "complaint_categories.toml"
SCHEMA_VERSION = 1
CATEGORY_ID = re.compile(r"[a-z][a-z0-9_]*")
TOP_LEVEL_KEYS = frozenset({"schema_version", "default", "categories", "types"})
CATEGORY_KEYS = frozenset({"label", "description"})


class MappingError(ValueError):
    """The mapping file is invalid."""


@dataclass(frozen=True)
class Category:
    label: str
    description: str


@dataclass(frozen=True)
class CategoryMapping:
    """Category definitions, the normalised type to category ID mapping and the default ID."""

    categories: dict[str, Category]
    types: dict[str, str]
    default: str

    def categorise(self, complaint_type: str | None) -> str:
        """The category ID of a raw complaint type; None and unknown types get the default."""
        if complaint_type is None:
            return self.default
        return self.types.get(normalise_complaint_type(complaint_type), self.default)


@dataclass
class TypeCounts:
    """Requests per normalised complaint type, with the raw spellings behind each type."""

    counts: Counter[str] = field(default_factory=Counter)
    spellings: dict[str, Counter[str]] = field(default_factory=dict)
    missing: int = 0

    @property
    def rows(self) -> int:
        return sum(self.counts.values()) + self.missing


def normalise_complaint_type(value: str) -> str:
    """Casefold, strip and collapse inner whitespace (spaces, tabs, newlines) to one space."""
    return " ".join(value.casefold().split())


def parse_mapping(text: str) -> CategoryMapping:
    """Parse and validate the TOML text of a mapping file."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MappingError(f"invalid TOML: {exc}") from exc

    unknown = set(data) - TOP_LEVEL_KEYS
    if unknown:
        raise MappingError(f"unknown top-level keys: {sorted(unknown)}")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise MappingError(f"schema_version must be {SCHEMA_VERSION}")

    categories = parse_categories(data.get("categories"))
    default = data.get("default")
    if not isinstance(default, str) or default not in categories:
        raise MappingError(f"default {default!r} is not a defined category")

    types = parse_types(data.get("types"), categories, default)
    unused = set(categories) - set(types.values()) - {default}
    if unused:
        raise MappingError(f"categories without a type: {sorted(unused)}")
    return CategoryMapping(categories=categories, types=types, default=default)


def parse_categories(table: Any) -> dict[str, Category]:
    if not isinstance(table, dict) or not table:
        raise MappingError("[categories] must define at least one category")
    categories = {}
    for category_id, entry in table.items():
        if not CATEGORY_ID.fullmatch(category_id):
            raise MappingError(f"invalid category ID {category_id!r}")
        if not isinstance(entry, dict):
            raise MappingError(f"category {category_id!r} must be a table")
        unknown = set(entry) - CATEGORY_KEYS
        if unknown:
            raise MappingError(f"category {category_id!r} has unknown keys: {sorted(unknown)}")
        texts = {key: entry.get(key) for key in sorted(CATEGORY_KEYS)}
        for key, value in texts.items():
            if not isinstance(value, str) or not value.strip():
                raise MappingError(f"category {category_id!r} needs a non-empty {key}")
        categories[category_id] = Category(**texts)
    return categories


def parse_types(table: Any, categories: dict[str, Category], default: str) -> dict[str, str]:
    if not isinstance(table, dict) or not table:
        raise MappingError("[types] must map at least one complaint type")
    for key, category_id in table.items():
        if not key or not key.isascii() or key != normalise_complaint_type(key):
            raise MappingError(f"type key {key!r} is empty, not ASCII or not normalised")
        if not isinstance(category_id, str) or category_id not in categories:
            raise MappingError(f"type {key!r} maps to undefined category {category_id!r}")
        if category_id == default:
            raise MappingError(f"type {key!r} maps explicitly to the default {default!r}")
    return dict(table)


def load_mapping() -> CategoryMapping:
    """Load and validate the reviewed mapping file that ships with this package."""
    resource = resources.files(MAPPING_PACKAGE).joinpath(MAPPING_RESOURCE)
    return parse_mapping(resource.read_text(encoding="utf-8"))


def count_complaint_types(lines: Iterable[str]) -> TypeCounts:
    """Count JSON Lines rows by normalised complaint_type.

    A row without complaint_type, or with one that is empty after normalisation, is counted as
    missing. Blank lines are skipped. Raises ValueError for a line that is not valid JSON or not
    a JSON object, and for a complaint_type that is not a string.
    """
    result = TypeCounts()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {number}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"line {number}: not a JSON object")
        raw = row.get("complaint_type")
        if raw is None:
            result.missing += 1
            continue
        if not isinstance(raw, str):
            raise ValueError(f"line {number}: complaint_type is not a string")
        key = normalise_complaint_type(raw)
        if not key:
            result.missing += 1
            continue
        result.counts[key] += 1
        result.spellings.setdefault(key, Counter())[raw] += 1
    return result


def category_counts(type_counts: TypeCounts, mapping: CategoryMapping) -> Counter[str]:
    """Requests per category ID; missing complaint types count for the default category."""
    result: Counter[str] = Counter()
    for key, count in type_counts.counts.items():
        result[mapping.types.get(key, mapping.default)] += count
    if type_counts.missing:
        result[mapping.default] += type_counts.missing
    return result


def coverage(type_counts: TypeCounts, mapping: CategoryMapping) -> float:
    """The share of requests in a category other than the default (0 to 1)."""
    total = type_counts.rows
    if total == 0:
        raise ValueError("no rows to compute coverage from")
    return 1 - category_counts(type_counts, mapping)[mapping.default] / total


def format_report(type_counts: TypeCounts, mapping: CategoryMapping, top: int) -> str:
    """The plain-text report printed by the CLI."""
    total = type_counts.rows
    if total == 0:
        raise ValueError("no rows to report on")
    raw_spellings = sum(len(spellings) for spellings in type_counts.spellings.values())
    lines = [
        f"Rows: {total:,}; missing complaint_type: {type_counts.missing:,}",
        f"Complaint types: {raw_spellings} raw spellings, {len(type_counts.counts)} normalised",
    ]
    multiple = [
        key
        for key, count in type_counts.counts.most_common()
        if len(type_counts.spellings[key]) > 1
    ]
    lines.append(f"Normalised types with more than one spelling: {len(multiple)}")
    for key in multiple:
        spellings = ", ".join(
            f"{raw} {count:,}" for raw, count in type_counts.spellings[key].most_common()
        )
        lines.append(f"  {key}: {spellings}")

    lines += ["", f"{'Rank':>4}  {'Count':>8}  {'Share':>7}  {'Cumul.':>7}  {'Category':<24} Type"]
    cumulative = 0
    for rank, (key, count) in enumerate(type_counts.counts.most_common(top), start=1):
        cumulative += count
        category = mapping.types.get(key, mapping.default)
        lines.append(
            f"{rank:>4}  {count:>8,}  {count / total:>7.2%}  {cumulative / total:>7.2%}  "
            f"{category:<24} {key}"
        )

    lines += ["", f"{'Category':<24}  {'Requests':>8}  {'Share':>7}"]
    for category, count in category_counts(type_counts, mapping).most_common():
        lines.append(f"{category:<24}  {count:>8,}  {count / total:>7.2%}")

    absent = sorted(set(mapping.types) - set(type_counts.counts))
    mapped_types = len(mapping.types) - len(absent)
    unmapped_types = len(set(type_counts.counts) - set(mapping.types))
    lines += [
        "",
        f"Mapped types in the input: {mapped_types} of {len(mapping.types)}"
        + (f" (absent: {', '.join(absent)})" if absent else ""),
        f"Types in {mapping.default}: {unmapped_types}",
        f"Coverage (requests not in {mapping.default}): {coverage(type_counts, mapping):.2%}",
    ]
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Count complaint types in a JSON Lines sample and show the category coverage."
    )
    parser.add_argument("sample", type=Path, help="JSON Lines file of 311 rows")
    parser.add_argument("--top", type=int, default=40, help="ranked types to list (default 40)")
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error(f"--top must be at least 1, got {args.top}")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, load the mapping, count the sample and print the report."""
    args = parse_args(argv)
    try:
        mapping = load_mapping()
        with args.sample.open(encoding="utf-8") as lines:
            type_counts = count_complaint_types(lines)
        report = format_report(type_counts, mapping, args.top)
    except (OSError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    print(report)
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(main())
