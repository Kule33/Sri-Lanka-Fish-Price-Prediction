from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import joblib
import numpy as np
import pandas as pd
from sklearn.exceptions import NotFittedError

from src.models.evaluation import feature_ranges, grouped_metrics, prediction_table, regression_metrics
from src.models.preprocessing import load_partitions, make_preprocessor, select_data, validate_partitions
from src.models.train_linear_regression import preprocessing_report, save_and_verify, train_baseline


def fixture(period, forecast, labels, prices):
    rows = []
    for fish, price in zip(labels, prices, strict=True):
        rows.append({
            "fish_type": fish,
            "month": int(forecast[5:7]),
            "week_of_month": int(forecast[-1]),
            "current_price": price,
            "previous_week_price": price - 5,
            "rolling_mean_4": price - 3,
            "diesel_price": 272,
            "kerosene_price": 188,
            "average_wave_height": 1.25,
            "average_wind_speed": 20.0,
            "next_week_wholesale_price": price + 10,
            "year": 2026,
            "reporting_period": forecast,
            "target_reporting_period": period,
            "forecast_cutoff_local": "2026-04-30T23:59:59.999999+05:30",
        })
    return pd.DataFrame(rows)


class LinearRegressionBaselineTests(unittest.TestCase):
    def setUp(self):
        self.train = pd.concat([
            fixture("2026-04-W3", "2026-04-W2", ["anchovy", "marlins"], [200, 510]),
            fixture("2026-04-W4", "2026-04-W3", ["anchovy", "marlins"], [205, 500]),
        ], ignore_index=True)
        self.validation = fixture("2026-05-W1", "2026-04-W4", ["marlins", "sardinella"], [560, 800])
        self.validation.index = [41, 11]

    def test_exact_features_target_and_audit_are_selected(self):
        x, y, audit = select_data(self.train)
        self.assertEqual(x.columns.tolist(), [
            "fish_type", "month", "week_of_month", "current_price", "previous_week_price",
            "rolling_mean_4", "diesel_price", "kerosene_price", "average_wave_height", "average_wind_speed",
        ])
        self.assertEqual(y.name, "next_week_wholesale_price")
        self.assertEqual(audit.columns.tolist(), [
            "year", "reporting_period", "target_reporting_period", "forecast_cutoff_local",
        ])
        self.assertTrue(set(x.columns).isdisjoint(audit.columns))

    def test_missing_feature_target_and_audit_columns_are_rejected(self):
        for column in ["diesel_price", "next_week_wholesale_price", "target_reporting_period"]:
            with self.subTest(column=column):
                with self.assertRaisesRegex(ValueError, f"missing required columns: {column}"):
                    validate_partitions(self.train.drop(columns=column), self.validation)

    def test_invalid_numeric_and_nonpositive_targets_are_rejected(self):
        for value in ["invalid", float("inf"), None]:
            with self.subTest(value=value):
                train = self.train.astype({"diesel_price": "object"})
                train.loc[0, "diesel_price"] = value
                with self.assertRaisesRegex(ValueError, "diesel_price"):
                    validate_partitions(train, self.validation)
        with self.assertRaisesRegex(ValueError, "target prices must be positive"):
            validate_partitions(self.train.assign(next_week_wholesale_price=0), self.validation)

    def test_duplicates_overlap_and_reverse_chronology_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_partitions(pd.concat([self.train.iloc[:1], self.train]), self.validation)
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate_partitions(self.train, self.train.iloc[-2:])
        with self.assertRaisesRegex(ValueError, "must precede"):
            validate_partitions(self.validation, self.train)

    def test_loader_opens_only_training_and_validation_files(self):
        directory = Path("sample") / "splits"
        fixtures = {directory / "train.csv": self.train, directory / "validation.csv": self.validation}
        with patch("src.models.preprocessing.pd.read_csv", side_effect=fixtures.__getitem__) as read:
            train, validation = load_partitions(directory)
        self.assertEqual((len(train), len(validation)), (4, 2))
        self.assertEqual(read.call_args_list, [call(directory / "train.csv"), call(directory / "validation.csv")])

    def test_preprocessing_cannot_transform_before_fit(self):
        x, _, _ = select_data(self.validation)
        with self.assertRaises(NotFittedError):
            make_preprocessor().transform(x)

    def test_training_only_categories_means_scales_and_feature_count(self):
        pipeline = train_baseline(self.train)
        preprocessor = pipeline.named_steps["preprocessing"]
        report = preprocessing_report(pipeline, self.train, self.validation)
        self.assertEqual(report["unseen_validation_categories"], ["sardinella"])
        self.assertEqual(report["reference_category"], "anchovy")
        self.assertEqual(report["encoded_categorical_feature_names"], ["fish__fish_type_marlins"])
        self.assertEqual(report["transformed_feature_count"], 10)
        self.assertEqual(report["scaler_training_rows"], 4)
        scaler = preprocessor.named_transformers_["numeric"]
        raw_training = select_data(self.train)[0].drop(columns="fish_type")
        np.testing.assert_allclose(scaler.mean_, raw_training.mean())
        np.testing.assert_allclose(scaler.var_, raw_training.var(ddof=0))
        self.assertNotEqual(scaler.mean_[2], self.validation["current_price"].mean())
        x, _, _ = select_data(self.validation)
        with self.assertWarnsRegex(UserWarning, "unknown categories"):
            transformed = preprocessor.transform(x)
        self.assertEqual(transformed.shape, (2, 10))
        np.testing.assert_array_equal(transformed[:, 0], [1, 0])
        with self.assertWarnsRegex(UserWarning, "unknown categories"):
            self.assertEqual(pipeline.predict(x).shape, (2,))

    def test_predictions_align_positionally_and_negative_values_are_retained(self):
        table = prediction_table(self.validation, [1000, -10])
        self.assertEqual(table.index.tolist(), [41, 11])
        self.assertEqual(table["actual_price"].tolist(), [570, 810])
        self.assertEqual(table["predicted_price"].tolist(), [1000, -10])
        self.assertEqual(table["prediction_error"].tolist(), [430, -820])
        self.assertEqual(regression_metrics(table)["negative_predictions"], 1)
        with self.assertRaisesRegex(ValueError, "one finite prediction per input row"):
            prediction_table(self.validation, [1000])

    def test_mae_rmse_r2_and_group_summaries(self):
        frame = self.validation.assign(next_week_wholesale_price=[10, 30])
        table = prediction_table(frame, [14, 22])
        metrics = regression_metrics(table)
        self.assertAlmostEqual(metrics["mae"], 6)
        self.assertAlmostEqual(metrics["rmse"], np.sqrt(40))
        self.assertAlmostEqual(metrics["r2"], 0.6)
        self.assertAlmostEqual(metrics["mean_signed_error"], -2)
        self.assertAlmostEqual(metrics["median_absolute_error"], 6)
        self.assertAlmostEqual(metrics["max_absolute_error"], 8)
        fish = grouped_metrics(table, "fish_type").set_index("fish_type")
        self.assertEqual(fish["observations"].tolist(), [1, 1])
        self.assertEqual(fish.loc["sardinella", "rmse"], 8)

    def test_range_counts_keep_rows_and_periods_distinct(self):
        summary, outside = feature_ranges(self.train, self.validation)
        self.assertEqual(outside.index.tolist(), [41, 11])
        self.assertEqual(summary.loc["current_price", "validation_rows_above"], 2)
        self.assertEqual(summary.loc["current_price", "validation_periods_with_outside_rows"], 1)

    def test_pipeline_reload_preserves_raw_input_predictions_and_repeat_fit(self):
        x, _, _ = select_data(self.train)
        pipeline = train_baseline(self.train)
        expected = pipeline.predict(x)
        np.testing.assert_allclose(train_baseline(self.train).predict(x), expected, atol=1e-10, rtol=0)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.joblib"
            self.assertEqual(save_and_verify(pipeline, path, x, expected), 0)
            restored = joblib.load(path)
            self.assertEqual(list(restored.named_steps), ["preprocessing", "regression"])
            np.testing.assert_allclose(restored.predict(x), expected, atol=1e-10, rtol=0)


if __name__ == "__main__":
    unittest.main()
