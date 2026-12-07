"""Tests for the complaint type to category mapping (no network, no data/ files)."""

import json
from collections import Counter
from pathlib import Path

import pytest

from jobs.categories import (
    CATEGORY_ID,
    CategoryMapping,
    MappingError,
    TypeCounts,
    category_counts,
    count_complaint_types,
    coverage,
    format_report,
    load_mapping,
    main,
    normalise_complaint_type,
    parse_mapping,
)

VALID = """\
schema_version = 1
default = "other"

[categories.heating]
label = "Heat and hot water"
description = "No heat or hot water."

[categories.noise]
label = "Noise"
description = "Noise from any source."

[categories.other]
label = "Other"
description = "Everything else."

[types]
"heat/hot water" = "heating"
"noise - residential" = "noise"
"""


def small_mapping() -> CategoryMapping:
    return parse_mapping(VALID)


def jsonl(*types: str | None) -> list[str]:
    rows = [
        {"unique_key": str(i)} | ({} if t is None else {"complaint_type": t})
        for i, t in enumerate(types)
    ]
    return [json.dumps(row) + "\n" for row in rows]


# Normalisation


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HEAT/HOT WATER", "heat/hot water"),
        ("Heat/Hot Water", "heat/hot water"),
        ("  Noise -   Residential ", "noise - residential"),
        ("Noise\t-\nResidential", "noise - residential"),
        ("Noise - Residential", "noise - residential"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalise_complaint_type(raw: str, expected: str) -> None:
    assert normalise_complaint_type(raw) == expected


# The reviewed file


def test_reviewed_file_loads() -> None:
    mapping = load_mapping()
    assert mapping.default == "other"
    assert len(mapping.types) == 55
    assert len(mapping.categories) == 12


def test_reviewed_file_keys_are_normalised_ascii() -> None:
    for key in load_mapping().types:
        assert key.isascii()
        assert key == normalise_complaint_type(key)


def test_reviewed_file_categories_are_defined_and_used() -> None:
    mapping = load_mapping()
    assert all(CATEGORY_ID.fullmatch(category_id) for category_id in mapping.categories)
    used = set(mapping.types.values())
    assert used <= set(mapping.categories)
    assert used | {mapping.default} == set(mapping.categories)
    assert mapping.default not in used


@pytest.mark.parametrize(
    ("raw", "category"),
    [
        ("HEAT/HOT WATER", "heating"),
        ("Heat/Hot Water", "heating"),
        ("Snow or Ice", "snow_ice"),
        ("PLUMBING", "housing_conditions"),
        ("Plumbing", "housing_conditions"),
        ("Elevator", "buildings_construction"),
        ("WATER LEAK", "housing_conditions"),
        ("Water System", "water_sewer"),
        ("Rodent", "sanitation"),
        ("Derelict Vehicles", "vehicles_parking"),
        ("Non-Emergency Police Matter", "other"),
        ("Consumer Complaint", "other"),
        ("Illegal Fireworks", "noise"),
        ("Root/Sewer/Sidewalk Condition", "street_infrastructure"),
        ("Graffiti", "sanitation"),
        ("Obstruction", "sanitation"),
        ("Indoor Air Quality", "housing_conditions"),
        ("Water Maintenance", "water_sewer"),
        ("Sewer Maintenance", "water_sewer"),
        ("Damaged Tree", "parks_trees"),
        ("Maintenance or Facility", "parks_trees"),
        ("Vendor Enforcement", "other"),
        ("Lead", "other"),
    ],
)
def test_reviewed_file_borderline_choices(raw: str, category: str) -> None:
    assert load_mapping().categorise(raw) == category


# Validation


def test_parse_valid_mapping() -> None:
    mapping = small_mapping()
    assert mapping.types == {"heat/hot water": "heating", "noise - residential": "noise"}
    assert mapping.categories["noise"].label == "Noise"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (VALID + '"heat/hot water" = "noise"\n', "invalid TOML"),
        ("schema_version = 1\n[types\n", "invalid TOML"),
        (VALID.replace("schema_version = 1", "schema_version = 2"), "schema_version"),
        (VALID.replace('default = "other"', 'default = "other"\nextra = 1'), "top-level"),
        (VALID.replace('default = "other"', 'default = "missing"'), "default"),
        (VALID.replace('default = "other"\n', ""), "default"),
        (VALID.replace("[categories.noise]", "[categories.Noise]"), "category ID"),
        (VALID.replace('label = "Noise"', 'label = "Noise"\ncolour = "red"'), "unknown keys"),
        (VALID.replace('label = "Noise"', 'label = " "'), "label"),
        (VALID.replace('description = "Everything else."\n', ""), "description"),
        (VALID.replace('"heat/hot water" =', '"HEAT/HOT WATER" ='), "not normalised"),
        (VALID.replace('"heat/hot water" =', '"heat/hot  water" ='), "not normalised"),
        (VALID.replace('"heat/hot water" =', '"" ='), "empty"),
        (VALID.replace('"heat/hot water" =', '"café" ='), "not ASCII"),
        (VALID.replace('= "heating"', '= "heat"'), "undefined category"),
        (VALID.replace('= "heating"', "= 1"), "undefined category"),
        (VALID + '"noise" = "other"\n', "explicitly to the default"),
        (VALID.replace('"heat/hot water" = "heating"\n', ""), "without a type"),
        (VALID.split("[types]")[0], "[types]"),
        ('schema_version = 1\ndefault = "other"\n[types]\n"a" = "other"\n', "[categories]"),
    ],
)
def test_parse_rejects_invalid_mapping(text: str, message: str) -> None:
    with pytest.raises(MappingError, match=message.replace("[", r"\[")):
        parse_mapping(text)


