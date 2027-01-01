"""Join fish, fuel and offshore weather by the assumed Ministry reporting calendar."""

from calendar import monthrange
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "data" / "processed"
COLOMBO = ZoneInfo("Asia/Colombo")
DAY = timedelta(days=1)
FIRST_MONTH = date(2025, 1, 1)
LAST_MONTH = date(2026, 12, 1)
REGIONS = ("western", "southern", "eastern")
WEATHER_DAYS = 7
NOMINAL_WEATHER_LAG_DAYS = 5  # Phase 3 schedule, used to locate expected date slots.
MISSING_NUMBERS = {
    "", "-", "–", "—", "na", "n/a", "n.a.", "null", "#n/a", "#div/0!",
    "#value!", "#ref!", "#num!", "#null!", "#name?", "#spill!", "#calc!",
}
FISH = "fish_wholesale_prices.csv"
FUEL = "fuel_prices.csv"
WEATHER = "weather_daily.csv"
FISH_PROVENANCE = {
    "source_item_number": "source_item_number",
    "fish_name_original": "fish_name_original",
    "fish_name_sinhala_original": "fish_name_sinhala_original",
    "source_url": "fish_source_url",
    "raw_path": "fish_raw_path",
    "source_location": "fish_source_location",
    "source_period_label": "fish_source_period_label",
    "publication_date": "fish_publication_date",
    "publication_label": "fish_publication_label",
    "source_price_value": "fish_source_price_value",
    "price_status": "fish_source_price_status",
}
REQUIRED_COLUMNS = {
    FISH: {"reporting_period", "reporting_year", "reporting_month", "reporting_week_of_month",
           "wholesale_price_lkr_per_kg", *FISH_PROVENANCE},
    FUEL: {"effective_date", "diesel_price", "kerosene_price", "source_url", "source_record_ids",
           "effective_date_source_url"},
    WEATHER: {"date", "region", "average_wave_height_m", "average_wind_speed_kmh", "is_complete",
              "valid_wave_observation_count", "valid_wind_observation_count", "hourly_record_count",
              "nominal_available_after_utc"},
}
FIELDS = (
    "reporting_period", "year", "month", "week_of_month", "fish_type", "current_price",
    "diesel_price", "kerosene_price", "average_wave_height", "average_wind_speed",
    *FISH_PROVENANCE.values(), "fish_publication_status", "period_start_date", "period_end_date",
    "forecast_cutoff_local", "previous_reporting_period", "previous_period_status",
    "next_reporting_period", "next_period_status", "fuel_effective_date", "fuel_source_url",
    "fuel_source_record_ids", "fuel_effective_date_source_url", "weather_window_start_date",
    "weather_window_end_date", "weather_status", "weather_eligible_complete_day_count",
    "weather_latest_nominal_available_utc",
)


def local_midnight(day):
    return datetime.combine(day, time.min, COLOMBO)


def period_label(day):
    return f"{day:%Y-%m}-W{min(4, (day.day - 1) // 7 + 1)}"


@dataclass(frozen=True)
class ReportingPeriod:
    start: date
    end: date

    @property
    def label(self):
        return period_label(self.start)

    @property
    def cutoff(self):
        return local_midnight(self.end + DAY) - timedelta(microseconds=1)


def reporting_calendar(first_month=FIRST_MONTH, last_month=LAST_MONTH):
    month = first_month
    while month <= last_month:
        last_day = monthrange(month.year, month.month)[1]
        for start, end in ((1, 7), (8, 14), (15, 21), (22, last_day)):
            period = ReportingPeriod(month.replace(day=start), month.replace(day=end))
            yield period
        month = period.end + DAY


def calendar_metadata(calendar, recorded_periods):
    def status(label):
        if label not in calendar:
            return "outside_study"
        return "observed" if label in recorded_periods else "missing"

    result = {}
    for label, period in calendar.items():
        previous, following = period_label(period.start - DAY), period_label(period.end + DAY)
        result[label] = {
            "period_start_date": period.start.isoformat(),
            "period_end_date": period.end.isoformat(),
            "forecast_cutoff_local": period.cutoff.isoformat(),
            "previous_reporting_period": previous,
            "previous_period_status": status(previous),
            "next_reporting_period": following,
            "next_period_status": status(following),
        }
    return result


