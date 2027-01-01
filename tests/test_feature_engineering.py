from decimal import Decimal
import unittest

from src.preprocessing import feature_engineering as features


def fish_row(period, price, fish_type="anchovy", item=14):
    # Small in-memory fixtures for calendar behavior. No source data is written.
    return {
        "reporting_period": period, "month": str(int(period[5:7])), "week_of_month": period[-1],
        "fish_type": fish_type, "source_item_number": item, "current_price": str(price),
        "diesel_price": "286", "kerosene_price": "183", "average_wave_height": "1.2", "average_wind_speed": "17",
    }


def by_key(rows):
    study, slots = features.reporting_schedule()
    engineered, checks = features.engineer_prices(rows, study, slots)
    if any(checks.values()):
        raise AssertionError(f"An engineered price failed its calendar check: {checks}")
    return {(row["fish_type"], row["reporting_period"]): row for row in engineered}


class PriceFeatureTests(unittest.TestCase):
    def test_previous_price_rolling_average_and_next_price(self):
        rows = [
            fish_row("2025-01-W1", 100), fish_row("2025-01-W2", 110),
            fish_row("2025-01-W3", 120), fish_row("2025-01-W4", 130),
            fish_row("2025-02-W1", 140),
        ]
        values = by_key(list(reversed(rows)))
        result = values["anchovy", "2025-01-W4"]
        self.assertEqual(result["previous_week_price"], Decimal("120"))
        self.assertEqual(result["rolling_mean_4"], Decimal("115"))
        self.assertEqual(result[features.TARGET], Decimal("140"))
        self.assertEqual(result["target_reporting_period"], "2025-02-W1")
        self.assertEqual(result["eligible_for_modelling"], "true")
        first = values["anchovy", "2025-01-W1"]
        self.assertIsNone(first["previous_week_price"])
        self.assertIn("2024-12-W4=outside_study", first["rolling_missing_inputs"])

    def test_missing_price_is_not_replaced_by_an_older_price(self):
        result = by_key([
            fish_row("2025-01-W1", 100), fish_row("2025-01-W2", 110),
            fish_row("2025-01-W3", ""), fish_row("2025-01-W4", 130), fish_row("2025-02-W1", 140),
        ])
        before = result["anchovy", "2025-01-W2"]
        after = result["anchovy", "2025-01-W4"]
        self.assertIsNone(before[features.TARGET])
        self.assertEqual(before["target_price_status"], "missing_price")
        self.assertIsNone(after["previous_week_price"])
        self.assertIsNone(after["rolling_mean_4"])
        self.assertIn("2025-01-W3=missing_price", after["rolling_missing_inputs"])
        self.assertEqual(after[features.TARGET], Decimal("140"))
        self.assertEqual(after["eligible_for_modelling"], "false")

    def test_a_missing_reporting_period_does_not_shift_lag_or_target(self):
        result = by_key([
            fish_row("2026-09-W1", 110), fish_row("2026-09-W2", 115), fish_row("2026-09-W3", 120),
            fish_row("2026-10-W1", 130), fish_row("2026-10-W2", 140),
            fish_row("2026-10-W3", 145), fish_row("2026-10-W4", 150),
        ])
        before = result["anchovy", "2026-09-W3"]
        after = result["anchovy", "2026-10-W1"]
        self.assertEqual(before["target_reporting_period"], "2026-09-W4")
        self.assertIsNone(before[features.TARGET])
        self.assertEqual(before["target_price_status"], "missing_reporting_period")
        self.assertIsNone(after["previous_week_price"])
        self.assertIsNone(result["anchovy", "2026-10-W3"]["rolling_mean_4"])
        self.assertEqual(result["anchovy", "2026-10-W4"]["rolling_mean_4"], Decimal("141.25"))

    def test_four_period_window_crosses_a_year_boundary(self):
        result = by_key([
            fish_row("2025-12-W1", 100), fish_row("2025-12-W2", 200), fish_row("2025-12-W3", 300),
            fish_row("2025-12-W4", 400), fish_row("2026-01-W1", 500),
        ])
        self.assertEqual(result["anchovy", "2025-12-W4"][features.TARGET], Decimal("500"))
        first = result["anchovy", "2026-01-W1"]
        self.assertEqual(first["previous_week_price"], Decimal("400"))
        self.assertEqual(first["rolling_start_reporting_period"], "2025-12-W2")
        self.assertEqual(first["rolling_mean_4"], Decimal("350"))

    def test_different_grades_with_the_same_item_stay_separate(self):
        result = by_key([
            fish_row("2025-01-W1", 1000, "seer (l)", 1),
            fish_row("2025-01-W2", 1800, "seer (ni-l)", 1),
            fish_row("2025-01-W3", 1100, "seer (l)", 1),
            fish_row("2025-01-W4", 1250, "seer (l)", 1),
        ])
        large = result["seer (l)", "2025-01-W1"]
        self.assertIsNone(large[features.TARGET])
        self.assertEqual(large["target_price_status"], "fish_type_absent")
        self.assertIsNone(result["seer (l)", "2025-01-W3"]["previous_week_price"])
        self.assertIsNone(result["seer (l)", "2025-01-W4"]["rolling_mean_4"])
        self.assertIsNone(result["seer (ni-l)", "2025-01-W2"]["previous_week_price"])

    def test_changing_a_future_price_changes_the_target_only(self):
        history = [fish_row(f"2025-01-W{week}", 100 + week) for week in range(1, 5)]
        base = by_key(history + [fish_row("2025-02-W1", 120)])["anchovy", "2025-01-W4"]
        revised = by_key(history + [fish_row("2025-02-W1", 900)])["anchovy", "2025-01-W4"]
        self.assertEqual([base[name] for name in features.FEATURES], [revised[name] for name in features.FEATURES])
        self.assertEqual(base[features.TARGET], Decimal("120"))
        self.assertEqual(revised[features.TARGET], Decimal("900"))

    def test_future_fuel_and_weather_markers_are_flagged(self):
        row = fish_row("2025-01-W1", 100) | {
            "forecast_cutoff_local": "2025-01-07T23:59:59.999999+05:30",
            "fuel_effective_date": "2025-01-08",
            "weather_window_start_date": "2024-12-26", "weather_window_end_date": "2025-01-01",
            "weather_latest_nominal_available_utc": "2025-01-07T18:30:00+00:00",
            "weather_eligible_complete_day_count": "7", "weather_status": "complete",
        }
        checks = features.check_fuel_and_weather([row])
        self.assertEqual(checks["fuel_effective_after_cutoff"], 1)
        self.assertEqual(checks["weather_available_after_cutoff"], 1)
        row["fuel_effective_date"] = "2025-01-07"
        row["weather_latest_nominal_available_utc"] = "2025-01-07T18:29:59.999999+00:00"
        self.assertFalse(any(features.check_fuel_and_weather([row]).values()))


if __name__ == "__main__":
    unittest.main()
