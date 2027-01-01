"""Build price history features and next-period targets from the Phase 4 dataset."""

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
import sys

if __package__:
    from . import prepare_weekly_data as weekly
else:
    import prepare_weekly_data as weekly


INPUT_FILE = weekly.PROCESSED / "weekly_integrated.csv"
ALL_FILE = "fish_features_all.csv"
MODELLING_FILE = "fish_prediction_dataset.csv"
QUALITY_FILE = "feature_engineering_quality.json"
FEATURES = (
    "fish_type", "month", "week_of_month", "current_price", "previous_week_price", "rolling_mean_4",
    "diesel_price", "kerosene_price", "average_wave_height", "average_wind_speed",
)
TARGET = "next_week_wholesale_price"
MODELLING_METADATA = ("year", "reporting_period", "target_reporting_period", "forecast_cutoff_local")
MODELLING_FIELDS = (*FEATURES, TARGET, *MODELLING_METADATA)
ENGINEERED_FIELDS = (
    "previous_week_price", "rolling_mean_4", TARGET, "target_reporting_period",
    "previous_price_status", "rolling_start_reporting_period", "rolling_missing_inputs",
    "target_price_status", "missing_required_fields", "exclusion_reasons", "eligible_for_modelling",
)
PASSTHROUGH_NUMBERS = ("current_price", "diesel_price", "kerosene_price", "average_wave_height", "average_wind_speed")


@dataclass(frozen=True)
class PriceReference:
    fish_type: str
    period: str
    price: Decimal | None
    status: str


def reporting_schedule():
    study = {period.label: period for period in weekly.reporting_calendar()}
    # Padding identifies warm-up slots and the next label at the study boundaries.
    previous_month = (weekly.FIRST_MONTH - weekly.DAY).replace(day=1)
    next_month = next(reversed(study.values())).end + weekly.DAY
    slots = [period.label for period in weekly.reporting_calendar(previous_month, next_month)]
    return study, slots


def lookup_price(fish_type, period, prices, study, observed_periods):
    reference = prices.get((fish_type, period))
    if reference is not None:
        return reference
    if period not in study:
        status = "outside_study"
    elif period not in observed_periods:
        status = "missing_reporting_period"
    else:
        status = "fish_type_absent"
    return PriceReference(fish_type, period, None, status)


def engineer_prices(rows, study, slots):
    positions = {label: index for index, label in enumerate(slots)}
    observed_periods = {row["reporting_period"] for row in rows}
    prices = {}
    for row in rows:
        fish_type, period = row["fish_type"], row["reporting_period"]
        price = weekly.decimal_value(row["current_price"], zero_is_missing=True)
        status = "missing_price" if price is None else "available"
        prices[fish_type, period] = PriceReference(fish_type, period, price, status)

    output = []
    checks = Counter({
        "cross_fish_type_price_references": 0,
        "future_price_references_in_features": 0,
        "nonconsecutive_previous_price_references": 0,
        "nonconsecutive_or_incomplete_rolling_means": 0,
        "targets_outside_next_scheduled_period": 0,
        "price_references_bridging_missing_periods": 0,
    })
    for row in sorted(rows, key=lambda item: (item["fish_type"], positions[item["reporting_period"]])):
        fish_type, period = row["fish_type"], row["reporting_period"]
        position = positions[period]
        history_labels = slots[position - 3:position + 1]
        history = [lookup_price(fish_type, label, prices, study, observed_periods) for label in history_labels]
        previous = history[-2]
        next_period = slots[position + 1]
        target = lookup_price(fish_type, next_period, prices, study, observed_periods)
        missing_history = [reference for reference in history if reference.price is None]
        rolling = None if missing_history else sum(reference.price for reference in history) / 4

        inherited = {
            field: row[field] if weekly.decimal_value(
                row[field], zero_is_missing=field in {"current_price", "diesel_price", "kerosene_price"},
            ) is not None else None
            for field in PASSTHROUGH_NUMBERS
        }
        result = row | inherited | {
            "previous_week_price": previous.price,
            "rolling_mean_4": rolling,
            TARGET: target.price,
            "target_reporting_period": next_period,
            "previous_price_status": previous.status,
            "rolling_start_reporting_period": history_labels[0],
            "rolling_missing_inputs": "|".join(f"{reference.period}={reference.status}" for reference in missing_history),
            "target_price_status": target.status,
        }
        missing_fields = [field for field in (*FEATURES, TARGET) if result[field] is None or result[field] == ""]
        history_statuses = {
            "previous_week_price": [previous.status],
            "rolling_mean_4": sorted({reference.status for reference in missing_history}),
            TARGET: [target.status],
        }
        reasons = [
            f"{field}:{status}"
            for field in missing_fields
            for status in history_statuses.get(field, ["missing_phase4_value"])
        ]
        result.update(
            missing_required_fields="|".join(missing_fields),
            exclusion_reasons="|".join(reasons),
            eligible_for_modelling="false" if missing_fields else "true",
        )
        output.append(result)

        used = [reference for reference in (*history, target) if reference.price is not None]
        checks["cross_fish_type_price_references"] += sum(reference.fish_type != fish_type for reference in used)
        checks["future_price_references_in_features"] += sum(
            positions[reference.period] > position for reference in history if reference.price is not None
        )
        checks["nonconsecutive_previous_price_references"] += positions[previous.period] != position - 1
        checks["nonconsecutive_or_incomplete_rolling_means"] += rolling is not None and (
            bool(missing_history)
            or [positions[reference.period] for reference in history] != list(range(position - 3, position + 1))
        )
        checks["targets_outside_next_scheduled_period"] += positions[target.period] != position + 1
        checks["price_references_bridging_missing_periods"] += sum(reference.period not in observed_periods for reference in used)
    return output, checks


