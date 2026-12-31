"""Collect the Ministry's weekly reports and build the Peliyagoda wholesale dataset."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup
from openpyxl.utils.exceptions import InvalidFileException
from pdfminer.pdfexceptions import PDFException
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "fish"
PROCESSED = ROOT / "data" / "processed"
SITE = "https://www.fisheries.gov.lk"
INDEX = SITE + "/statistics/weekly-fish-prices"
ROBOTS = SITE + "/robots.txt"
USER_AGENT = "CM4371-FishPriceResearch/1.0"
START_MONTH = (2025, 1)
END_MONTH = (2026, 12)
LOGGER = logging.getLogger("fish_prices")


@dataclass(frozen=True)
class Report:
    archive_id: str
    year: int
    month: int
    week: int
    publication_label: str
    url: str

    @property
    def period(self):
        return f"{self.year:04}-{self.month:02}-W{self.week}"

    @property
    def filename(self):
        return unquote(urlsplit(self.url).path.rsplit("/", 1)[-1])

    @property
    def file_format(self):
        return Path(self.filename).suffix.lower().removeprefix(".")

    @property
    def publication_date(self):
        for date_format in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(self.publication_label, date_format).date().isoformat()
            except ValueError:
                continue
        return ""


def discover_reports(html):
    """Read the rendered page's embedded catalogue. The /api/ route is excluded."""
    soup = BeautifulSoup(html, "html.parser")
    decoder = json.JSONDecoder()
    reports_by_period = {}
    for script in soup.find_all("script"):
        payload = (script.string or "").strip()
        prefix = "self.__next_f.push("
        if not payload.startswith(prefix):
            continue
        chunk, _ = decoder.raw_decode(payload[len(prefix):])
        if len(chunk) < 2 or not isinstance(chunk[1], str):
            continue
        for match in re.finditer(r'\{\s*"id"\s*:\s*"report-', chunk[1]):
            entry, _ = decoder.raw_decode(chunk[1], match.start())
            report = Report(
                entry["id"], entry["year"], entry["monthNumber"], entry["week"],
                entry.get("publishedDate") or "", entry["pdfUrl"],
            )
            parsed_url = urlsplit(report.url)
            if (
                parsed_url.scheme != "https"
                or parsed_url.netloc != urlsplit(SITE).netloc
                or not parsed_url.path.startswith("/media/weekly_prices/")
                or not re.fullmatch(r"[\w .()\-]+", report.filename)
                or report.file_format not in {"xlsx", "pdf"}
                or not 1 <= report.month <= 12
                or not 1 <= report.week <= 5
            ):
                raise ValueError(f"Unexpected archive entry for {report.period}: {report.url}")
            existing = reports_by_period.setdefault(report.period, report)
            if existing != report:
                raise ValueError(f"Conflicting archive entries for {report.period}")

    advertised = re.search(r"Showing\s+(\d+)\s+weekly reports", soup.get_text(" ", strip=True))
    if not advertised or len(reports_by_period) != int(advertised[1]):
        raise ValueError(f"Could not reconcile the page total with {len(reports_by_period)} catalogue entries")

    reports = sorted(
        (report for report in reports_by_period.values()
         if START_MONTH <= (report.year, report.month) <= END_MONTH),
        key=lambda report: (report.year, report.month, report.week),
    )
    if not reports:
        raise ValueError("No catalogue entries in the requested date range")
    if len({report.filename.casefold() for report in reports}) != len(reports):
        raise ValueError("Source filenames are repeated. Review archive URLs before updating the cache")
    return reports