def read_csv(filename):
    with (PROCESSED / filename).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = REQUIRED_COLUMNS[filename] - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{filename} is missing columns: {', '.join(sorted(missing))}")
        rows = list(reader)
    if not rows:
        raise ValueError(f"{filename} contains no records")
    return rows


def require_unique(keys, label):
    duplicates = sum(count - 1 for count in Counter(keys).values())
    if duplicates:
        raise ValueError(f"{label} contains {duplicates} duplicate records")
    return duplicates


def decimal_value(text, *, zero_is_missing=False):
    text = (text or "").strip()
    if text.casefold() in MISSING_NUMBERS:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"Invalid numeric value {text!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"Invalid numeric value {text!r}")
    return None if zero_is_missing and value == 0 else value


def normalize_fish_name(original):
    name = " ".join(original.casefold().split())
    name = re.sub(r"\s*/\s*", "/", name)
    name = re.sub(r"\s*\(\s*", " (", name)
    return re.sub(r"\s+\)", ")", name).strip()


def publication_status(publication_date, cutoff):
    if not publication_date:
        return "unknown"
    return "late" if date.fromisoformat(publication_date) > cutoff.astimezone(COLOMBO).date() else "on_or_before_cutoff"


def clean_fish(rows, calendar):
    records = []
    for row in rows:
        label = row["reporting_period"]
        period = calendar.get(label)
        year, month, week = (int(row[field]) for field in (
            "reporting_year", "reporting_month", "reporting_week_of_month",
        ))
        if not period or (year, month, week) != (period.start.year, period.start.month, (period.start.day - 1) // 7 + 1):
            raise ValueError(f"Inconsistent or out-of-window reporting period: {label}")
        item = int(row["source_item_number"])
        fish_type = normalize_fish_name(row["fish_name_original"])
        if item < 1 or not fish_type:
            raise ValueError(f"Missing or invalid fish identity in {label}, item {item}")
        record = {name: row[source] for source, name in FISH_PROVENANCE.items()}
        record.update(
            reporting_period=label, year=year, month=month, week_of_month=week,
            source_item_number=item, fish_type=fish_type,
            current_price=decimal_value(row["wholesale_price_lkr_per_kg"], zero_is_missing=True),
            fish_publication_status=publication_status(row["publication_date"], period.cutoff),
        )
        records.append(record)
    return sorted(records, key=lambda row: (row["reporting_period"], row["source_item_number"]))


def match_fuel(cutoffs, rows):
    revisions = []
    for row in rows:
        day = date.fromisoformat(row["effective_date"])
        revisions.append({
            "effective_at": local_midnight(day).astimezone(UTC),
            "fuel_effective_date": day.isoformat(),
            "diesel_price": decimal_value(row["diesel_price"], zero_is_missing=True),
            "kerosene_price": decimal_value(row["kerosene_price"], zero_is_missing=True),
            "fuel_source_url": row["source_url"],
            "fuel_source_record_ids": row["source_record_ids"],
            "fuel_effective_date_source_url": row["effective_date_source_url"],
        })
    left = pd.DataFrame({
        "reporting_period": list(cutoffs),
        "cutoff_at": [cutoff.astimezone(UTC) for cutoff in cutoffs.values()],
    }).sort_values("cutoff_at")
    right = pd.DataFrame(revisions).sort_values("effective_at")
    matches = pd.merge_asof(
        left, right, left_on="cutoff_at", right_on="effective_at",
        direction="backward", allow_exact_matches=True,
    ).drop(columns=["cutoff_at", "effective_at"]).set_index("reporting_period")
    return {label: {key: None if pd.isna(value) else value for key, value in row.items()}
            for label, row in matches.to_dict(orient="index").items()}


def index_weather(rows):
    weather = {}
    for row in rows:
        day, region = date.fromisoformat(row["date"]), row["region"]
        if region not in REGIONS:
            raise ValueError(f"Unknown weather region: {region}")
        available = datetime.fromisoformat(row["nominal_available_after_utc"])
        if available.utcoffset() != timedelta(0) or available < local_midnight(day + DAY):
            raise ValueError(f"Invalid nominal UTC weather availability for {day}, {region}")
        wave = decimal_value(row["average_wave_height_m"])
        wind = decimal_value(row["average_wind_speed_kmh"])
        counts = [int(row[field]) for field in (
            "valid_wave_observation_count", "valid_wind_observation_count", "hourly_record_count",
        )]
        if not (0 <= max(counts[:2]) <= counts[2] <= 24 and min(counts) >= 0):
            raise ValueError(f"Invalid weather observation counts for {day}, {region}")
        complete = row["is_complete"].casefold()
        if complete not in {"true", "false"}:
            raise ValueError(f"Invalid weather completeness flag for {day}, {region}")
        weather[day, region] = {
            "available": available, "wave": wave, "wind": wind,
            "complete": complete == "true" and counts == [24, 24, 24] and wave is not None and wind is not None,
        }
    return weather


def weather_window(cutoff, weather):
    # Locate the expected date slots even if the source has no row for one of them.
    # Eligibility below compares the recorded Phase 3 marker directly to the cutoff.
    last = cutoff.astimezone(COLOMBO).date() - timedelta(days=1 + NOMINAL_WEATHER_LAG_DAYS)
    first = last - timedelta(days=WEATHER_DAYS - 1)
    daily_values, unavailable, used = [], [], []
    for offset in range(WEATHER_DAYS):
        day = first + offset * DAY
        readings = [weather.get((day, region)) for region in REGIONS]
        problems = {}
        for region, reading in zip(REGIONS, readings, strict=True):
            if reading is None:
                problems[region] = "missing_region_day"
            elif not reading["complete"]:
                problems[region] = "incomplete_region_day"
            elif reading["available"] > cutoff:
                problems[region] = "not_available_by_cutoff"
        if problems:
            unavailable.append({"date": day.isoformat(), "regions": problems})
        else:
            daily_values.append(tuple(sum(reading[field] for reading in readings) / len(REGIONS) for field in ("wave", "wind")))
            used.extend((day, region, reading["available"]) for region, reading in zip(REGIONS, readings, strict=True))

    summary = {
        "weather_window_start_date": first.isoformat(), "weather_window_end_date": last.isoformat(),
        "weather_status": "incomplete" if unavailable else "complete",
        "weather_eligible_complete_day_count": len(daily_values),
        "weather_latest_nominal_available_utc": None,
        "average_wave_height": None, "average_wind_speed": None,
    }
    if unavailable:
        return summary, unavailable, []
    for field, values in zip(("average_wave_height", "average_wind_speed"), zip(*daily_values), strict=True):
        summary[field] = (sum(values) / WEATHER_DAYS).quantize(Decimal("0.000001"))
    summary["weather_latest_nominal_available_utc"] = max(available for _, _, available in used).isoformat()
    return summary, unavailable, used


def name_audit(fish):
    counts = Counter(row["fish_name_original"] for row in fish)
    labels = defaultdict(set)
    for row in fish:
        labels[row["source_item_number"]].add(row["fish_name_original"])
    return {
        "normalization": "Case and spacing only. Slash and parenthesis spacing are standardized.",
        "source_labels": [
            {"original": original, "fish_type": normalize_fish_name(original), "record_count": count}
            for original, count in sorted(counts.items())
        ],
        "items_with_multiple_source_labels": [
            {"source_item_number": item, "originals": sorted(names),
             "normalized_types": sorted({normalize_fish_name(name) for name in names})}
            for item, names in sorted(labels.items()) if len(names) > 1
        ],
        "decisions": [
            "Keep Seer (L) and Seer (Ni-L) distinct. The shared item number and Sinhala label do not establish grade equivalence.",
            "Keep Squids /Cuttle fish and Squids /Cuttle fish(Peeli) distinct. The reports do not establish what the unqualified label includes.",
            "Merge the spacing-only Threadfin Bream variants. Preserve sizes, grades and the original labels for audit.",
        ],
    }


def publication_audit(fish):
    reports = {}
    for row in fish:
        key = (row["reporting_period"], row["fish_source_url"])
        report = {
            "reporting_period": row["reporting_period"],
            "source_url": row["fish_source_url"],
            "date": row["fish_publication_date"], "label": row["fish_publication_label"],
            "status": row["fish_publication_status"],
        }
        if reports.setdefault(key, report) != report:
            raise ValueError(f"Inconsistent publication metadata in {key[0]}")
    return {
        "report_counts_by_status": dict(Counter(report["status"] for report in reports.values())),
        "fish_rows_by_status": dict(Counter(row["fish_publication_status"] for row in fish)),
        "unknown_reports": [report for report in reports.values() if report["status"] == "unknown"],
        "late_reports": [report for report in reports.values() if report["status"] == "late"],
    }


def numeric_summary(records):
    summary = {}
    for field in (
        "year", "month", "week_of_month", "current_price", "diesel_price", "kerosene_price",
        "average_wave_height", "average_wind_speed", "source_item_number", "weather_eligible_complete_day_count",
    ):
        values = [row[field] for row in records if row[field] is not None]
        summary[field] = {
            "minimum": float(min(values)) if values else None,
            "maximum": float(max(values)) if values else None,
            "mean": round(float(sum(values) / len(values)), 6) if values else None,
        }
    return summary


def prepare(fish_rows, fuel_rows, weather_rows):
    calendar = {period.label: period for period in reporting_calendar()}
    fish = clean_fish(fish_rows, calendar)
    duplicates = {
        "fish_input": require_unique(((row["reporting_period"], row["source_item_number"]) for row in fish), "Fish items"),
        "fuel_input": require_unique((date.fromisoformat(row["effective_date"]) for row in fuel_rows), "Fuel dates"),
        "weather_input": require_unique(((date.fromisoformat(row["date"]), row["region"]) for row in weather_rows), "Weather region days"),
    }
    counts = Counter(row["reporting_period"] for row in fish)
    calendar_audit = calendar_metadata(calendar, counts)
    cutoffs = {label: period.cutoff for label, period in calendar.items() if label in counts}
    fuels = match_fuel(cutoffs, fuel_rows)
    weather = index_weather(weather_rows)
    windows, weather_usage, incomplete_windows = {}, {}, {}
    for label, cutoff in cutoffs.items():
        windows[label], unavailable, weather_usage[label] = weather_window(cutoff, weather)
        if unavailable:
            incomplete_windows[label] = unavailable
    output = []
    for row in fish:
        label = row["reporting_period"]
        output.append(row | calendar_audit[label] | fuels[label] | windows[label])
    duplicates["integrated"] = require_unique(
        ((row["reporting_period"], row["source_item_number"]) for row in output), "Integrated fish items",
    )
    if len(output) != len(fish):
        raise ValueError("The integration changed the number of fish rows")

    leakage = {
        "fuel_matches_after_cutoff": sum(
            local_midnight(date.fromisoformat(row["fuel_effective_date"])) > cutoffs[label]
            for label, row in fuels.items() if row["fuel_effective_date"]
        ),
        "weather_region_days_available_after_cutoff": sum(
            available > cutoffs[label] for label, readings in weather_usage.items() for _, _, available in readings
        ),
        "weather_region_days_ending_after_cutoff": sum(
            local_midnight(day + DAY) > cutoffs[label] for label, readings in weather_usage.items() for day, _, _ in readings
        ),
    }
    if any(leakage.values()):
        raise ValueError(f"A match exceeded its forecast cutoff: {leakage}")

    unmatched_fuel = [label for label, match in fuels.items() if match["diesel_price"] is None or match["kerosene_price"] is None]
    used_weather = {(day, region) for readings in weather_usage.values() for day, region, _ in readings}
    used_weather_dates = sorted({day.isoformat() for day, _ in used_weather})
    used_fuel_dates = {row["fuel_effective_date"] for row in fuels.values() if row["fuel_effective_date"]}
    return output, {
        "original_record_counts": {FISH: len(fish_rows), FUEL: len(fuel_rows), WEATHER: len(weather_rows)},
        "integrated_record_count": len(output),
        "unique_fish_types": len({row["fish_type"] for row in fish}),
        "missing_values_by_column": {key: sum(row[key] is None or row[key] == "" for row in output) for key in FIELDS},
        "missing_fish_price_status_counts": dict(Counter(
            row["fish_source_price_status"] for row in fish if row["current_price"] is None
        )),
        "duplicate_records": duplicates,
        "missing_reporting_periods": [label for label in calendar if label not in counts],
        "reporting_calendar": [
            {"reporting_period": label, "status": "observed" if label in counts else "missing",
             "fish_record_count": counts[label], **metadata}
            for label, metadata in calendar_audit.items()
        ],
        "fish_name_normalization": name_audit(fish),
        "fish_publication_availability": publication_audit(fish),
        "unmatched_fuel": {
            "periods_missing_either_price": unmatched_fuel,
            "fish_rows_missing_either_price": sum(counts[label] for label in unmatched_fuel),
            "unused_source_rows": len(fuel_rows) - len(used_fuel_dates),
        },
        "unmatched_weather": {
            "incomplete_windows": incomplete_windows,
            "fish_rows_missing_weather": sum(counts[label] for label in incomplete_windows),
            "unused_source_region_days": len(weather) - len(used_weather),
        },
        "weather_observation_dates_used": {
            "earliest": used_weather_dates[0] if used_weather_dates else None,
            "latest": used_weather_dates[-1] if used_weather_dates else None,
            "ranges_by_reporting_period": [
                {"reporting_period": label, "first_date": result["weather_window_start_date"],
                 "last_date": result["weather_window_end_date"],
                 "latest_nominal_available_utc": result["weather_latest_nominal_available_utc"]}
                for label, result in windows.items() if result["weather_status"] == "complete"
            ],
        },
        "numeric_summary": numeric_summary(output),
        "leakage_checks": leakage | {"verified_real_time_backtest": False},
        "unresolved_data_quality_issues": [
            {"reporting_period": label,
             "detail": ("The Phase 1 archive link serves the October week 4 bulletin."
                        if label == "2026-09-W4" else "No validated Ministry report is present in the input.")}
            for label in calendar if label not in counts
        ],
        "limitations": [
            "The Ministry report content reviewed labels ordinal weeks without exact day boundaries. "
            "The study approximates weeks as 1–7, 8–14, 15–21, and 22 through month-end in Asia/Colombo.",
            "The cutoff is the last instant before the next study period. The scenario assumes a market participant supplies "
            "current and historical fish prices at that point. Archive publication dates alone do not verify this availability.",
            "CPC effective dates are treated as local midnight. The most recent dated row is used, including published unchanged snapshots.",
            "Phase 3 nominal publication times already include five days. The schedule supplies the expected seven date slots, "
            "and each saved timestamp is compared directly to the cutoff. The historical release times and data vintages remain unverified.",
            "The three equally weighted offshore points are geographical proxies. Their connection to fish supply origins is unverified.",
        ],
    }


def write_atomic(path, writer):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", newline="", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            writer(stream)
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def main():
    try:
        output, quality = prepare(read_csv(FISH), read_csv(FUEL), read_csv(WEATHER))
        quality["input_sha256"] = {name: sha256((PROCESSED / name).read_bytes()).hexdigest() for name in REQUIRED_COLUMNS}

        def save_rows(stream):
            writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(output)

        write_atomic(PROCESSED / "weekly_integrated.csv", save_rows)
        write_atomic(PROCESSED / "integration_quality.json", lambda stream: stream.write(
            json.dumps(quality, ensure_ascii=False, indent=2) + "\n"
        ))
    except (OSError, TypeError, ValueError, KeyError) as error:
        print(f"Integration failed: {error}", file=sys.stderr)
        return 1
    print(f"Integrated {len(output):,} fish rows across {len({row['reporting_period'] for row in output})} reporting periods.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
