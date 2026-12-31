"""Collect CPC's historical Lanka Auto Diesel and Lanka Kerosene retail prices."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "fuel"
PROCESSED = ROOT / "data" / "processed"
START = date(2025, 1, 1)
END = date(2026, 12, 31)
ARCHIVE_PAGE = "https://www.ceypetco.gov.lk/marketing-sales/historical-prices"
LEGACY_PAGE = "https://ceypetco.gov.lk/historical-prices/"
RETAIL_PAGE = "https://www.ceypetco.gov.lk/marketing-sales"
API = "https://api.ceypetco.gov.lk"
ARCHIVE_FEED = API + "/api/admin/historical-prices/active"
RETAIL_FEED = API + "/api/admin/fuel-prices/active?limit=100"
ARCHIVE_FILE = "cpc_historical_prices.json"
RETAIL_FILE = "cpc_current_prices.json"
USER_AGENT = "CM4371-FishPriceResearch/1.0"

# Ceypetco's browser table prepends Date to this values array. Use the exact grades.
ARCHIVE_COLUMNS = ("LP 95", "LP 92", "LAD", "LSD", "LK", "LIK", "FUR. 800", "FUR 1500 (High)", "FUR 1500 (Low)")
PRODUCTS = {
    "diesel_price": ("LAD", "Lanka Auto Diesel"),
    "kerosene_price": ("LK", "Lanka Kerosene"),
}
FIELDS = (
    "effective_date", "diesel_price", "kerosene_price", "source_url", "archive_date",
    "revision_type", "source_record_ids", "effective_date_source_url",
)
MISSING_TOKENS = {"", "-", "–", "—", "n/a"}

# Reviewed notices. A price of None means the notice did not revise that grade.
# Midnight at the end of a named date is 00:00 on the next Sri Lankan calendar day.
DATE_CHECKS = {
    "2024-12-01": (
        "2024-12-01", "286", "188",
        "https://documents.gov.lk/view/extra-gazettes/2024/11/2412-37_E.pdf",
    ),
    "2025-01-01": (
        "2025-01-01", None, "183",
        "https://www.documents.gov.lk/view/extra-gazettes/2024/12/2417-21_E.pdf",
    ),
    "2025-04-30": (
        "2025-05-01", "274", "178",
        "https://documents.gov.lk/view/extra-gazettes/2025/4/2434-13_E.pdf",
    ),
    "2025-07-01": (
        "2025-07-01", "289", "185",
        "https://documents.gov.lk/view/extra-gazettes/2025/6/2443-15_E.pdf",
    ),
    "2025-09-01": (
        "2025-09-01", "283", None,
        "https://energymin.gov.lk/index.php/2025/09/23/fuel-price-to-be-effective-from-12-00-midnight-on-august-31st-2025/",
    ),
    "2025-10-01": (
        "2025-10-01", "277", "180",
        "https://energymin.gov.lk/index.php/2025/10/13/2456-12-en/",
    ),
    "2026-01-06": (
        "2026-01-06", "279", "182",
        "https://energymin.gov.lk/index.php/2026/01/06/fuel-price-05-01-2026/",
    ),
    "2026-02-01": (
        "2026-02-01", "277", None,
        "https://energymin.gov.lk/index.php/2026/02/17/fuel-price-to-be-effective-from-12-00-midnight-on-january-31st-2026/",
    ),
    "2026-03-10": (
        "2026-03-10", "303", "195",
        "https://documents.gov.lk/view/extra-gazettes/2026/3/2479-27_E.pdf",
    ),
    "2026-03-22": (
        "2026-03-22", "382", "255",
        "https://www.documents.gov.lk/view/egz/2026/3/2480-49_E.pdf",
    ),
    "2026-05-03": (
        "2026-05-03", "392", "265",
        "https://www.documents.gov.lk/view/egz/2026/5/2487-06_E.pdf",
    ),
    "2026-05-31": (
        "2026-05-31", "407", "285",
        "https://www.documents.gov.lk/view/egz/2026/6/2491-12_E.pdf",
    ),
    "2026-06-30": (
        "2026-06-30", "382", None,
        "https://energymin.gov.lk/index.php/2026/09/15/2495-03/",
    ),
    "2026-11-02": (
        "2026-11-02", "397", None,
        "https://documents.gov.lk/api/content-file-proxy?file=%2Fextra-gazette-content%2FG+48541+"
        "-+I+%28I%29+%28E%29+Ceylon+Petrolium+Cop.+Act%2C+No.28+of+1961_1795251352.pdf",
    ),
}
YEAR_END_CHECKS = {
    "2024-12-31": ("286", "188", "https://www.cbsl.gov.lk/sites/default/files/daily_economic_indicators_20241231_e.pdf"),
    "2025-12-31": ("277", "180", "https://www.cbsl.gov.lk/sites/default/files/daily_economic_indicators_20251231_e.pdf"),
}


def write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="wb", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_feed(content):
    payload = json.loads(content)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows or payload.get("success") is not True:
        raise ValueError("CPC returned an empty or invalid data feed")
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("CPC feed contains an unexpected record type")
    return rows


def fetch(session, url, *, robots_request=False):
    time.sleep(1.25)
    with session.get(url, timeout=(10, 35), allow_redirects=False) as response:
        if robots_request and response.status_code in {404, 410}:
            return response.status_code, response.content
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"Unexpected HTTP {response.status_code} from {url}")
        return response.status_code, response.content


def download_feeds():
    with requests.Session() as session:
        session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json, text/plain"})
        retry = Retry(
            total=3, status_forcelist=(408, 429, 500, 502, 503, 504),
            allowed_methods={"GET"}, backoff_factor=1.25, backoff_jitter=0.25,
        )
        session.mount("https://", HTTPAdapter(max_retries=retry))
        robots_url = API + "/robots.txt"
        status, robots_content = fetch(session, robots_url, robots_request=True)
        write_atomic(RAW / "cpc_api_robots.txt", robots_content)
        rules = RobotFileParser(robots_url)
        if status == 200:
            robots_text = robots_content.decode("utf-8-sig")
            if robots_text.lstrip().startswith(("<", "{")):
                raise ValueError("The API host returned an unexpected robots.txt body")
            rules.parse(robots_text.splitlines())
        for url, filename in ((ARCHIVE_FEED, ARCHIVE_FILE), (RETAIL_FEED, RETAIL_FILE)):
            if status == 200 and not rules.can_fetch(USER_AGENT, url):
                raise ValueError(f"robots.txt excludes {url}")
            _, content = fetch(session, url)
            read_feed(content)
            write_atomic(RAW / filename, content)
            print(f"Saved {filename} ({len(content):,} bytes)")


def parse_price(value):
    token = "" if value is None else str(value).strip()
    if token.casefold() in MISSING_TOKENS:
        return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", token):
        raise ValueError(f"Invalid price {value!r}")
    price = Decimal(token)
    if price <= 0:
        raise ValueError(f"Invalid price {value!r}")
    return format(price.normalize(), "f")


def parse_archive(raw_rows):
    fuel = [row for row in raw_rows if row.get("kind") == "fuel"]
    by_date = defaultdict(list)
    invalid_rows, invalid_prices, excluded, verified, disagreements = [], [], [], [], []
    archive_dates = []
    for row in fuel:
        label = row.get("dateLabel", "")
        record_id = row.get("_id", "")
        try:
            archive_day = datetime.strptime(str(label), "%d.%m.%Y").date()
        except ValueError:
            if str(row.get("year")) in {str(year) for year in range(START.year - 1, END.year + 1)}:
                invalid_rows.append({"archive_date_label": label, "source_record_id": record_id, "reason": "Invalid date"})
            continue
        if not START.year - 1 <= archive_day.year <= END.year or archive_day > END:
            continue
        archive_date = archive_day.isoformat()
        if archive_day >= START:
            archive_dates.append(archive_date)
        if (
            str(row.get("year")) != str(archive_day.year)
            or row.get("sortKey") != int(archive_day.strftime("%Y%m%d"))
            or not isinstance(row.get("values"), list)
            or len(row["values"]) != len(ARCHIVE_COLUMNS)
            or not record_id
        ):
            invalid_rows.append({"archive_date_label": label, "source_record_id": record_id, "reason": "Inconsistent date or row structure"})
            continue

        source_prices = dict(zip(ARCHIVE_COLUMNS, row["values"], strict=True))
        prices = {}
        for field, (grade, _) in PRODUCTS.items():
            value = source_prices[grade]
            try:
                prices[field] = parse_price(value)
            except ValueError:
                invalid_prices.append({"archive_date": archive_date, "product": grade, "source_value": value, "source_record_id": record_id})
                prices[field] = None
        if all(value is None for value in prices.values()):
            if archive_day >= START:
                excluded.append({
                    "archive_date": archive_date, "source_record_id": record_id,
                    "other_reported_grades": [
                        grade for grade, value in source_prices.items()
                        if grade not in {"LAD", "LK"} and value is not None and str(value).strip().casefold() not in MISSING_TOKENS
                    ],
                })
            continue

        effective = archive_date
        date_source = ARCHIVE_FEED
        if archive_date in DATE_CHECKS:
            checked_date, diesel, kerosene, url = DATE_CHECKS[archive_date]
            check = {"archive_date": archive_date, "verified_effective_date": checked_date, "source_url": url}
            if any(expected is not None and prices[field] != expected
                   for field, expected in zip(PRODUCTS, (diesel, kerosene), strict=True)):
                disagreements.append(check | {"archive_prices": prices, "notice_prices": dict(zip(PRODUCTS, (diesel, kerosene)))})
            else:
                effective, date_source = checked_date, url
                verified.append(check)
        by_date[effective].append({
            **prices, "archive_date": archive_date, "source_record_ids": record_id,
            "effective_date_source_url": date_source,
        })

    duplicate_dates, conflicts, records = [], [], []
    for effective, observations in sorted(by_date.items()):
        record = {"effective_date": effective, "source_url": ARCHIVE_FEED, **observations[0]}
        if len(observations) > 1:
            duplicate_dates.append({"effective_date": effective, "source_count": len(observations)})
            record["archive_date"] = "|".join(sorted({row["archive_date"] for row in observations}))
            record["source_record_ids"] = "|".join(sorted({row["source_record_ids"] for row in observations}))
            record["effective_date_source_url"] = "|".join(sorted({row["effective_date_source_url"] for row in observations}))
            for field in PRODUCTS:
                values = sorted({row[field] for row in observations if row[field] is not None})
                record[field] = values[0] if len(values) == 1 else None
                if len(values) > 1:
                    conflicts.append({"effective_date": effective, "product": PRODUCTS[field][0], "source_values": values})
        records.append(record)

    return records, {
        "archive_fuel_rows": len(fuel),
        "archive_bitumen_rows": sum(row.get("kind") == "bitumen" for row in raw_rows),
        "archive_fuel_rows_in_window": len(archive_dates),
        "archive_rows_by_year_in_window": dict(sorted(Counter(value[:4] for value in archive_dates).items())),
        "latest_archive_date_in_window": max(archive_dates, default=None),
        "months_without_archive_rows": sorted({
            f"{year}-{month:02}" for year in range(START.year, END.year + 1) for month in range(1, 13)
            if START <= date(year, month, 1) <= END
        } - {value[:7] for value in archive_dates}),
        "duplicate_archive_dates_in_window": sorted(key for key, count in Counter(archive_dates).items() if count > 1),
        "excluded_rows_without_target_prices": excluded,
        "invalid_archive_rows": invalid_rows,
        "invalid_source_prices": invalid_prices,
        "duplicate_source_effective_dates": duplicate_dates,
        "conflicting_revisions": conflicts,
        "official_effective_date_checks": sorted(verified, key=lambda row: row["archive_date"]),
        "official_price_disagreements": disagreements,
    }


def choose_window(records):
    start, end = START.isoformat(), END.isoformat()
    previous = [record for record in records if record["effective_date"] < start]
    window = [record for record in records if start <= record["effective_date"] <= end]
    if not previous or not window or any(previous[-1][field] is None for field in PRODUCTS):
        raise ValueError("The archive lacks a complete pre-window baseline or has no observations in the requested window")

    # Walk back to the change that established the pre-window pair.
    baseline = previous[-1]
    for record in reversed(previous[:-1]):
        if any(record[field] != baseline[field] for field in PRODUCTS):
            break
        baseline = record

    output = [baseline | {"revision_type": "baseline"}]
    previous_prices = {field: baseline[field] for field in PRODUCTS}
    for record in window:
        if any(record[field] is None for field in PRODUCTS):
            revision_type = "partial"
        elif any(record[field] != previous_prices[field] for field in PRODUCTS):
            revision_type = "target_price_change"
        else:
            revision_type = "target_prices_unchanged"
        output.append(record | {"revision_type": revision_type})
        for field in PRODUCTS:
            if record[field] is not None:
                previous_prices[field] = record[field]
    return output, previous[-1]


def check_current_rates(current_rows, records):
    checks = []
    for field, (grade, name) in PRODUCTS.items():
        matching = [row for row in current_rows if row.get("product") == name]
        if len(matching) != 1:
            checks.append({"product": grade, "status": "missing_or_duplicate_current_rate", "matches": len(matching)})
            continue
        current = matching[0]
        current_date = date.fromisoformat(str(current["effectiveDate"]).split("T")[0]).isoformat()
        price = parse_price(current["price"])
        series = [row for row in records if row[field] is not None]
        latest = series[-1]
        first_matching = latest["effective_date"]
        for row in reversed(series[:-1]):
            if row[field] != latest[field]:
                break
            first_matching = row["effective_date"]
        if current_date > END.isoformat():
            status = "current_rate_after_requested_window"
        elif price != latest[field]:
            status = "price_disagrees"
        elif current_date != first_matching:
            status = "effective_date_differs"
        else:
            status = "matches"
        checks.append({
            "product": grade, "price_lkr_per_litre": price, "current_effective_date": current_date,
            "archive_latest_price_lkr_per_litre": latest[field], "archive_last_change_date": first_matching,
            "status": status, "source_url": RETAIL_FEED,
        })
    return checks


def check_year_end_prices(records):
    checks = []
    for snapshot_date, (diesel, kerosene, url) in YEAR_END_CHECKS.items():
        available = [row for row in records if row["effective_date"] <= snapshot_date]
        latest = available[-1] if available else {}
        archive = {field: latest.get(field) for field in PRODUCTS}
        expected = dict(zip(PRODUCTS, (diesel, kerosene), strict=True))
        checks.append({
            "snapshot_date": snapshot_date, "archive_prices": archive, "central_bank_prices": expected,
            "matches": archive == expected, "source_url": url,
        })
    return checks


def write_dataset(records, quality):
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    write_atomic(PROCESSED / "fuel_prices.csv", stream.getvalue().encode("utf-8"))
    write_atomic(PROCESSED / "fuel_data_quality.json", (json.dumps(quality, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Use the saved CPC JSON responses without network access")
    args = parser.parse_args()
    try:
        if not args.offline:
            download_feeds()
        sources = {name: (RAW / name).read_bytes() for name in (ARCHIVE_FILE, RETAIL_FILE)}
        records, audit = parse_archive(read_feed(sources[ARCHIVE_FILE]))
        output, last_prior = choose_window(records)
        current_checks = check_current_rates(read_feed(sources[RETAIL_FILE]), output)
        year_end_checks = check_year_end_prices(output)
        quality = {
            "requested_start": START.isoformat(), "requested_end": END.isoformat(),
            "unit": "LKR per litre",
            "archive_page": ARCHIVE_PAGE, "legacy_archive_page": LEGACY_PAGE, "archive_feed": ARCHIVE_FEED,
            "retail_page": RETAIL_PAGE, "retail_feed": RETAIL_FEED,
            "source_file_sha256": {name: sha256(data).hexdigest() for name, data in sources.items()},
            **audit,
            "output_records": len(output),
            "earliest_effective_date": output[0]["effective_date"],
            "latest_effective_date": output[-1]["effective_date"],
            "most_recent_pre_window_archive_snapshot": last_prior,
            "record_counts_by_type": dict(Counter(row["revision_type"] for row in output)),
            "missing_output_prices": {field: sum(row[field] is None for row in output) for field in PRODUCTS},
            "duplicate_output_dates": len(output) - len({row["effective_date"] for row in output}),
            "current_retail_checks": current_checks,
            "central_bank_year_end_checks": year_end_checks,
            "limitations": [
                "The archive is a dated register. Completeness is measured against its published rows rather than a monthly schedule.",
                "Reported snapshots with unchanged target prices are kept and marked separately. No missing values are filled.",
                "The archive's Date field is used unless backed by a reviewed notice. Unchecked dates are archive labels, not separately verified effective dates.",
                "The active retail page shows current product rates. A product-level date may differ from the Gazette's price revision date.",
                "No public redistribution licence was located.",
            ],
        }
        write_dataset(output, quality)
    except (OSError, requests.RequestException, TypeError, ValueError, KeyError) as error:
        print(f"Fuel collection failed: {error}", file=sys.stderr)
        return 1

    print(f"Saved {len(output)} CPC fuel records from {output[0]['effective_date']} through {output[-1]['effective_date']}.")
    issues = (
        audit["invalid_archive_rows"] or audit["invalid_source_prices"] or audit["conflicting_revisions"]
        or audit["official_price_disagreements"] or any(quality["missing_output_prices"].values())
        or any(check["status"] in {"price_disagrees", "missing_or_duplicate_current_rate"} for check in current_checks)
        or any(not check["matches"] for check in year_end_checks)
    )
    if issues:
        print("Review fuel_data_quality.json for data issues.", file=sys.stderr)
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
