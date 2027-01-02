"""Partition fish-price rows by their target reporting periods."""

import csv
from hashlib import sha256
from io import StringIO
import json
import sys

if __package__:
    from . import feature_engineering as features
    from . import prepare_weekly_data as weekly
else:
    import feature_engineering as features
    import prepare_weekly_data as weekly


SOURCE = weekly.PROCESSED / features.MODELLING_FILE
SPLIT_DIR = weekly.ROOT / "data" / "splits"
# These are target periods. The forecast behind the first target in a split may
# have been made during the preceding reporting period.
BOUNDS = {
    "train": ("2025-02-W1", "2026-04-W4"),
    "validation": ("2026-05-W1", "2026-07-W4"),
    "test": ("2026-08-W1", "2026-12-W1"),
}
EXPECTED_COUNTS = {"train": 1781, "validation": 369, "test": 354}


def split_rows(rows):
    study, schedule = features.reporting_schedule()
    position = {label: index for index, label in enumerate(schedule)}
    owner = {}
    for name, (start, end) in BOUNDS.items():
        for period in schedule[position[start]:position[end] + 1]:
            if period in owner:
                raise ValueError(f"Target period is assigned to multiple partitions: {period}")
            owner[period] = name

    duplicate_target_keys = weekly.require_unique(
        ((row["fish_type"], row["target_reporting_period"]) for row in rows), "Fish and target-period keys",
    )
    duplicate_forecast_keys = weekly.require_unique(
        ((row["fish_type"], row["reporting_period"]) for row in rows), "Fish and forecast-period keys",
    )
    partitions = {name: [] for name in BOUNDS}
    for row in rows:
        target, forecast = row["target_reporting_period"], row["reporting_period"]
        if target not in owner:
            raise ValueError(f"Target period is outside the configured split ranges: {target}")
        if (
            forecast not in study
            or position[target] != position[forecast] + 1
            or row["forecast_cutoff_local"] != study[forecast].cutoff.isoformat()
        ):
            raise ValueError(f"Target or cutoff disagrees with the study calendar for {forecast} / {target}")
        if not row["fish_type"].strip():
            raise ValueError(f"Missing fish type for target period {target}")
        partitions[owner[target]].append(row)

    for name, part in partitions.items():
        if not part:
            raise ValueError(f"No rows in {name} partition")
        part.sort(key=lambda row: (position[row["target_reporting_period"]], row["fish_type"]))
    return partitions, {
        "duplicate_fish_target_period_keys": duplicate_target_keys,
        "duplicate_fish_forecast_period_keys": duplicate_forecast_keys,
    }


def split_quality(rows, partitions, duplicate_counts, checksum):
    periods = {name: sorted({row["target_reporting_period"] for row in part}) for name, part in partitions.items()}
    types = {name: {row["fish_type"] for row in part} for name, part in partitions.items()}
    train_periods, validation_periods, test_periods = (periods[name] for name in BOUNDS)
    all_used = set().union(*periods.values())
    overlap_count = sum(map(len, periods.values())) - len(all_used)
    if overlap_count or not (train_periods[-1] < validation_periods[0] <= validation_periods[-1] < test_periods[0]):
        raise ValueError("Target-period partitions overlap or are out of order")
    if sum(map(len, partitions.values())) != len(rows):
        raise ValueError("The splits do not preserve the number of source rows")

    calendar = [period.label for period in weekly.reporting_calendar()]
    summary = {}
    for name, part in partitions.items():
        start, end = BOUNDS[name]
        observed = periods[name]
        summary[name] = {
            "records": len(part),
            "expected_records": EXPECTED_COUNTS[name],
            "matches_expected_records": len(part) == EXPECTED_COUNTS[name],
            "requested_target_period_range": [start, end],
            "observed_target_period_range": [observed[0], observed[-1]],
            "distinct_target_periods": len(observed),
            "target_periods_without_complete_cases": [
                label for label in calendar if start <= label <= end and label not in observed
            ],
            "distinct_fish_types": len(types[name]),
            "fish_types_absent_from_training": sorted(types[name] - types["train"]),
            "training_fish_types_absent_from_partition": sorted(types["train"] - types[name]),
        }
    return {
        "source": SOURCE.name,
        "source_sha256": checksum,
        "source_records": len(rows),
        "source_columns": len(features.MODELLING_FIELDS),
        "source_distinct_fish_types": len(set().union(*types.values())),
        "source_distinct_target_periods": len(all_used),
        "split_key": "target_reporting_period",
        "sort_order": ["target_reporting_period", "fish_type"],
        "model_input_features": features.FEATURES,
        "target": features.TARGET,
        "non_model_audit_columns": features.MODELLING_METADATA,
        "target_period_overlap_count": overlap_count,
        "row_counts_match_expected": all(entry["matches_expected_records"] for entry in summary.values()),
        "partitions": summary,
        **duplicate_counts,
    }


def main():
    try:
        content = SOURCE.read_bytes()
        reader = csv.DictReader(StringIO(content.decode("utf-8-sig"), newline=""))
        if tuple(reader.fieldnames or ()) != features.MODELLING_FIELDS:
            raise ValueError("Input columns differ from the Phase 5 modelling schema")
        rows = list(reader)
        partitions, duplicates = split_rows(rows)
        quality = split_quality(rows, partitions, duplicates, sha256(content).hexdigest())
        SPLIT_DIR.mkdir(parents=True, exist_ok=True)
        for name, part in partitions.items():
            features.write_csv(SPLIT_DIR / f"{name}.csv", features.MODELLING_FIELDS, part)
        weekly.write_atomic(SPLIT_DIR / "split_quality.json", lambda stream: stream.write(
            json.dumps(quality, ensure_ascii=False, indent=2) + "\n"
        ))
    except (OSError, TypeError, ValueError, KeyError) as error:
        print(f"Dataset split failed: {error}", file=sys.stderr)
        return 1
    for name, part in partitions.items():
        print(f"{name}: {len(part):,} rows")
    if not quality["row_counts_match_expected"]:
        print("Current counts differ from the Phase 6 reference counts. See split_quality.json.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