def write_atomic(path, writer, *, binary=False):
    """Replace an output only after its complete contents have been written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    options = {"mode": "wb"} if binary else {"mode": "w", "encoding": "utf-8", "newline": ""}
    with NamedTemporaryFile(dir=path.parent, delete=False, **options) as temporary:
        temporary_path = Path(temporary.name)
        try:
            writer(temporary)
            temporary.close()
            temporary_path.replace(path)
        finally:
            temporary.close()
            temporary_path.unlink(missing_ok=True)


def write_csv(path, rows, fields):
    def write(stream):
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    write_atomic(path, write)


def fetch(session, url):
    # Request reports one at a time and leave a pause even when a request fails.
    time.sleep(1.25)
    with session.get(url, timeout=(10, 40), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"Unexpected HTTP {response.status_code} for {url}")
        return response.content


def validate_file(content, file_format):
    if file_format == "pdf":
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-4096:]:
            raise ValueError("Response is not a complete PDF")
        return
    with ZipFile(BytesIO(content)) as workbook:
        if "xl/workbook.xml" not in workbook.namelist():
            raise ValueError("Response is not an Excel workbook")


def collect_reports(session, offline):
    catalogue_path = RAW / "weekly_fish_prices_index.html"
    if not offline:
        robots_content = fetch(session, ROBOTS)
        if b"user-agent:" not in robots_content.lower():
            raise ValueError("Could not confirm the Ministry's robots.txt rules")
        write_atomic(RAW / "robots.txt", lambda stream: stream.write(robots_content), binary=True)
        robots = RobotFileParser(ROBOTS)
        robots.parse(robots_content.decode("utf-8-sig").splitlines())
        if not robots.can_fetch(USER_AGENT, INDEX):
            raise ValueError("robots.txt excludes the Ministry's archive page")
        catalogue = fetch(session, INDEX)
        reports = discover_reports(catalogue.decode("utf-8"))
        write_atomic(catalogue_path, lambda stream: stream.write(catalogue), binary=True)
    else:
        reports = discover_reports(catalogue_path.read_text(encoding="utf-8"))

    inventory = []
    files_by_hash = {}
    for report in reports:
        path = RAW / report.filename
        entry = {
            "reporting_period": report.period,
            "archive_id": report.archive_id,
            "publication_date": report.publication_date,
            "publication_label": report.publication_label,
            "source_url": report.url,
            "file_format": report.file_format,
            "raw_path": path.relative_to(ROOT).as_posix(),
            "download_status": "",
            "sha256": "",
            "duplicate_file_of": "",
            "download_error": "",
        }
        try:
            content = None
            if path.is_file():
                try:
                    cached = path.read_bytes()
                    validate_file(cached, report.file_format)
                    content = cached
                    entry["download_status"] = "cached"
                except (ValueError, BadZipFile) as error:
                    LOGGER.warning("%s has an invalid cached file: %s", report.period, error)
            if content is None:
                if offline:
                    raise ValueError("No valid local file")
                if not robots.can_fetch(USER_AGENT, report.url):
                    raise ValueError("Report URL excluded by robots.txt")
                content = fetch(session, report.url)
                validate_file(content, report.file_format)
                write_atomic(path, lambda stream: stream.write(content), binary=True)
                entry["download_status"] = "downloaded"
            digest = sha256(content).hexdigest()
            first_period = files_by_hash.setdefault(digest, report.period)
            entry["sha256"] = digest
            if first_period != report.period:
                entry["duplicate_file_of"] = first_period
                LOGGER.warning("%s has the same file bytes as %s", report.period, first_period)
            LOGGER.info("%s %s %s (%d bytes)", report.period, entry["download_status"], report.url, len(content))
        except (requests.RequestException, OSError, ValueError, BadZipFile) as error:
            entry["download_status"] = "failed"
            entry["download_error"] = str(error)
            LOGGER.error("%s download failed %s: %s", report.period, report.url, error)
        inventory.append(entry)

    write_csv(PROCESSED / "fish_report_inventory.csv", inventory, inventory[0].keys())
    LOGGER.info("Discovered %d reports: %s", len(reports), dict(Counter(report.file_format for report in reports)))
    return reports, inventory


def name_key(name):
    name = " ".join(name.casefold().split())
    return re.sub(r"\s*([()/])\s*", r"\1", name)


def save_extraction(reports, inventory):
    from extract_fish_prices import OBSERVATION_FIELDS, extract_report

    extracted = []
    statuses = []
    for report, entry in zip(reports, inventory, strict=True):
        status = {
            "reporting_period": report.period,
            "source_url": report.url,
            "extraction_status": "unavailable",
            "record_count": 0,
            "issues": "",
        }
        if entry["download_status"] != "failed":
            try:
                records, issues = extract_report(ROOT / entry["raw_path"], (report.year, report.month, report.week))
                source = {
                    "reporting_period": report.period,
                    "reporting_year": report.year,
                    "reporting_month": report.month,
                    "reporting_week_of_month": report.week,
                    "publication_date": report.publication_date,
                    "publication_label": report.publication_label,
                    "source_url": report.url,
                    "file_format": report.file_format,
                    "raw_path": entry["raw_path"],
                }
                extracted.extend(source | record for record in records)
                status.update(
                    extraction_status="review" if issues else "extracted",
                    record_count=len(records),
                    issues="\n".join(issues),
                )
            except (ValueError, OSError, BadZipFile, InvalidFileException, PDFException) as error:
                status.update(extraction_status="failed", issues=str(error))
        else:
            status["issues"] = entry["download_error"]
        if status["issues"]:
            LOGGER.warning("%s extraction %s: %s", report.period, status["extraction_status"], status["issues"])
        statuses.append(status)

    fields = ("reporting_period", "reporting_year", "reporting_month", "reporting_week_of_month",
              "publication_date", "publication_label", "source_url", "file_format", "raw_path")
    write_csv(PROCESSED / "fish_wholesale_prices.csv", extracted, fields + OBSERVATION_FIELDS)
    write_csv(PROCESSED / "fish_extraction_status.csv", statuses, statuses[0].keys())
    summary = quality_summary(reports, inventory, statuses, extracted)
    write_atomic(PROCESSED / "fish_data_quality.json", lambda stream: json.dump(summary, stream, indent=2, ensure_ascii=False))
    LOGGER.info("Extracted %d records from %d of %d reports", len(extracted), summary["successfully_extracted_reports"], len(reports))
    return any(status["extraction_status"] != "extracted" for status in statuses)


def quality_summary(reports, inventory, statuses, records):
    source_periods = {report.period for report in reports}
    extracted_periods = sorted({row["reporting_period"] for row in records})
    expected = {
        f"{year}-{month:02}-W{week}"
        for year in range(START_MONTH[0], END_MONTH[0] + 1)
        for month in range(1, 13) if START_MONTH <= (year, month) <= END_MONTH
        for week in range(1, 5)
    }
    names_by_item = defaultdict(Counter)
    names = set()
    duplicate_keys = Counter()
    duplicate_name_keys = Counter()
    for row in records:
        name = row["fish_name_original"]
        number = row["source_item_number"]
        if name.strip():
            names.add(name)
            duplicate_name_keys[(row["reporting_period"], name_key(name))] += 1
            if number is not None:
                names_by_item[number][name] += 1
        if number is not None:
            duplicate_keys[(row["reporting_period"], number)] += 1
    download_counts = Counter(entry["download_status"] for entry in inventory)
    missing_tokens = Counter(
        row["source_price_value"] for row in records if row["wholesale_price_lkr_per_kg"] is None
    )
    return {
        "source_archive": INDEX,
        "total_reports_discovered": len(reports),
        "reports_by_format": dict(Counter(report.file_format for report in reports)),
        "successfully_downloaded_reports": download_counts["downloaded"] + download_counts["cached"],
        "new_downloads": download_counts["downloaded"],
        "cached_downloads": download_counts["cached"],
        "failed_downloads": [entry for entry in inventory if entry["download_status"] == "failed"],
        "distinct_report_files_by_content": len({entry["sha256"] for entry in inventory if entry["sha256"]}),
        "identical_report_files": [entry for entry in inventory if entry["duplicate_file_of"]],
        "successfully_extracted_reports": sum(status["record_count"] > 0 for status in statuses),
        "reports_needing_review": [status for status in statuses if status["extraction_status"] == "review"],
        "extraction_failures_or_unavailable": [status for status in statuses if not status["record_count"]],
        "total_extracted_records": len(records),
        "unique_original_english_names": len(names),
        "unique_fish_labels_after_spacing_and_case_normalization": len({name_key(name) for name in names}),
        "missing_wholesale_prices": sum(row["wholesale_price_lkr_per_kg"] is None for row in records),
        "price_status_counts": dict(Counter(row["price_status"] for row in records)),
        "missing_price_source_values": [
            {"source_price_value": token, "record_count": count} for token, count in missing_tokens.most_common()
        ],
        "missing_english_names": sum(not row["fish_name_original"].strip() for row in records),
        "missing_sinhala_names": sum(not row["fish_name_sinhala_original"].strip() for row in records),
        "reports_without_exact_publication_date": sum(not report.publication_date for report in reports),
        "records_without_exact_publication_date": sum(not row["publication_date"] for row in records),
        "duplicate_records_beyond_first_per_period_and_item": sum(count - 1 for count in duplicate_keys.values()),
        "duplicate_record_keys": [
            {"reporting_period": period, "source_item_number": item, "record_count": count}
            for (period, item), count in duplicate_keys.items() if count > 1
        ],
        "duplicate_records_beyond_first_per_period_and_normalized_name": sum(
            count - 1 for count in duplicate_name_keys.values()
        ),
        "duplicate_normalized_name_keys": [
            {"reporting_period": period, "normalized_name": name, "record_count": count}
            for (period, name), count in duplicate_name_keys.items() if count > 1
        ],
        "archive_reporting_period_coverage": [min(source_periods), max(source_periods)],
        "extracted_reporting_period_coverage": [extracted_periods[0], extracted_periods[-1]] if extracted_periods else [],
        "periods_unlisted_against_four_weeks_per_month": sorted(expected - source_periods),
        "listed_periods_without_extracted_records": sorted(source_periods - set(extracted_periods)),
        "fish_name_variants_by_source_item": {
            str(item): dict(name_counts.most_common())
            for item, name_counts in sorted(names_by_item.items()) if len(name_counts) > 1
        },
        "limitations": [
            "Completeness uses the archive's four-week-per-month pattern for the requested window. "
            "It measures unlisted labels, not calendar weeks or exact sampling dates.",
            "The archive provides month-only publication labels for many reports. Exact dates remain blank.",
            "PDF Sinhala names use the embedded text and can have incorrect glyphs or spacing.",
            "Name counts preserve size and product variants. Matching source item numbers are review clues, not taxonomic identifiers.",
            "Excel prices retain cached numeric precision. PDF prices retain the precision shown in the table.",
            "Zero, negative, spreadsheet error and unparseable source prices retain the source token and status with a blank numeric price.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Use the saved archive page and local reports")
    parser.add_argument("--download-only", action="store_true", help="Collect reports without running extraction")
    args = parser.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(RAW / "collection.log", encoding="utf-8")],
    )
    try:
        with requests.Session() as session:
            session.headers["User-Agent"] = USER_AGENT
            retries = Retry(
                total=3, status_forcelist=(408, 429, 500, 502, 503, 504),
                allowed_methods={"GET"}, backoff_factor=1.25, backoff_jitter=0.25,
            )
            session.mount("https://", HTTPAdapter(max_retries=retries))
            reports, inventory = collect_reports(session, args.offline)
    except (requests.RequestException, OSError, ValueError, KeyError) as error:
        LOGGER.error("Could not collect the official catalogue: %s", error)
        return 1

    failed = any(entry["download_error"] for entry in inventory)
    if not args.download_only:
        failed = save_extraction(reports, inventory) or failed
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