# Categorise


@pytest.mark.parametrize(
    ("raw", "category"),
    [
        ("  HEAT/HOT   water ", "heating"),
        ("Heat/Hot Water", "heating"),
        ("Noise - Residential", "noise"),
        ("Illegal Parking", "other"),
        ("", "other"),
        (None, "other"),
    ],
)
def test_categorise(raw: str | None, category: str) -> None:
    assert small_mapping().categorise(raw) == category


# Counting


def test_count_complaint_types_merges_spellings() -> None:
    lines = jsonl("HEAT/HOT WATER", "Heat/Hot Water", "Heat/Hot Water", "Noise", None, "  ")
    result = count_complaint_types(["\n", *lines])
    assert result.counts == Counter({"heat/hot water": 3, "noise": 1})
    assert result.spellings["heat/hot water"] == Counter({"Heat/Hot Water": 2, "HEAT/HOT WATER": 1})
    assert result.missing == 2
    assert result.rows == 6


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{not json\n", "line 1: invalid JSON"),
        ("[1, 2]\n", "line 1: not a JSON object"),
        ('{"complaint_type": 7}\n', "line 1: complaint_type is not a string"),
    ],
)
def test_count_complaint_types_rejects_bad_lines(line: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        count_complaint_types([line])


# Coverage


def test_category_counts_and_coverage() -> None:
    counts = TypeCounts(
        counts=Counter({"heat/hot water": 5, "noise - residential": 2, "illegal parking": 2}),
        missing=1,
    )
    assert category_counts(counts, small_mapping()) == Counter(heating=5, noise=2, other=3)
    assert coverage(counts, small_mapping()) == pytest.approx(0.7)


def test_coverage_when_everything_is_other() -> None:
    counts = TypeCounts(counts=Counter({"illegal parking": 4}))
    assert coverage(counts, small_mapping()) == 0


def test_coverage_without_rows_is_an_error() -> None:
    with pytest.raises(ValueError, match="no rows"):
        coverage(TypeCounts(), small_mapping())


def test_format_report() -> None:
    counts = count_complaint_types(jsonl("HEAT/HOT WATER", "Heat/Hot Water", "Illegal Parking"))
    report = format_report(counts, small_mapping(), top=40)
    assert "Complaint types: 3 raw spellings, 2 normalised" in report
    assert "heat/hot water: HEAT/HOT WATER 1, Heat/Hot Water 1" in report
    assert "absent: noise - residential" in report
    assert "Types in other: 1" in report
    assert "Coverage (requests not in other): 66.67%" in report


# CLI


def test_main_prints_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sample = tmp_path / "sample.jsonl"
    sample.write_text(
        "".join(jsonl("HEAT/HOT WATER", "Snow or Ice", "Noise", "Consumer Complaint")),
        encoding="utf-8",
    )
    assert main([str(sample), "--top", "2"]) == 0  # the reviewed mapping file
    out = capsys.readouterr().out
    assert "Rows: 4; missing complaint_type: 0" in out
    assert "Types in other: 1" in out
    assert "Coverage (requests not in other): 75.00%" in out
    ranked = [line for line in out.splitlines() if line.lstrip()[:1].isdigit() and "%" in line]
    assert len(ranked) == 2


def test_main_missing_file(tmp_path: Path) -> None:
    assert main([str(tmp_path / "missing.jsonl")]) == 1


def test_main_rejects_top_zero(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path / "sample.jsonl"), "--top", "0"])
    assert exc.value.code == 2