def validate_integrated_input(rows, study):
    observed = {row["reporting_period"] for row in rows}
    calendar = weekly.calendar_metadata(study, observed)
    items = defaultdict(set)
    for row in rows:
        label, fish_type = row["reporting_period"], row["fish_type"]
        period = study.get(label)
        if period is None:
            raise ValueError(f"Reporting period outside the Phase 4 calendar: {label}")
        if not fish_type or fish_type != weekly.normalize_fish_name(row["fish_name_original"]):
            raise ValueError(f"Unverified fish type in {label}: {fish_type!r}")
        if (
            (row["year"], row["month"], row["week_of_month"])
            != (str(period.start.year), str(period.start.month), label[-1])
            or any(row[key] != value for key, value in calendar[label].items())
        ):
            raise ValueError(f"Calendar metadata disagrees with Phase 4 definitions for {label}")
        item = int(row["source_item_number"])
        if item <= 0:
            raise ValueError(f"Invalid source item number for {fish_type} in {label}")
        items[fish_type].add(item)
    invalid = [fish_type for fish_type, numbers in items.items() if len(numbers) != 1]
    if invalid:
        raise ValueError("Fish types have more than one source item number: " + ", ".join(sorted(invalid)))
    return {
        "integrated_period_fish_type": weekly.require_unique(
            ((row["reporting_period"], row["fish_type"]) for row in rows), "Integrated period and fish type",
        ),
        "integrated_period_item": weekly.require_unique(
            ((row["reporting_period"], int(row["source_item_number"])) for row in rows), "Integrated period and source item",
        ),
    }


def check_fuel_and_weather(rows):
    checks = Counter({
        "fuel_effective_after_cutoff": 0,
        "fuel_values_without_an_effective_date": 0,
        "weather_available_after_cutoff": 0,
        "weather_observations_ending_after_cutoff": 0,
        "weather_values_without_a_complete_window": 0,
    })
    for row in rows:
        cutoff = datetime.fromisoformat(row["forecast_cutoff_local"])
        fuel_date = row["fuel_effective_date"]
        if fuel_date:
            checks["fuel_effective_after_cutoff"] += weekly.local_midnight(date.fromisoformat(fuel_date)) > cutoff
        elif row["diesel_price"] is not None or row["kerosene_price"] is not None:
            checks["fuel_values_without_an_effective_date"] += 1
        if row["average_wave_height"] is None and row["average_wind_speed"] is None:
            continue
        first, last = (date.fromisoformat(row[field]) for field in ("weather_window_start_date", "weather_window_end_date"))
        available = datetime.fromisoformat(row["weather_latest_nominal_available_utc"])
        if available.utcoffset() is None:
            raise ValueError("Integrated weather availability time must include a timezone")
        checks["weather_available_after_cutoff"] += available > cutoff
        checks["weather_observations_ending_after_cutoff"] += weekly.local_midnight(last + weekly.DAY) > cutoff
        checks["weather_values_without_a_complete_window"] += (
            row["weather_status"] != "complete"
            or int(row["weather_eligible_complete_day_count"]) != weekly.WEATHER_DAYS
            or (last - first).days != weekly.WEATHER_DAYS - 1
        )
    return checks


def missing_counts(rows, fields):
    return {field: sum(row[field] is None or row[field] == "" for row in rows) for field in fields}


