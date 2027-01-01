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

## Phase 2 · Historical fuel prices

Phase 2 collects the retail prices of **Lanka Auto Diesel (LAD)** and **Lanka Kerosene (LK)** in **LKR per litre** from Ceylon Petroleum Corporation (CPC). The requested window is January 2025 through December 2026 and includes the price revision that established the rates entering January 2025.

From the repository root in PowerShell, use the first command to refresh the official data or the second to reproduce it from the saved JSON responses:

```powershell
.\.venv313\Scripts\python.exe src/data_collection/collect_fuel_prices.py
.\.venv313\Scripts\python.exe src/data_collection/collect_fuel_prices.py --offline
```

| Output | Contents |
| --- | --- |
| `data/raw/fuel/` | Original CPC archive and current-rates JSON responses, plus website and robots.txt responses captured during source investigation |
| `data/processed/fuel_prices.csv` | Effective date, the two target prices, original archive date, source links, source record IDs and row type |
| `data/processed/fuel_data_quality.json` | Archive coverage, missing and duplicate counts, conflicts, source hashes and official cross-checks |

### How the dates and prices were collected

The current archive displays 20 rows per page. Its browser downloads one public CPC response, then paginates the data locally. The collector reads the same response and checks the positions of LAD and LK against the site's column headings. Lanka Super Diesel and Lanka Industrial Kerosene have their own headings. Both listed page URLs now return an application shell on a direct request, and the older page's indexed historical table ends at 1 October 2026. [Current archive](https://www.ceypetco.gov.lk/marketing-sales/historical-prices) · [Legacy archive](https://ceypetco.gov.lk/historical-prices/) · [Archive data feed](https://api.ceypetco.gov.lk/api/admin/historical-prices/active)

Each CSV row comes from a dated CPC record. The collector keeps dates when both target prices were reported and remained unchanged, marking those rows `target_prices_unchanged`. It preserves partial target observations with blank price cells and records conflicting values in the quality report. It adds no daily or weekly rows. The pre-window baseline is 1 December 2024, when the prices entering January were set. The archive also has a 5 December snapshot with the same LAD and LK values. [Baseline Gazette](https://documents.gov.lk/view/extra-gazettes/2024/11/2412-37_E.pdf)

The CSV keeps the CPC date in `archive_date`. Where a Gazette confirms a different start date, `effective_date` uses the first local calendar day on which the revised price applied. The 30 April 2025 archive entry took effect on 1 May. The active retail page dates the LKR 285 kerosene price to 2 June 2026, while the Gazette confirms that the price took effect on 31 May. The dataset retains 31 May, and the quality report records both dates. Rows without a verified date source use the CPC archive label. [April revision Gazette](https://documents.gov.lk/view/extra-gazettes/2025/4/2434-13_E.pdf) · [Ministry of Energy kerosene revision notice](https://energymin.gov.lk/index.php/2026/06/11/fuel-price-to-be-effective-from-12-00-midnight-on-may-30th-2026/) · [CPC current retail rates](https://ceypetco.gov.lk/marketing-sales)

### Verification and coverage

| Measure | Result from the 1 January 2027 snapshot |
| --- | --- |
| Archive fuel entries in January 2025 through December 2026 | 26 of 187 total historical fuel entries |
| CSV rows | 25, including one pre-window baseline |
| In-window target price changes | 15 dates |
| In-window snapshots with unchanged target prices | 9 dates |
| Missing target prices, duplicate dates and conflicting prices on the same date | 0 each |
| Earliest and latest effective dates in the CSV | 1 December 2024 and 2 November 2026 |

The 30 November 2026 entry is for petrol only and the 5 December entry is for furnace oil only. The latest LAD and LK values in the dataset agree with CPC's current retail listing. The December 2024 and December 2025 rates also match Central Bank daily reports. The quality report lists months with no archive entries and the effective dates independently checked against official notices. Completeness refers to CPC's published archive, which CPC describes as a dated reference. [CPC retail rates](https://ceypetco.gov.lk/marketing-sales) · [CBSL December 2024](https://www.cbsl.gov.lk/sites/default/files/daily_economic_indicators_20241231_e.pdf) · [CBSL December 2025](https://www.cbsl.gov.lk/sites/default/files/daily_economic_indicators_20251231_e.pdf)

To verify a row, find its `source_record_ids` in `cpc_historical_prices.json` and check `dateLabel` and the LAD and LK entries, the third and fifth items in that record's `values` array. For example, the 2 November 2026 entry reports LAD at LKR 397 and LK at LKR 285. Its diesel rate also appears in the November Gazette. [November diesel revision Gazette](https://documents.gov.lk/api/content-file-proxy?file=%2Fextra-gazette-content%2FG+48541+-+I+%28I%29+%28E%29+Ceylon+Petrolium+Cop.+Act%2C+No.28+of+1961_1795251352.pdf)

### Access and reuse

Both website hosts returned an application shell for `robots.txt`. The API host returned HTTP 404 for its own `robots.txt`. The collector checks that endpoint on online runs and honours any published rules before requesting the two public price feeds. I found no public redistribution licence for the archive. The original responses and intermediate datasets are local and excluded from Git. [Current site robots response](https://www.ceypetco.gov.lk/robots.txt) · [Legacy site robots response](https://ceypetco.gov.lk/robots.txt) · [API robots response](https://api.ceypetco.gov.lk/robots.txt)

## Phase 3 · Historical offshore weather

Phase 3 collects hourly significant wave height and wind speed at 10 metres from Open-Meteo reanalysis. The collection window is 1 December 2024 through 31 December 2026 in Sri Lankan local time. Each selected point represents offshore conditions near a different coast. These are geographic proxies with no verified link to the origins of fish sold at Peliyagoda.

| Region in the CSV | Latitude | Longitude |
| --- | ---: | ---: |
| `western` | 7.0 | 79.5 |
| `southern` | 5.5 | 80.0 |
| `eastern` | 8.5 | 81.5 |

### API requests and aggregation

| Source | Endpoint | Parameters specific to this source | Returned unit |
| --- | --- | --- | --- |
| Historical Weather API | `https://archive-api.open-meteo.com/v1/archive` | `hourly=wind_speed_10m`, `models=era5`, `wind_speed_unit=kmh` | km/h |
| Marine Weather API | `https://marine-api.open-meteo.com/v1/marine` | `hourly=wave_height`, `models=era5_ocean` | m |

Both requests use `cell_selection=sea`, `timezone=GMT` and `timeformat=iso8601`. The collector requests explicit UTC dates in chunks of up to 90 days and batches the three locations in each request. Each original JSON response is cached with the exact URL, retrieval time and SHA-256. The reported grid centres matched the requested coordinates in this snapshot. ERA5 wind uses a 0.25° grid and ERA5-Ocean waves use a 0.5° grid. These reanalysis estimates describe grid cells and are less specific than measurements at a particular fishing ground. [Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api) · [Marine Weather API](https://open-meteo.com/en/docs/marine-weather-api) · [Copernicus ERA5 dataset](https://doi.org/10.24381/cds.adbb2d47)

The collector pairs readings by region and UTC timestamp. It requests 30 November 2024 UTC to capture the start of 1 December in Sri Lanka. For example, 19:00 UTC on 30 November is 00:30 on 1 December in `Asia/Colombo`. Whole-hour UTC readings fall on the half-hour in Sri Lanka because the local clock is 5 hours and 30 minutes ahead. Each daily average uses only valid values for that variable. A complete day has 24 valid hourly readings from each source. The code preserves missing values, flags incomplete days and audits source timestamp mismatches, duplicates, invalid values, units and grid coordinates.

### Outputs and coverage

| Output | Contents |
| --- | --- |
| `data/raw/weather/` | Original API probes and historical responses, with request metadata for production chunks |
| `data/processed/weather_hourly.csv` | UTC and local timestamps, region, requested latitude and longitude, `wave_height_m` and `wind_speed_kmh` |
| `data/processed/weather_daily.csv` | Local date and region, average wave height in metres, average wind speed in km/h, per-variable valid counts, hourly row count, completeness flag and estimated availability |
| `data/processed/weather_data_quality.json` | Source links and raw file hashes, UTC and local coverage, counts, coordinate checks and hourly measurement statistics |

The 1 January 2027 snapshot contains **18,125 hourly records and 756 daily records per region**. The complete local days run from 1 December 2024 through 25 December 2026. The 26 December row is incomplete, with five valid readings for each variable. The last valid timestamp was 25 December 2026 at 23:00 UTC, which was 26 December at 04:30 in Sri Lanka. Each source returned 139 null values per region within the requested window, covering the rest of 26 December and all of 27–31 December. The raw responses and quality report retain this coverage information. The CSVs contain the available historical data, including the partial daily averages. The verified outputs had zero duplicate timestamps, invalid measurements or source timestamp mismatches.

### Historical availability and attribution

Open-Meteo documents approximately five days of publication delay for both ERA5 and ERA5-Ocean. `nominal_available_after_utc` records the end of the Sri Lankan local day plus five days as a planning estimate. The observation timestamp is when the weather occurred. The raw retrieval timestamp records when this project obtained the response. The API does not supply an exact historical release timestamp for each value, and preliminary ERA5T data may be revised when final ERA5 replaces it. A future backtest should respect the original prediction cutoff and account for publication lag and data vintages. [ERA5 availability documentation](https://open-meteo.com/en/docs/historical-weather-api) · [ERA5-Ocean availability documentation](https://open-meteo.com/en/docs/marine-weather-api) · [ECMWF ERA5 data documentation](https://confluence.ecmwf.int/spaces/CKB/pages/76414402/ERA5+data+documentation)

Credit Open-Meteo and the Copernicus Climate Change Service (C3S) and ECMWF for the ERA5 and ERA5-Ocean data. Include the licence and identify the transformations, which here are geographic and date subsetting, timezone conversion and daily averaging. Open-Meteo identifies the data licence as CC BY 4.0. The free API is for non-commercial use and lists limits of 600 calls per minute, 5,000 per hour and 10,000 per day. Requests for longer periods and multiple locations may count as more than one call. [Open-Meteo terms](https://open-meteo.com/en/terms) · [API call accounting](https://open-meteo.com/en/pricing) · [Copernicus dataset DOI](https://doi.org/10.24381/cds.adbb2d47) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

### Reproduce the collection

From the repository root, the first command downloads missing source chunks and reuses the local cache. The second rebuilds the outputs from the saved responses without internet access. Adding `--refresh` to the first command fetches a new snapshot, which may contain more days or revised values.

```powershell
.\.venv313\Scripts\python.exe src/data_collection/collect_weather_data.py
.\.venv313\Scripts\python.exe src/data_collection/collect_weather_data.py --offline
```

For a source spot-check, find a chunk and its raw file path in `weather_data_quality.json`, then find the timestamp in that file's `hourly.time` array. The value is at the same position in the source variable array. For the western point at 19:00 UTC on 30 November 2024, the raw responses give 1.88 m wave height and 33.8 km/h wind speed. The raw weather directory and intermediate files are excluded from Git.

## Phase 4 · Weekly data cleaning and integration

From the repository root in PowerShell, build the integrated dataset from the three saved Phase 1–3 CSVs and run the boundary and join tests.

```powershell
.\.venv313\Scripts\python.exe src/preprocessing/prepare_weekly_data.py
.\.venv313\Scripts\python.exe -m unittest discover -s tests -v
```

| Output | Contents |
| --- | --- |
| `data/processed/weekly_integrated.csv` | One row per original fish item and reporting period, with cutoff-aligned fuel and weather values and source provenance |
| `data/processed/integration_quality.json` | Source hashes, validation counts, full reporting calendar, fish-label decisions, publication flags, weather windows and cutoff checks |

Both outputs are Git-ignored. The original fish, fuel and daily weather CSVs are read as inputs.

### Reporting calendar and fish price availability

A review of the 56 saved workbooks and 37 saved PDFs found ordinal week labels and did not establish exact daily boundaries. This phase uses the following calendar approximation for every month. [Ministry weekly archive](https://www.fisheries.gov.lk/statistics/weekly-fish-prices) · [Example wholesale bulletin](https://www.fisheries.gov.lk/media/weekly_prices/pdfs/2026/11/Oct_4th_week_2026_t45aY9T.pdf#page=1)

| Period | Assumed days |
| --- | --- |
| Week 1 | 1–7 |
| Week 2 | 8–14 |
| Week 3 | 15–21 |
| Week 4 | 22 through the last day of the month |

The forecast cutoff is one microsecond before the next period begins in `Asia/Colombo`. Every row stores the immediately preceding and following calendar labels and whether each is observed, missing, or outside the study. The JSON calendar includes all 96 expected periods, with zero fish records for absent periods. For example, September 2026 week 3 still points to September week 4, whose Ministry link serves an October bulletin. October week 1 has that same missing predecessor. December 2026 weeks 2–4 are unlisted.

Fish type normalization standardizes case and spacing. The original English and Sinhala names, source item number, source location, price token and other provenance remain available. The spacing-only Threadfin Bream forms collapse to one type. The archive reuses the Seer and squid/cuttlefish item numbers across variants, and the reports do not establish grade or product equivalence. `Seer (L)` and `Seer (Ni-L)` remain distinct, as do the squid/cuttlefish labels with and without `(Peeli)`. Blank prices, unavailable tokens, spreadsheet errors and source zeros remain blank numerically.

Publication dates are retained at day precision and compared with the assumed local cutoff date. Of the 92 observed reports, 79 have unknown exact dates and all 13 with exact dates were published after their assumed cutoffs. The forecasting scenario assumes a market participant can supply the current and historical fish prices at prediction time. These data do not establish a verified real-time forecasting backtest.

### Fuel and weather at the cutoff

- Fuel joins backward on `effective_date`, treated as the start of that date in Sri Lanka. The matched revision must be effective at or before the cutoff. The CSV retains the matched date and source IDs.
- Weather uses the latest seven consecutive local dates expected to be available under the Phase 3 schedule. Every day must have all three offshore regions, 24 valid hourly values per variable in each region, and a saved `nominal_available_after_utc` timestamp at or before the cutoff. The nominal schedule identifies the expected date slots, including any gaps. The actual eligibility check uses the saved timestamp directly, which already includes the approximately five-day delay.
- Each weather variable is averaged equally across the three regions per local day and then equally across those seven days. If any required region or day fails the checks, both weather values stay blank and the incomplete window is reported. The collector keeps the offshore points as geographical proxies. Historical release timestamps and reanalysis vintages remain unverified. [Phase 3 source and availability notes](#phase-3--historical-offshore-weather)

### Verification results

The integration preserved all 2,944 original fish rows, with 34 normalized fish types and 61 blank current prices. All 92 observed periods matched both fuel prices and a complete weather window. The weather dates used span 26 December 2024 through 1 December 2026. Validation found zero duplicate keys, future fuel matches, and weather observations beyond their eligible cutoffs. The JSON audit includes numeric summaries across the integrated fish rows.
