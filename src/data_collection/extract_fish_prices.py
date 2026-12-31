"""Extract the current-period column of the Peliyagoda wholesale table."""

from calendar import month_name
from decimal import Decimal
import re

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
import pdfplumber
from pdfplumber.utils import cluster_objects


WHOLESALE_TITLE = re.compile(r"wholesale\s+prices?\s+at\s+peliyagoda\s+fish\s+market", re.I)
PRICE_UNIT = re.compile(r"\brs\.?\s*/\s*kg\b", re.I)
ORDINAL = re.compile(r"[1-5](?:st|nd|rd|th)(?:week)?", re.I)
PERIOD_LABEL = re.compile(
    r"\b([1-5])(?:st|nd|rd|th)\s*week\s+(?:of\s+)?([a-z]+)\.?(?:\s*(20\d{2}))?\b", re.I
)
MONTH_NUMBERS = {name.casefold(): month for month, name in enumerate(month_name) if name}
MONTH_NUMBERS.update({name[:3]: month for name, month in MONTH_NUMBERS.copy().items()})
MONTH_NUMBERS["sept"] = 9
MISSING_PRICE_MARKERS = {"", "-", "–", "—", "n/a", "na", "n.a.", "#n/a"}
SOURCE_ERRORS = {"#DIV/0!", "#VALUE!", "#REF!", "#NUM!", "#NULL!", "#NAME?"}
PRICE_PATTERN = re.compile(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")
OBSERVATION_FIELDS = (
    "source_item_number", "fish_name_original", "fish_name_sinhala_original",
    "wholesale_price_lkr_per_kg", "source_price_value", "price_status",
    "source_location", "source_period_label",
)


def text(value):
    return "" if value is None else str(value)


def clean(value):
    return " ".join(text(value).split())


def read_period(label):
    match = PERIOD_LABEL.search(clean(label))
    if not match or match[2].casefold() not in MONTH_NUMBERS:
        return None
    return (int(match[3]) if match[3] else None, MONTH_NUMBERS[match[2].casefold()], int(match[1]))


def observation(item, name, sinhala, source_price, location, label):
    raw_price = text(source_price)
    token = re.sub(r"\s+", "", raw_price)
    price = None
    if token.casefold() in MISSING_PRICE_MARKERS:
        status = "missing"
    elif token.upper() in SOURCE_ERRORS:
        status = "source_error"
    elif not PRICE_PATTERN.fullmatch(token):
        status = "unparsed"
    else:
        number = Decimal(token.replace(",", ""))
        if number <= 0:
            status = "source_zero" if number == 0 else "source_negative"
        else:
            price = format(number, "f")
            status = "reported"
    return {
        "source_item_number": int(item) if clean(item).isdigit() else None,
        "fish_name_original": text(name),
        "fish_name_sinhala_original": text(sinhala),
        "wholesale_price_lkr_per_kg": price,
        "source_price_value": raw_price,
        "price_status": status,
        "source_location": location,
        "source_period_label": label,
    }


def extract_workbook(path, expected_period):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        tables = []
        for sheet in workbook:
            header = list(sheet.iter_rows(max_row=10, values_only=True))
            for index, row in enumerate(header):
                title = " ".join(clean(value) for value in row if clean(value))
                if WHOLESALE_TITLE.search(title) and PRICE_UNIT.search(title):
                    tables.append((sheet, header, index))
        if len(tables) != 1:
            raise ValueError(f"Expected one titled Peliyagoda wholesale table, found {len(tables)}")

        sheet, header, title_index = tables[0]
        for names_index in range(title_index + 2, len(header)):
            names = header[names_index]
            english_columns = [i for i, value in enumerate(names) if clean(value).casefold() == "common name"]
            if len(english_columns) == 1:
                english = english_columns[0]
                break
        else:
            raise ValueError("Could not find the Common Name and period headers")

        if english < 2 or clean(names[english - 2]).casefold() != "sinhala name":
            raise ValueError("Unexpected numbering and Sinhala Name columns")

        # The three price bands precede the Last week / Last Year percentage columns.
        comparison_columns = [
            i for i, value in enumerate(names) if clean(value).casefold() == "last week"
        ]
        if len(comparison_columns) != 1 or comparison_columns[0] != english + 4:
            raise ValueError("Could not identify the three price columns before Last week")
        price_column = comparison_columns[0] - 1

        # The year on a merged Excel header applies to the following blank year cells.
        year = None
        year_row = header[names_index - 1]
        matches = []
        for column in range(english + 1, price_column + 1):
            year_cell = clean(year_row[column])
            if re.fullmatch(r"20\d{2}", year_cell):
                year = int(year_cell)
            period = read_period(names[column])
            if period and (period[0] or year, period[1], period[2]) == expected_period:
                matches.append(column)
        if price_column not in matches:
            raise ValueError(f"Current price heading disagrees with the archive period: {clean(names[price_column])!r}")
        label = f"{expected_period[0]} | {clean(names[price_column])}"
        issues = []
        if len(matches) > 1:
            issues.append("The previous-week header repeats the current period. Used the current price column before Last week")
        stated_periods = [
            clean(value) for value in year_row
            if "%" in text(value) or "percentage change" in text(value).casefold()
        ]
        for stated in stated_periods:
            if read_period(stated) != expected_period:
                issues.append(f"Comparison heading {stated!r} differs from the validated price-column heading")

        records = []
        first_data_row = names_index + 2
        for row_number, row in enumerate(sheet.iter_rows(min_row=first_data_row, values_only=True), first_data_row):
            item, sinhala, name = row[english - 2:english + 1]
            if re.match(r"abbreviations?\b", clean(item), re.I) or re.match(r"table\s+2\b", clean(item), re.I):
                break
            price = row[price_column]
            if not any(clean(value) for value in (item, sinhala, name, price)):
                continue
            location = f"{sheet.title}!{get_column_letter(price_column + 1)}{row_number}"
            records.append(observation(item, name, sinhala, price, location, label))
        return records, issues
    finally:
        workbook.close()


def ordered_words(words):
    return sorted(words, key=lambda word: word["x0"])


def words_text(words):
    return " ".join(word["text"] for word in ordered_words(words))


def pdf_table(page, expected_period):
    # The Ministry's PDFs use shaded rows. The text has positions but no usable grid.
    words = page.extract_words(x_tolerance=1.5)
    lines = [ordered_words(line) for line in cluster_objects(words, "top", 4)]
    heading = next((line for line in lines if WHOLESALE_TITLE.search(words_text(line))), None)
    if heading is None:
        return None
    if not PRICE_UNIT.search(words_text(heading)):
        raise ValueError("Wholesale PDF table has no recognised price unit")

    table_lines = [line for line in lines if line[0]["top"] > heading[0]["top"] + 4]
    name_header = next((line for line in table_lines if "common name" in words_text(line).casefold()), None)
    if name_header is None:
        raise ValueError("Could not identify the PDF name header")
    sinhala_header = next((word for word in name_header if word["text"].casefold() == "sinhala"), None)
    percent_header = next((word for word in name_header if word["text"].casefold() == "last"), None)
    if sinhala_header is None or percent_header is None:
        raise ValueError("Could not identify the PDF table boundaries from the header")

    def is_item(line):
        return line[0]["x1"] < sinhala_header["x0"] and line[0]["text"].isdigit()

    first_row = next(
        (line for line in table_lines if line[0]["top"] > name_header[0]["top"] and is_item(line)), None
    )
    if first_row is None:
        raise ValueError("The PDF has no identifiable numbered wholesale rows")

    header_lines = [line for line in table_lines if line[0]["top"] < first_row[0]["top"]]
    percent_left = percent_header["x0"]
    ordinal_lines = [
        [word for word in line if word["x1"] < percent_left and ORDINAL.fullmatch(word["text"])]
        for line in header_lines
    ]
    ordinals = next((line for line in ordinal_lines if len(line) == 3), None)
    if ordinals is None:
        raise ValueError("Could not resolve the three PDF price-period headings")
    ordinal_top = ordinals[0]["top"]
    heading_line = next(line for line in header_lines if ordinals[0] in line)
    right_edges = []
    for index, ordinal in enumerate(ordinals):
        next_x = ordinals[index + 1]["x0"] if index < 2 else percent_left
        right_edges.append(max(
            word["x1"] for word in heading_line if ordinal["x0"] <= word["x0"] < next_x
        ))
    price_left = right_edges[0] - (right_edges[1] - right_edges[0]) + 3
    current_left, current_right = right_edges[1] + 3, right_edges[2] + 3
    current_label = " ".join(
        words_text(word for word in line if current_left <= word["x0"] < current_right)
        for line in header_lines if line[0]["top"] >= ordinal_top - 4
    )
    header_years = ordered_words(
        word for line in header_lines for word in line
        if price_left < word["x0"] < percent_left and re.fullmatch(r"20\d{2}", word["text"])
    )
    year, month, week = expected_period
    compare_label = " ".join(
        words_text(word for word in line if word["x0"] >= percent_left - 9)
        for line in header_lines if line[0]["top"] < ordinal_top - 4
    )
    if (
        read_period(current_label) not in {(None, month, week), expected_period}
        or not header_years
        or header_years[-1]["text"] != str(year)
    ):
        raise ValueError(f"PDF price heading {clean(current_label)!r} disagrees with the archive period")
    issues = []
    if read_period(compare_label) != expected_period:
        issues.append(f"Comparison heading {clean(compare_label)!r} differs from the validated price-column heading")

    # The first source row identifies the left-aligned English column.
    english_start = next(
        (word["x0"] - 2 for word in first_row[1:] if re.match(r"[A-Za-z]", word["text"]) and word["x0"] < price_left),
        None,
    )
    if english_start is None:
        raise ValueError("Could not locate the left-aligned English names in the PDF")

    records = []
    for line in table_lines[table_lines.index(first_row):]:
        line_text = words_text(line)
        if re.match(r"(?:abbreviations?\b|table\s+2\b)", line_text, re.I):
            break
        if not is_item(line):
            issues.append(f"Unnumbered text at PDF y={line[0]['top']:.1f}: {line_text}")
            continue
        item = line[0]["text"]
        sinhala = words_text(word for word in line[1:] if word["x0"] < english_start)
        name = words_text(word for word in line if english_start <= word["x0"] < price_left)
        # A long Sinhala label can overlap the first English word. PDF text then
        # interleaves that word with the Sinhala label's closing parenthesis.
        overlap = re.search(r"([A-Za-z]*)\)([A-Za-z]*)$", sinhala)
        if overlap and (overlap[1] or overlap[2]) and not sinhala[:overlap.start()].rstrip().endswith("("):
            name = f"{overlap[1]}{overlap[2]} {name}".strip()
            sinhala = sinhala[:overlap.start()] + ")"
            issues.append(f"Recovered overlapping English and Sinhala labels at item {item}")
        price = words_text(word for word in line if current_left <= word["x0"] < current_right)
        records.append(observation(
            item, name, sinhala, price, f"Page {page.page_number}, item {item}",
            f"{year} | {clean(current_label)}",
        ))
    return records, issues


def extract_report(path, expected_period):
    if path.suffix.casefold() == ".xlsx":
        records, issues = extract_workbook(path, expected_period)
    else:
        with pdfplumber.open(path) as document:
            tables = [
                table for page in document.pages
                if (table := pdf_table(page, expected_period)) is not None
            ]
        if len(tables) != 1:
            raise ValueError(f"Expected one titled Peliyagoda wholesale PDF table, found {len(tables)}")
        records, issues = tables[0]

    if not records:
        raise ValueError("The wholesale table contains no extractable records")
    numbers = [record["source_item_number"] for record in records]
    if numbers != list(range(1, len(numbers) + 1)):
        issues.append(f"Non-consecutive or missing source item numbers: {numbers}")
    for record in records:
        location = record["source_location"]
        if not clean(record["fish_name_original"]) or not clean(record["fish_name_sinhala_original"]):
            issues.append(f"Missing fish name at {location}")
        if record["price_status"] not in {"reported", "missing"}:
            issues.append(f"{record['price_status']} at {location}: {record['source_price_value']!r}")
    return records, issues