def prepare(rows, input_fields):
    study, slots = reporting_schedule()
    duplicates = validate_integrated_input(rows, study)
    all_rows, checks = engineer_prices(rows, study, slots)
    checks.update(check_fuel_and_weather(all_rows))
    if any(checks.values()):
        raise ValueError(f"Temporal validation failed: {dict(checks)}")
    if len(all_rows) != len(rows):
        raise ValueError("Feature engineering changed the number of input fish rows")

    all_fields = (*input_fields, *ENGINEERED_FIELDS)
    final = [row for row in all_rows if row["eligible_for_modelling"] == "true"]
    excluded = [row for row in all_rows if row["eligible_for_modelling"] == "false"]
    targets = [row[TARGET] for row in final]
    duplicates["engineered_period_fish_type"] = weekly.require_unique(
        ((row["reporting_period"], row["fish_type"]) for row in all_rows), "Engineered period and fish type",
    )
    duplicates["modelling_period_fish_type"] = weekly.require_unique(
        ((row["reporting_period"], row["fish_type"]) for row in final), "Modelling period and fish type",
    )
    by_fish_before = Counter(row["fish_type"] for row in rows)
    by_fish_after = Counter(row["fish_type"] for row in final)
    by_field = Counter(field for row in excluded for field in row["missing_required_fields"].split("|"))
    by_reason = Counter(reason for row in excluded for reason in row["exclusion_reasons"].split("|"))
    combinations = Counter(row["missing_required_fields"] for row in excluded)
    observed_periods = {row["reporting_period"] for row in rows}
    modelling_periods = sorted({row["reporting_period"] for row in final})
    return all_rows, final, {
        "initial_record_count": len(rows),
        "engineered_record_count": len(all_rows),
        "modelling_record_count": len(final),
        "engineered_shape": [len(all_rows), len(all_fields)],
        "modelling_csv_shape": [len(final), len(MODELLING_FIELDS)],
        "model_input_shape": [len(final), len(FEATURES)],
        "model_input_features": FEATURES,
        "target": TARGET,
        "modelling_non_model_metadata": MODELLING_METADATA,
        "missing_values_per_engineered_column": missing_counts(all_rows, all_fields),
        "missing_values_per_modelling_column": missing_counts(final, MODELLING_FIELDS),
        "exclusions": {
            "records": len(excluded),
            "percentage": round(100 * len(excluded) / len(rows), 6),
            "records_with_multiple_missing_required_fields": sum(
                count for fields, count in combinations.items() if "|" in fields
            ),
            "overlapping_missing_required_field_counts": {
                field: by_field[field] for field in (*FEATURES, TARGET)
            },
            "overlapping_reason_counts": dict(sorted(by_reason.items())),
            "missing_field_combinations": [
                {"missing_fields": fields.split("|"), "records": count}
                for fields, count in sorted(combinations.items())
            ],
        },
        "records_per_fish_type": {
            fish_type: {"before": count, "after": by_fish_after[fish_type], "excluded": count - by_fish_after[fish_type]}
            for fish_type, count in sorted(by_fish_before.items())
        },
        "fish_types_with_no_complete_rows": sorted(by_fish_before.keys() - by_fish_after.keys()),
        "reporting_period_count_before": len(observed_periods),
        "reporting_period_count_in_modelling_data": len(modelling_periods),
        "modelling_reporting_periods": modelling_periods,
        "unobserved_scheduled_reporting_periods": [label for label in study if label not in observed_periods],
        "target_lkr_per_kg_complete_cases": {
            "minimum": float(min(targets)) if targets else None,
            "maximum": float(max(targets)) if targets else None,
            "mean": round(float(sum(targets) / len(targets)), 6) if targets else None,
        },
        "duplicate_record_counts": duplicates,
        "leakage_checks": dict(checks) | {"verified_real_time_backtest": False},
        "limitations": [
            "Source periods retain the Phase 4 calendar approximation. Week 4 runs from day 22 through month-end.",
            "The scenario assumes current and historical fish prices can be supplied at prediction time. "
            "Ministry publication dates are incomplete and many dated bulletins came after the assumed cutoff.",
            "The integration retains Phase 4 fuel matches and nominal weather availability timestamps. "
            "Weather timestamps already include the approximately five-day delay. Historical release times and vintages remain unverified.",
            "All rows remain in the engineered file. Complete-case selection applies the same requirements to every fish type.",
        ],
    }


def write_csv(path, fields, rows):
    def write(stream):
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    weekly.write_atomic(path, write)


def main():
    try:
        content = INPUT_FILE.read_bytes()
        reader = csv.DictReader(StringIO(content.decode("utf-8-sig"), newline=""))
        fields = tuple(reader.fieldnames or ())
        if set(weekly.FIELDS) - set(fields) or set(fields) & set(ENGINEERED_FIELDS):
            raise ValueError("The input must have the original Phase 4 integrated schema")
        rows = list(reader)
        if not rows:
            raise ValueError("The Phase 4 integrated CSV contains no records")
        all_rows, final, quality = prepare(rows, fields)
        quality["input_file"] = INPUT_FILE.name
        quality["input_sha256"] = sha256(content).hexdigest()
        write_csv(weekly.PROCESSED / ALL_FILE, (*fields, *ENGINEERED_FIELDS), all_rows)
        write_csv(weekly.PROCESSED / MODELLING_FILE, MODELLING_FIELDS, final)
        weekly.write_atomic(weekly.PROCESSED / QUALITY_FILE, lambda stream: stream.write(
            json.dumps(quality, ensure_ascii=False, indent=2) + "\n"
        ))
    except (OSError, TypeError, ValueError, KeyError) as error:
        print(f"Feature engineering failed: {error}", file=sys.stderr)
        return 1
    print(f"Engineered {len(all_rows):,} fish rows. {len(final):,} complete cases for modelling.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
