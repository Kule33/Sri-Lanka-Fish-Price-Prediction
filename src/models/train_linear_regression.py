"""Train, evaluate and save the single Phase 7 ordinary least squares baseline."""

from hashlib import sha256
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import Pipeline

from .evaluation import feature_ranges, grouped_metrics, prediction_table, regression_metrics
from .preprocessing import (
    CATEGORICAL, FEATURES, MODELLING_METADATA, NUMERIC_FEATURES, PERIOD, TARGET,
    load_partitions, make_preprocessor, select_data,
)
from .visualization import save_figures


ROOT = Path(__file__).resolve().parents[2]
PREFIX = "linear_regression"
MODEL_PATH = Path("models/linear_regression_pipeline.joblib")
RESULTS_PATH = Path("reports/results")
FIGURES_PATH = Path("reports/figures/linear_regression")
RELOAD_ATOL = 1e-10


def train_baseline(train):
    predictors, target, _ = select_data(train)
    pipeline = Pipeline([("preprocessing", make_preprocessor()), ("regression", LinearRegression())])
    return pipeline.fit(predictors, target)


def preprocessing_report(pipeline, train, validation):
    preprocessor = pipeline.named_steps["preprocessing"]
    encoder = preprocessor.named_transformers_["fish"]
    scaler = preprocessor.named_transformers_["numeric"]
    categories = encoder.categories_[0]
    training_values = train[list(NUMERIC_FEATURES)].to_numpy()
    np.testing.assert_array_equal(categories, np.sort(train[CATEGORICAL].unique()))
    np.testing.assert_allclose(scaler.mean_, training_values.mean(axis=0), rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(scaler.var_, training_values.var(axis=0), rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(np.asarray(scaler.n_samples_seen_), len(train))
    names = preprocessor.get_feature_names_out()
    categorical_names = preprocessor.get_feature_names_out()[preprocessor.output_indices_["fish"]]
    return {
        "raw_feature_count": len(FEATURES),
        "original_training_fish_categories": len(categories),
        "encoded_categorical_feature_count": len(categorical_names),
        "transformed_feature_count": len(names),
        "encoded_categorical_feature_names": categorical_names.tolist(),
        "transformed_feature_names": names.tolist(),
        "reference_category": str(categories[int(encoder.drop_idx_[0])]),
        "unseen_validation_categories": sorted(set(validation[CATEGORICAL]) - set(categories)),
        "training_only_fit_verified": True,
        "scaler_training_rows": len(train),
        "numerical_training_mean": dict(zip(NUMERIC_FEATURES, scaler.mean_.tolist(), strict=True)),
        "numerical_training_population_standard_deviation": dict(
            zip(NUMERIC_FEATURES, np.sqrt(scaler.var_).tolist(), strict=True)
        ),
    }


def save_and_verify(pipeline, path, predictors, expected):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp_dir:
        pending = Path(temp_dir) / path.name
        joblib.dump(pipeline, pending)
        restored = joblib.load(pending)
        reloaded_predictions = restored.predict(predictors)
        np.testing.assert_allclose(reloaded_predictions, expected, rtol=0, atol=RELOAD_ATOL)
        pending.replace(path)
    return float(np.max(np.abs(reloaded_predictions - expected)))


def coefficient_table(pipeline):
    preprocessor = pipeline.named_steps["preprocessing"]
    names = preprocessor.get_feature_names_out()
    values = pipeline.named_steps["regression"].coef_
    return pd.DataFrame({
        "feature": names,
        "coefficient": values,
        "absolute_coefficient": np.abs(values),
        "kind": np.where(np.char.startswith(names.astype(str), "fish__"), "categorical", "standardized_numerical"),
    })


def evaluate_and_save(root, train, validation, pipeline):
    validation_x, _, _ = select_data(validation)
    train_x, _, _ = select_data(train)
    train_predictions = prediction_table(train, pipeline.predict(train_x))
    validation_values = pipeline.predict(validation_x)
    validation_predictions = prediction_table(validation, validation_values)
    metrics = {
        "train": regression_metrics(train_predictions),
        "validation": regression_metrics(validation_predictions),
    }
    ranges, outside = feature_ranges(train, validation)
    validation_predictions["outside_training_range_features"] = [
        ", ".join(outside.columns[flags]) for flags in outside.to_numpy()
    ]
    fish = grouped_metrics(validation_predictions, CATEGORICAL).sort_values(
        ["mae", CATEGORICAL], ascending=[False, True]
    )
    period = grouped_metrics(validation_predictions, PERIOD)
    monthly = grouped_metrics(
        validation_predictions.assign(target_month=validation_predictions[PERIOD].str[:7]), "target_month"
    )
    coefficients = coefficient_table(pipeline)
    correlation = train[list(NUMERIC_FEATURES)].corr()
    regression = pipeline.named_steps["regression"]
    prep = preprocessing_report(pipeline, train, validation)
    model_path = root / MODEL_PATH
    reload_difference = save_and_verify(pipeline, model_path, validation_x, validation_values)

    summary = {
        "primary_metric": "mae",
        "price_unit": "LKR/kg",
        "prediction_error_definition": "predicted_price - actual_price",
        "model": "LinearRegression (ordinary least squares, default parameters)",
        "inputs": list(FEATURES),
        "target": TARGET,
        "audit_columns": list(MODELLING_METADATA),
        "partitions": {
            name: {
                "shape": list(frame.shape),
                "fish_types": int(frame[CATEGORICAL].nunique()),
                "target_periods": int(frame[PERIOD].nunique()),
                "target_period_range": [frame[PERIOD].min(), frame[PERIOD].max()],
                "source_sha256": sha256((root / "data" / "splits" / f"{name}.csv").read_bytes()).hexdigest(),
            }
            for name, frame in (("train", train), ("validation", validation))
        },
        "preprocessing": prep,
        "metrics": metrics,
        "validation_minus_training": {
            key: metrics["validation"][key] - metrics["train"][key] for key in ("mae", "rmse", "r2")
        },
        "validation_monthly": monthly.to_dict(orient="records"),
        "feature_ranges": ranges.reset_index().to_dict(orient="records"),
        "validation_rows_outside_any_numeric_range": int(outside.any(axis=1).sum()),
        "training_numeric_pearson_correlations": json.loads(correlation.to_json(double_precision=15)),
        "intercept": float(regression.intercept_),
        "regression_rank": int(regression.rank_),
        "serialization": {
            "path": MODEL_PATH.as_posix(),
            "absolute_tolerance": RELOAD_ATOL,
            "relative_tolerance": 0.0,
            "max_absolute_prediction_difference": reload_difference,
        },
        "versions": {
            "python": platform.python_version(), "scikit_learn": sklearn.__version__,
            "joblib": joblib.__version__, "pandas": pd.__version__, "numpy": np.__version__,
        },
    }
    results = root / RESULTS_PATH
    results.mkdir(parents=True, exist_ok=True)
    outputs = {
        "metrics": pd.DataFrame.from_dict(metrics, orient="index").rename_axis("dataset").reset_index(),
        "validation_predictions": validation_predictions,
        "fish_metrics": fish,
        "period_metrics": period,
        "coefficients": coefficients,
    }
    for name, frame in outputs.items():
        frame.to_csv(results / f"{PREFIX}_{name}.csv", index=False, lineterminator="\n")
    (results / f"{PREFIX}_metrics.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )
    save_figures(root / FIGURES_PATH, validation_predictions, metrics, fish, period, coefficients)
    return summary


def main():
    train, validation = load_partitions(ROOT / "data" / "splits")
    summary = evaluate_and_save(ROOT, train, validation, train_baseline(train))
    for name, scores in summary["metrics"].items():
        print(f"{name}: MAE {scores['mae']:.2f} LKR/kg, RMSE {scores['rmse']:.2f} LKR/kg, R2 {scores['r2']:.4f}")
    print(f"Model saved to {MODEL_PATH.as_posix()}")
    print(f"Maximum reload difference: {summary['serialization']['max_absolute_prediction_difference']:.3g} LKR/kg")


if __name__ == "__main__":
    main()
