"""Evaluate aligned price predictions and compare raw input ranges."""

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error

from .preprocessing import CATEGORICAL, NUMERIC_FEATURES, PERIOD, TARGET


def prediction_table(frame, predictions):
    predictions = np.asarray(predictions, dtype=float)
    if predictions.shape != (len(frame),) or not np.isfinite(predictions).all():
        raise ValueError("Expected one finite prediction per input row")
    result = frame[["reporting_period", PERIOD, CATEGORICAL, "current_price", TARGET]].copy()
    result = result.rename(columns={TARGET: "actual_price"})
    result["predicted_price"] = predictions
    result["prediction_error"] = result["predicted_price"] - result["actual_price"]
    result["absolute_error"] = result["prediction_error"].abs()
    return result


def regression_metrics(table):
    actual, predicted = table["actual_price"], table["predicted_price"]
    return {
        "observations": len(table),
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(root_mean_squared_error(actual, predicted)),
        "r2": float(r2_score(actual, predicted)),
        "mean_signed_error": float(table["prediction_error"].mean()),
        "max_absolute_error": float(table["absolute_error"].max()),
        "median_absolute_error": float(table["absolute_error"].median()),
        "negative_predictions": int(predicted.lt(0).sum()),
    }


def grouped_metrics(table, key):
    rows = []
    for label, group in table.groupby(key, sort=True, dropna=False):
        actual, predicted = group["actual_price"], group["predicted_price"]
        rows.append({
            key: label,
            "observations": len(group),
            "mean_actual_price": actual.mean(),
            "mean_predicted_price": predicted.mean(),
            "mae": mean_absolute_error(actual, predicted),
            "rmse": root_mean_squared_error(actual, predicted),
            "mean_signed_error": group["prediction_error"].mean(),
        })
    return pd.DataFrame(rows)


def feature_ranges(train, validation):
    numeric = list(NUMERIC_FEATURES)
    train_numeric, validation_numeric = train[numeric], validation[numeric]
    minimum, maximum = train_numeric.min(), train_numeric.max()
    below, above = validation_numeric.lt(minimum), validation_numeric.gt(maximum)
    outside = below | above
    summary = pd.DataFrame({
        "training_min": minimum,
        "training_max": maximum,
        "validation_min": validation_numeric.min(),
        "validation_max": validation_numeric.max(),
        "validation_rows_below": below.sum(),
        "validation_rows_above": above.sum(),
        "validation_rows_outside": outside.sum(),
        "validation_periods_with_outside_rows": (
            outside.groupby(validation[PERIOD], sort=True).any().sum()
        ),
    }).rename_axis("feature")
    return summary, outside
