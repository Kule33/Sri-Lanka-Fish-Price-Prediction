# Sri-Lanka-Fish-Price-Prediction

CM4371 project at the University of Moratuwa. The project aims to forecast the next reporting week's wholesale fish prices at the Peliyagoda Fish Market in Sri Lanka. Phase 1 collects the Ministry's historical wholesale observations, measured in LKR per kilogram.

## Phase 1 · Historical fish prices

Run these commands from the repository root in PowerShell. Use the first command if the environment still needs the pinned dependencies.

```powershell
.\.venv313\Scripts\python.exe -m pip install -r requirements.txt
.\.venv313\Scripts\python.exe src/data_collection/collect_fish_prices.py
```

To reproduce the extraction from saved reports and the saved archive page, add `--offline`. To refresh the archive and download missing originals only, use `--download-only`. Phase 1 is configured for January 2025 through December 2026. The collector uses Python 3.13, Requests, Beautiful Soup, openpyxl and pdfplumber.

| Output | Contents |
| --- | --- |
| `data/raw/fish/` | Original reports, archive page, robots.txt and `collection.log` |
| `data/processed/fish_report_inventory.csv` | Archive periods, IDs, publication labels, URLs, filenames, SHA-256 digests and download outcomes |
| `data/processed/fish_wholesale_prices.csv` | One row per numbered fish entry and validated reporting period, with original names, current wholesale price, source value, missing-value status and exact source location |
| `data/processed/fish_extraction_status.csv` | Extraction result, row count and issues for every archive entry |
| `data/processed/fish_data_quality.json` | Coverage, price availability, name variations, duplicates and extraction issues |

The extractor uses the title and unit to identify the Peliyagoda wholesale table. In the Excel template it checks the year and week above the current-price column, immediately before the percentage comparisons. In the PDFs it finds the corresponding column by locating the printed headers and reading text within their horizontal boundaries. It keeps the English and Sinhala names, including source size labels, and records the original cell or PDF page and item. The reporting period uses the Ministry's year, month and numbered week. The publication date is populated when the archive gives an exact day.

### Archive check on 31 December 2026

| Measure | Result |
| --- | --- |
| Archive entries and usable downloads | 93 of 93 (56 Excel, 37 PDF) |
| Distinct downloaded files by content | 92 |
| Validated reports with extracted records | 92 |
| Extracted records | 2,944 |
| Positive prices | 2,883 |
| Missing numeric prices | 61 (56 blank or unavailable markers, two source zeros, three spreadsheet errors) |
| English labels | 35 exact source labels, 34 after normalizing case and spacing |
| Duplicate reporting-period and item keys | 0 |
| Reporting coverage | January 2025 week 1 through December 2026 week 1 |

The archive's September 2026 week 4 link serves a byte-identical copy of the October week 4 bulletin. September week 4 has no validated observations. Under the archive's usual four-numbered-weeks-per-month pattern, December 2026 weeks 2–4 are also unlisted. The full command writes the outputs and returns exit code `1` when a lookup, download or extraction issue needs review. Check `fish_extraction_status.csv` for the affected reports. [Ministry fish price archive](https://www.fisheries.gov.lk/statistics/weekly-fish-prices)

PDF Sinhala labels come from the embedded text, which can display incorrect characters or spacing when extracted. The original PDF remains the reference for those labels. Source zeros and spreadsheet errors stay visible in `source_price_value` and `price_status`, with blank numeric prices. The JSON summary lists name variants by source item for review before any harmonization.

### Verify against the originals

Verification covered all 2,944 price cells. Excel cells were read directly from column F of the originals. A separate PDF text reader checked 1,150 price cells, and the remaining two were checked on rendered pages where comparison cells were blank. Open the original in `data/raw/fish/`, find the wholesale table, and compare the current-week cell to the matching row in `fish_wholesale_prices.csv`. Excel values in the CSV use the saved cell precision.

| Reporting period | Original file and location | Fish label | Current price (LKR/kg) |
| --- | --- | --- | --- |
| `2025-01-W1` | `Jan1st_week_2025.xlsx`, `Wholesale!F4` | Seer (L) | 1,960 |
| `2025-01-W1` | `Jan1st_week_2025.xlsx`, `Wholesale!F23` | Big eye scade | Blank |
| `2025-05-W2` | `May_2nd_week_2025.xlsx`, `Wholesale!F4` | Seer (Ni-L) | 1,900 |
| `2026-05-W1` | `May_1st_week_2026New.pdf`, page 1, items 3 and 4 | Rock fish (L) and Rock fish (S) | 1,650.00 and 1,350.00 |
| `2026-10-W4` | `Oct_4th_week_2026_t45aY9T.pdf`, page 1, items 25 and 26 | Indian Scad(L) and Indian Scad(S) | 800.00 and 654.17 |
| `2026-12-W1` | `Dec_1st_week_2026.pdf`, page 1, item 1 | Seer (Ni-L) | 1,933.33 |

In the May 2025 Excel example, both current-year price headers say week 2. The original `G4` formula uses `F4` as the current price and `E4` as the previous price. For the September archive error, compare the two October week 4 files using `Get-FileHash -Algorithm SHA256` and check the first page's reporting period.

### Source and reuse

The data come from the Ministry of Fisheries, Aquatic and Ocean Resources. The Ministry's terms permit educational and research use and state that portal content is owned by or licensed to the government and Ministry. The robots.txt allows the public archive and report paths and excludes `/api/`. No public redistribution licence was found. The source reports and intermediate data are kept locally, with Git exclusions for both data directories and the virtual environments. Dataset publication is pending confirmation of reuse terms. [Weekly reports](https://www.fisheries.gov.lk/statistics/weekly-fish-prices) · [Terms of use](https://www.fisheries.gov.lk/terms-of-use) · [Robots rules](https://www.fisheries.gov.lk/robots.txt)
