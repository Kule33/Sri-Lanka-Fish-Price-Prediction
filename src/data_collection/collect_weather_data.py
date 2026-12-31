"""Collect historical offshore wind speed and significant wave height from Open-Meteo."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
import json
from math import hypot, isfinite
from pathlib import Path
from statistics import fmean
import sys
from tempfile import NamedTemporaryFile
from time import sleep
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "weather"
PROCESSED = ROOT / "data" / "processed"
COLOMBO = ZoneInfo("Asia/Colombo")
START = date(2024, 12, 1)
END = date(2026, 12, 31)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
CHUNK_DAYS = 90
NOMINAL_PUBLICATION_LAG_DAYS = 5
LOCATIONS = {
    "western": (7.0, 79.5),
    "southern": (5.5, 80.0),
    "eastern": (8.5, 81.5),
}
HOURLY_FIELDS = (
    "timestamp_utc", "timestamp_local", "region", "latitude", "longitude",
    "wave_height_m", "wind_speed_kmh",
)
DAILY_FIELDS = (
    "date", "region", "average_wave_height_m", "average_wind_speed_kmh",
    "valid_wave_observation_count", "valid_wind_observation_count", "hourly_record_count",
    "is_complete", "nominal_available_after_utc",
)


@dataclass(frozen=True)
class Source:
    variable: str
    column: str
    model: str
    endpoint: str
    documentation: str
    unit: str
    grid_degrees: float


WAVE = Source(
    "wave_height", "wave_height_m", "era5_ocean",
    "https://marine-api.open-meteo.com/v1/marine",
    "https://open-meteo.com/en/docs/marine-weather-api", "m", 0.5,
)
WIND = Source(
    "wind_speed_10m", "wind_speed_kmh", "era5",
    "https://archive-api.open-meteo.com/v1/archive",
    "https://open-meteo.com/en/docs/historical-weather-api", "km/h", 0.25,
)
SOURCES = (WAVE, WIND)


def local_midnight(day):
    return datetime.combine(day, time.min, COLOMBO)


def utc_window():
    return local_midnight(START).astimezone(UTC), local_midnight(END + DAY).astimezone(UTC)


def utc_date_chunks():
    first, finish = utc_window()
    day = first.date()
    last_day = (finish - timedelta(microseconds=1)).date()
    while day <= last_day:
        end = min(day + timedelta(days=CHUNK_DAYS - 1), last_day)
        yield day, end
        day = end + DAY


def request_params(source, start, end):
    params = {
        "latitude": ",".join(str(pair[0]) for pair in LOCATIONS.values()),
        "longitude": ",".join(str(pair[1]) for pair in LOCATIONS.values()),
        "hourly": source.variable,
        "models": source.model,
        "cell_selection": "sea",
        "timezone": "GMT",
        "timeformat": "iso8601",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }
    if source == WIND:
        params["wind_speed_unit"] = "kmh"
    return params


def write_atomic(path, write, *, binary=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    options = {"mode": "wb"} if binary else {"mode": "w", "encoding": "utf-8", "newline": ""}
    with NamedTemporaryFile(dir=path.parent, delete=False, **options) as stream:
        temp_path = Path(stream.name)
        try:
            write(stream)
            stream.close()
            temp_path.replace(path)
        finally:
            stream.close()
            temp_path.unlink(missing_ok=True)


def write_json(path, data):
    write_atomic(path, lambda stream: stream.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n"))


def write_csv(path, fields, rows):
    def write(stream):
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    write_atomic(path, write)


def read_locations(content):
    payload = json.loads(content)
    if isinstance(payload, dict) and payload.get("error"):
        raise ValueError(f"Open-Meteo rejected the request: {payload.get('reason', 'unknown error')}")
    if not isinstance(payload, list) or len(payload) != len(LOCATIONS):
        raise ValueError(f"Expected one response for each of the {len(LOCATIONS)} locations")
    return payload


def get_chunk(session, source, start, end, *, offline, refresh):
    request = requests.Request("GET", source.endpoint, params=request_params(source, start, end))
    url = request.prepare().url
    request_id = sha256(url.encode("utf-8")).hexdigest()[:12]
    name = f"{source.model}_{start}_{end}_{request_id}"
    cache_index = RAW / f"{name}.meta.json"
    if cache_index.is_file() and not refresh:
        metadata = json.loads(cache_index.read_bytes())
        digest = metadata["sha256"]
        body_path = RAW / f"{name}_{digest[:16]}.json"
        content = body_path.read_bytes()
        if metadata["request_url"] != url or sha256(content).hexdigest() != digest:
            raise ValueError(f"Cached request or hash differs for {name}. Use --refresh to fetch a new snapshot")
        return read_locations(content), metadata
    if offline:
        raise ValueError(f"No cached response for {source.model}, {start} through {end}")

    sleep(1.5)
    with session.get(url, timeout=(10, 45)) as response:
        if response.status_code == 400:
            read_locations(response.content)
        response.raise_for_status()
        content = response.content
        payload = read_locations(content)
    digest = sha256(content).hexdigest()
    body_path = RAW / f"{name}_{digest[:16]}.json"
    metadata = {
        "model": source.model,
        "request_url": url,
        "start_utc_date": start.isoformat(),
        "end_utc_date": end.isoformat(),
        "retrieved_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "raw_file": body_path.relative_to(ROOT).as_posix(),
        "sha256": digest,
    }
    write_atomic(body_path, lambda stream: stream.write(content), binary=True)
    if cache_index.is_file():
        previous = json.loads(cache_index.read_bytes())
        previous_digest = previous["sha256"][:16]
        previous_index = RAW / f"{name}_{previous_digest}.meta.json"
        if not previous_index.exists():
            write_json(previous_index, previous)
    write_json(cache_index, metadata)
    print(f"Saved {source.model} from {start} through {end} UTC", flush=True)
    return payload, metadata


def parse_chunk(payload, source, start, end, metadata, series, checks, grid_centres):
    first_utc, finish_utc = utc_window()
    captured_at = datetime.fromisoformat(metadata["retrieved_at_utc"])
    seen_locations = set()
    for index, location in enumerate(payload):
        # The API omits location_id for the first point.
        location_id = location.get("location_id", 0) if index == 0 else location["location_id"]
        if type(location_id) is not int or not 0 <= location_id < len(LOCATIONS) or location_id in seen_locations:
            raise ValueError(f"Unexpected or repeated Open-Meteo location ID: {location_id}")
        seen_locations.add(location_id)
        region = tuple(LOCATIONS)[location_id]
        lat, lon = LOCATIONS[region]
        grid = (float(location["latitude"]), float(location["longitude"]))
        if not all(isfinite(value) for value in grid) or hypot(grid[0] - lat, grid[1] - lon) > 1.5 * source.grid_degrees:
            raise ValueError(f"{source.model} returned {grid} for {region}, far from the requested coordinates")
        previous_grid = grid_centres.setdefault(region, grid)
        if hypot(grid[0] - previous_grid[0], grid[1] - previous_grid[1]) > 0.0001:
            raise ValueError(f"{source.model} moved its grid centre for {region} from {previous_grid} to {grid}")
        if location["utc_offset_seconds"] != 0 or location["timezone"] not in {"GMT", "UTC"}:
            raise ValueError(f"{source.model} did not return UTC timestamps for {region}")
        units = location["hourly_units"]
        if units.get(source.variable) != source.unit or units.get("time") != "iso8601":
            raise ValueError(f"{source.model} returned unexpected units for {region}: {units}")

        hourly = location["hourly"]
        times, values = hourly["time"], hourly[source.variable]
        if len(times) != len(values):
            raise ValueError(f"{source.model} returned mismatched date and value arrays for {region}")
        observations = series[region]
        counts = checks[region]
        for label, raw_value in zip(times, values, strict=True):
            stamp = datetime.fromisoformat(label)
            if stamp.minute or stamp.second or stamp.microsecond or stamp.utcoffset() not in {None, timedelta(0)}:
                raise ValueError(f"{source.model} returned a non-hourly or non-UTC timestamp: {label}")
            stamp = stamp.replace(tzinfo=UTC)
            if not start <= stamp.date() <= end:
                raise ValueError(f"{source.model} returned {label} outside its requested UTC chunk")
            if not first_utc <= stamp < finish_utc:
                continue
            value = raw_value
            if value is None:
                counts["api_null_values"] += 1
            elif type(value) not in {int, float} or not isfinite(value) or value < 0:
                counts["invalid_measurements"] += 1
                value = None
            elif stamp >= captured_at:
                raise ValueError(f"{source.model} returned a numeric value after the retrieval time: {label}")
            if stamp in observations:
                counts["duplicate_source_timestamps"] += 1
                if observations[stamp] != value:
                    counts["conflicting_duplicate_values"] += 1
                    observations[stamp] = None
            else:
                observations[stamp] = value


def collect(session, *, offline, refresh):
    series = {source.column: {region: {} for region in LOCATIONS} for source in SOURCES}
    checks = {source.column: {region: Counter() for region in LOCATIONS} for source in SOURCES}
    grids = {source.column: {} for source in SOURCES}
    responses = []
    for start, end in utc_date_chunks():
        for source in SOURCES:
            payload, metadata = get_chunk(session, source, start, end, offline=offline, refresh=refresh)
            parse_chunk(payload, source, start, end, metadata, series[source.column], checks[source.column], grids[source.column])
            responses.append(metadata)
    return series, checks, grids, responses


def measurement_summary(values, expected_count, output_count, counts, grid):
    valid_times = sorted(stamp for stamp, value in values.items() if value is not None)
    valid = [values[stamp] for stamp in valid_times]
    return {
        "returned_grid_centre": grid,
        "unique_timestamps_returned_in_window": len(values),
        "valid_observations": len(valid),
        "missing_in_hourly_output": output_count - len(valid),
        "missing_vs_requested_window": expected_count - len(valid),
        "missing_timestamp_slots": expected_count - len(values),
        "api_null_values": counts["api_null_values"],
        "invalid_measurements": counts["invalid_measurements"],
        "duplicate_source_timestamps": counts["duplicate_source_timestamps"],
        "conflicting_duplicate_values": counts["conflicting_duplicate_values"],
        "first_valid_utc": valid_times[0].isoformat() if valid_times else None,
        "last_valid_utc": valid_times[-1].isoformat() if valid_times else None,
        "first_valid_local": valid_times[0].astimezone(COLOMBO).isoformat() if valid_times else None,
        "last_valid_local": valid_times[-1].astimezone(COLOMBO).isoformat() if valid_times else None,
        "minimum": min(valid) if valid else None,
        "maximum": max(valid) if valid else None,
        "mean": round(fmean(valid), 6) if valid else None,
    }


def build_outputs(series, checks, grids):
    requested_days = [START + timedelta(days=index) for index in range((END - START).days + 1)]
    first_utc, finish_utc = utc_window()
    expected_count = (finish_utc - first_utc) // HOUR
    hourly_rows, daily_rows, region_quality = [], [], {}
    for region, (lat, lon) in LOCATIONS.items():
        wave, wind = series[WAVE.column][region], series[WIND.column][region]
        stamps = sorted(wave.keys() | wind.keys())
        # The API can return a timestamp grid with nulls beyond both historical runs.
        # Keep those nulls in the raw cache and coverage audit rather than emitting observations.
        last_valid = max(
            (stamp for stamp in stamps if wave.get(stamp) is not None or wind.get(stamp) is not None),
            default=None,
        )
        if last_valid is None:
            raise ValueError(f"Open-Meteo returned no usable historical measurements for {region}")
        by_day = defaultdict(list)
        for stamp in stamps:
            if stamp > last_valid:
                break
            local = stamp.astimezone(COLOMBO)
            row = {
                "timestamp_utc": stamp.isoformat(), "timestamp_local": local.isoformat(),
                "region": region, "latitude": lat, "longitude": lon,
                "wave_height_m": wave.get(stamp), "wind_speed_kmh": wind.get(stamp),
            }
            by_day[local.date()].append(row)
            hourly_rows.append(row)

        complete_dates, incomplete = [], []
        for day, rows in by_day.items():
            waves = [row[WAVE.column] for row in rows if row[WAVE.column] is not None]
            winds = [row[WIND.column] for row in rows if row[WIND.column] is not None]
            day_hours = (local_midnight(day + DAY).astimezone(UTC) - local_midnight(day).astimezone(UTC)) // HOUR
            complete = len(rows) == len(waves) == len(winds) == day_hours
            marker = local_midnight(day + timedelta(days=1 + NOMINAL_PUBLICATION_LAG_DAYS)).astimezone(UTC)
            daily_rows.append({
                "date": day.isoformat(), "region": region,
                "average_wave_height_m": round(fmean(waves), 6) if waves else None,
                "average_wind_speed_kmh": round(fmean(winds), 6) if winds else None,
                "valid_wave_observation_count": len(waves), "valid_wind_observation_count": len(winds),
                "hourly_record_count": len(rows), "is_complete": str(complete).lower(),
                "nominal_available_after_utc": marker.isoformat(),
            })
            if complete:
                complete_dates.append(day.isoformat())
            else:
                incomplete.append({
                    "date": day.isoformat(), "expected_hour_count": day_hours, "hourly_record_count": len(rows),
                    "valid_wave_observation_count": len(waves), "valid_wind_observation_count": len(winds),
                })

        output_count = sum(len(rows) for rows in by_day.values())
        region_quality[region] = {
            "requested_coordinates": [lat, lon],
            "hourly_records": output_count,
            "daily_records": len(by_day),
            "expected_hourly_records_for_requested_window": expected_count,
            "expected_daily_records_for_requested_window": len(requested_days),
            "first_date_with_rows": min(by_day).isoformat(),
            "last_date_with_rows": max(by_day).isoformat(),
            "last_complete_date": complete_dates[-1] if complete_dates else None,
            "complete_days": len(complete_dates),
            "incomplete_days": incomplete,
            "requested_days_without_rows": [day.isoformat() for day in requested_days if day not in by_day],
            "trailing_timestamps_without_either_measurement": sum(stamp > last_valid for stamp in stamps),
            "wave_only_timestamp_count": len(wave.keys() - wind.keys()),
            "wind_only_timestamp_count": len(wind.keys() - wave.keys()),
            "output_duplicate_timestamps": output_count - len({
                row["timestamp_utc"] for rows in by_day.values() for row in rows
            }),
            **{
                source.column: measurement_summary(
                    series[source.column][region], expected_count, output_count,
                    checks[source.column][region], grids[source.column][region],
                )
                for source in SOURCES
            },
        }
    return hourly_rows, daily_rows, region_quality


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--offline", action="store_true", help="Rebuild only from cached original responses")
    cache.add_argument("--refresh", action="store_true", help="Fetch fresh historical snapshots even where a cache exists")
    args = parser.parse_args()

    try:
        with requests.Session() as session:
            session.headers["User-Agent"] = "CM4371-FishPriceResearch/1.0"
            retry = Retry(
                total=3, allowed_methods={"GET"}, status_forcelist=(408, 429, 500, 502, 503, 504),
                backoff_factor=1.5, backoff_jitter=0.25, respect_retry_after_header=True,
            )
            session.mount("https://", HTTPAdapter(max_retries=retry))
            series, checks, grids, responses = collect(session, offline=args.offline, refresh=args.refresh)
        hourly, daily, regions = build_outputs(series, checks, grids)
        first_utc, finish_utc = utc_window()
        quality = {
            "requested_local_start": START.isoformat(),
            "requested_local_end": END.isoformat(),
            "local_timezone": COLOMBO.key,
            "requested_utc_start_inclusive": first_utc.isoformat(),
            "requested_utc_end_exclusive": finish_utc.isoformat(),
            "nominal_publication_lag_days": NOMINAL_PUBLICATION_LAG_DAYS,
            "availability_note": "Daily nominal availability is the end of the local day plus five days. "
                                 "It is a planning estimate, not a historical publication timestamp or data vintage.",
            "locations_note": "The locations are offshore proxies and are not verified fish supply origins.",
            "sources": {source.column: {"model": source.model, "unit": source.unit, "url": source.documentation} for source in SOURCES},
            "attribution": {
                "service": "Open-Meteo",
                "data_provider": "ECMWF and Copernicus Climate Change Service (C3S), ERA5 and ERA5-Ocean",
                "dataset_doi": "https://doi.org/10.24381/cds.adbb2d47",
                "licence": "https://creativecommons.org/licenses/by/4.0/",
                "transformations": "Restricted to specified locations and dates, converted timestamps, and averaged valid hourly values by local date.",
            },
            "total_hourly_records": len(hourly),
            "total_daily_records": len(daily),
            "regions": regions,
            "raw_responses": responses,
        }
        write_csv(PROCESSED / "weather_hourly.csv", HOURLY_FIELDS, hourly)
        write_csv(PROCESSED / "weather_daily.csv", DAILY_FIELDS, daily)
        write_json(PROCESSED / "weather_data_quality.json", quality)
    except (OSError, requests.RequestException, TypeError, ValueError, KeyError) as error:
        print(f"Weather collection failed: {error}", file=sys.stderr)
        return 1

    print(f"Saved {len(hourly):,} hourly records and {len(daily):,} daily records.")
    issues = any(
        counts["invalid_measurements"] or counts["duplicate_source_timestamps"]
        for source_checks in checks.values() for counts in source_checks.values()
    )
    return int(issues)


if __name__ == "__main__":
    raise SystemExit(main())
