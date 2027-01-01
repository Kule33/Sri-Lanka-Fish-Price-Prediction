from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import unittest

from src.preprocessing import prepare_weekly_data as weekly


def calendar(first, last):
    return {period.label: period for period in weekly.reporting_calendar(first, last)}


def fuel_revision(effective_date, diesel, kerosene):
    return {
        "effective_date": effective_date, "diesel_price": diesel, "kerosene_price": kerosene,
        "source_url": "", "source_record_ids": "", "effective_date_source_url": "",
    }


def weather_fixture(first, days):
    # In-memory test rows only. Each region's distinct value makes the average check visible.
    records = {}
    for offset in range(days):
        day = first + timedelta(days=offset)
        available = weekly.local_midnight(day + timedelta(days=6)).astimezone(UTC)
        for index, region in enumerate(weekly.REGIONS, 1):
            records[day, region] = {
                "available": available, "complete": True,
                "wave": Decimal(index), "wind": Decimal(10 * index),
            }
    return records


class ReportingCalendarTests(unittest.TestCase):
    def test_week_boundaries_and_leap_day(self):
        periods = calendar(date(2024, 2, 1), date(2024, 3, 1))
        for week, start, end in ((1, 1, 7), (2, 8, 14), (3, 15, 21), (4, 22, 29)):
            period = periods[f"2024-02-W{week}"]
            self.assertEqual((period.start.day, period.end.day), (start, end))
        self.assertEqual(periods["2024-02-W4"].cutoff.isoformat(), "2024-02-29T23:59:59.999999+05:30")
        self.assertEqual(periods["2024-03-W1"].start, date(2024, 3, 1))

    def test_month_and_year_transitions(self):
        periods = calendar(date(2025, 11, 1), date(2026, 1, 1))
        metadata = weekly.calendar_metadata(periods, periods)
        self.assertEqual(metadata["2025-11-W4"]["next_reporting_period"], "2025-12-W1")
        self.assertEqual(metadata["2025-12-W4"]["next_reporting_period"], "2026-01-W1")
        self.assertEqual(metadata["2026-01-W1"]["previous_reporting_period"], "2025-12-W4")
        cutoff = periods["2025-12-W4"].cutoff
        self.assertEqual(cutoff + timedelta(microseconds=1), weekly.local_midnight(date(2026, 1, 1)))

    def test_missing_period_is_not_skipped(self):
        periods = calendar(date(2026, 9, 1), date(2026, 10, 1))
        metadata = weekly.calendar_metadata(periods, {"2026-09-W3", "2026-10-W1"})
        self.assertEqual(metadata["2026-09-W3"]["next_reporting_period"], "2026-09-W4")
        self.assertEqual(metadata["2026-09-W3"]["next_period_status"], "missing")
        self.assertEqual(metadata["2026-10-W1"]["previous_period_status"], "missing")
        self.assertEqual(metadata["2026-09-W4"]["next_period_status"], "observed")
        self.assertEqual(metadata["2026-09-W1"]["previous_period_status"], "outside_study")

    def test_publication_flags(self):
        cutoff = calendar(date(2026, 9, 1), date(2026, 9, 1))["2026-09-W3"].cutoff
        self.assertEqual(weekly.publication_status("", cutoff), "unknown")
        self.assertEqual(weekly.publication_status("2026-09-21", cutoff), "on_or_before_cutoff")
        self.assertEqual(weekly.publication_status("2026-09-22", cutoff), "late")


class SourceIntegrationTests(unittest.TestCase):
    def test_fuel_revision_is_effective_at_local_midnight(self):
        midnight = weekly.local_midnight(date(2025, 5, 1))
        cutoffs = {
            "no_prior": weekly.local_midnight(date(2024, 11, 30)),
            "before": midnight - timedelta(microseconds=1),
            "effective": midnight.astimezone(UTC),
        }
        matches = weekly.match_fuel(cutoffs, [
            fuel_revision("2025-05-01", "274", "178"),
            fuel_revision("2024-12-01", "286", "188"),
        ])
        self.assertIsNone(matches["no_prior"]["fuel_effective_date"])
        self.assertEqual(matches["before"]["fuel_effective_date"], "2024-12-01")
        self.assertEqual(matches["effective"]["fuel_effective_date"], "2025-05-01")
        self.assertEqual(matches["effective"]["diesel_price"], Decimal("274"))

    def test_weather_marker_equal_to_cutoff_is_eligible(self):
        cutoff = datetime(2025, 1, 8, tzinfo=weekly.COLOMBO)
        weather = weather_fixture(date(2024, 12, 27), 7)
        summary, problems, used = weekly.weather_window(cutoff, weather)
        self.assertEqual(summary["weather_window_start_date"], "2024-12-27")
        self.assertEqual(summary["weather_window_end_date"], "2025-01-02")
        self.assertEqual(summary["weather_latest_nominal_available_utc"], cutoff.astimezone(UTC).isoformat())
        self.assertEqual(summary["average_wave_height"], Decimal("2"))
        self.assertEqual(summary["average_wind_speed"], Decimal("20"))
        self.assertEqual(len(used), 21)
        self.assertEqual(problems, [])

    def test_weather_gap_incomplete_day_and_late_marker_are_ineligible(self):
        cutoff = datetime(2025, 1, 8, tzinfo=weekly.COLOMBO)
        for problem in ("missing_region_day", "incomplete_region_day", "not_available_by_cutoff"):
            with self.subTest(problem=problem):
                weather = weather_fixture(date(2024, 12, 26), 8)
                slot = (date(2025, 1, 2), "eastern")
                if problem == "missing_region_day":
                    del weather[slot]
                elif problem == "incomplete_region_day":
                    weather[slot]["complete"] = False
                else:
                    weather[slot]["available"] += timedelta(microseconds=1)
                summary, problems, used = weekly.weather_window(cutoff, weather)
                self.assertEqual(summary["weather_window_end_date"], "2025-01-02")
                self.assertEqual(summary["weather_eligible_complete_day_count"], 6)
                self.assertIsNone(summary["average_wave_height"])
                self.assertIsNone(summary["average_wind_speed"])
                self.assertEqual(problems, [{"date": "2025-01-02", "regions": {"eastern": problem}}])
                self.assertEqual(used, [])

    def test_fish_labels_preserve_distinctions_and_missing_prices(self):
        self.assertEqual(weekly.normalize_fish_name("Threadfin  Bream"), "threadfin bream")
        self.assertNotEqual(weekly.normalize_fish_name("Seer (L)"), weekly.normalize_fish_name("Seer (Ni-L)"))
        self.assertEqual(weekly.normalize_fish_name("Squids /Cuttle fish(Peeli)"), "squids/cuttle fish (peeli)")
        self.assertNotEqual(weekly.normalize_fish_name("Indian Scad(L)"), weekly.normalize_fish_name("Indian Scad(S)"))
        for marker in ("", "N/A", "#DIV/0!", "0", "0.00"):
            self.assertIsNone(weekly.decimal_value(marker, zero_is_missing=True))


if __name__ == "__main__":
    unittest.main()
