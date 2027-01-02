"""Create the Phase 7 validation and coefficient figures."""

from calendar import month_abbr

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
import numpy as np
import seaborn as sns

from .preprocessing import CATEGORICAL, PERIOD


BLUE, TEAL, OCHRE, SLATE = "#254d70", "#177b76", "#ac6027", "#52657a"
PRICE = "LKR/kg"


def save_figures(directory, predictions, metrics, fish, period, coefficients):
    directory.mkdir(parents=True, exist_ok=True)
    style = {
        "axes.spines.top": False, "axes.spines.right": False, "grid.color": "#e4e9ef",
        "grid.linewidth": 0.7, "axes.titleweight": "bold", "axes.labelsize": 11,
    }
    with sns.axes_style("whitegrid", style), plt.rc_context(style | {"font.family": "DejaVu Sans"}):
        plot_predictions(directory, predictions)
        plot_metrics(directory, metrics)
        plot_group_errors(directory, fish, period)
        plot_trends(directory, predictions, period[PERIOD].tolist())
        plot_coefficients(directory, coefficients)


def save(fig, directory, filename):
    fig.savefig(directory / filename, dpi=300, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def plot_predictions(directory, predictions):
    actual = predictions["actual_price"]
    predicted = predictions["predicted_price"]
    residual = predictions["prediction_error"]
    lo, hi = min(actual.min(), predicted.min()), max(actual.max(), predicted.max())
    padding = (hi - lo) * 0.04
    bounds = (lo - padding, hi + padding)
    fig, ax = plt.subplots(figsize=(6.4, 6.1), layout="constrained")
    ax.scatter(actual, predicted, color=BLUE, alpha=0.58, s=21, linewidths=0)
    ax.plot(bounds, bounds, "--", color=OCHRE, linewidth=1.3, label="Ideal prediction")
    ax.set(xlim=bounds, ylim=bounds, aspect="equal", title="Validation actual and predicted prices",
           xlabel=f"Actual price ({PRICE})", ylabel=f"Predicted price ({PRICE})")
    ax.legend(frameon=False)
    save(fig, directory, "01_actual_vs_predicted.png")

    fig, ax = plt.subplots(figsize=(8.2, 4.4), layout="constrained")
    sns.histplot(residual, bins="auto", ax=ax, color=BLUE, edgecolor="white")
    ax.axvline(0, linestyle="--", color=OCHRE, linewidth=1.4, label="Zero error")
    ax.set(title="Distribution of validation prediction errors", xlabel=f"Predicted minus actual ({PRICE})",
           ylabel="Validation observations")
    ax.legend(frameon=False)
    save(fig, directory, "02_residual_distribution.png")

    fig, ax = plt.subplots(figsize=(8.2, 4.4), layout="constrained")
    ax.scatter(predicted, residual, color=TEAL, alpha=0.65, s=23, linewidths=0)
    ax.axhline(0, linestyle="--", color=OCHRE, linewidth=1.4, label="Zero error")
    ax.set(title="Validation residuals by predicted price", xlabel=f"Predicted price ({PRICE})",
           ylabel=f"Predicted minus actual ({PRICE})")
    ax.legend(frameon=False)
    save(fig, directory, "03_residuals_vs_predicted.png")


def plot_metrics(directory, metrics):
    fig, (errors, fit) = plt.subplots(1, 2, figsize=(8.8, 4.2), layout="constrained")
    positions = np.arange(2)
    partitions = ("train", "validation")
    for name, offset, color in (("mae", -0.18, BLUE), ("rmse", 0.18, TEAL)):
        bars = errors.bar(positions + offset, [metrics[key][name] for key in partitions], width=0.33,
                          color=color, label=name.upper())
        errors.bar_label(bars, fmt="%.1f", padding=3)
    errors.set_xticks(positions, ["Training", "Validation"])
    errors.set(title="Prediction error", ylabel=f"Error ({PRICE})",
               ylim=(0, max(metrics[key]["rmse"] for key in partitions) * 1.27))
    errors.legend(frameon=False, loc="upper center", ncol=2)
    scores = [metrics[key]["r2"] for key in partitions]
    fit.axhline(0, color=SLATE, linewidth=0.8)
    fit.bar_label(fit.bar(positions, scores, width=0.50, color=[BLUE, TEAL]), fmt="%.3f", padding=3)
    fit.set_xticks(positions, ["Training", "Validation"])
    fit.set(title="Coefficient of determination", ylabel="R²", ylim=(min(0, *scores) - 0.10, 1.08))
    save(fig, directory, "04_training_validation_metrics.png")


def period_labels(periods):
    return [f"{month_abbr[int(period[5:7])]} {period[8:]}" for period in periods]


def plot_group_errors(directory, fish, period):
    fig, ax = plt.subplots(figsize=(8.7, 10.3), layout="constrained")
    ax.barh(fish[CATEGORICAL], fish["mae"], color=BLUE)
    ax.invert_yaxis()
    ax.set(title="Validation MAE by fish type", xlabel=f"Mean absolute error ({PRICE})", ylabel="Fish type")
    save(fig, directory, "05_mae_by_fish_type.png")

    fig, ax = plt.subplots(figsize=(9.4, 4.4), layout="constrained")
    positions = np.arange(len(period))
    ax.bar(positions, period["mae"], color=TEAL, width=0.66)
    ax.set_xticks(positions, period_labels(period[PERIOD]))
    ax.set(title="Validation MAE by target reporting period", xlabel="Target reporting period (2026)",
           ylabel=f"Mean absolute error ({PRICE})")
    save(fig, directory, "06_mae_by_reporting_period.png")


def plot_trends(directory, predictions, periods):
    selected = ["sardinella", "skipjack tuna", "rock fish (l)"]
    fig, axes = plt.subplots(len(selected), 1, figsize=(10.1, 7.8), sharex=True, layout="constrained")
    positions = np.arange(len(periods))
    for ax, fish_type in zip(axes, selected, strict=True):
        rows = predictions.loc[predictions[CATEGORICAL].eq(fish_type)].set_index(PERIOD).reindex(periods)
        ax.plot(positions, rows["actual_price"], color=BLUE, marker="o", linewidth=1.7, label="Actual")
        ax.plot(positions, rows["predicted_price"], color=OCHRE, linestyle="--", marker=".", linewidth=1.7,
                label="Predicted")
        ax.set(title=fish_type.capitalize(), ylabel=f"Price ({PRICE})")
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    axes[0].legend(frameon=False, ncol=2, loc="upper left")
    axes[-1].set_xticks(positions, period_labels(periods))
    axes[-1].set_xlabel("Target reporting period (2026)")
    fig.suptitle("Actual and predicted prices for three fish types", fontweight="bold")
    save(fig, directory, "07_actual_predicted_price_trends.png")


def plot_coefficients(directory, coefficients):
    fish = coefficients.loc[coefficients["kind"].eq("categorical")].sort_values("coefficient")
    numeric = coefficients.loc[coefficients["kind"].eq("standardized_numerical")].sort_values("coefficient")
    fig, (left, right) = plt.subplots(1, 2, figsize=(12.5, 10.4), layout="constrained")
    for ax, rows, labels, title, xlabel in (
        (left, fish, fish["feature"].str.removeprefix("fish__fish_type_"), "Fish type coefficients",
         f"Change versus reference type ({PRICE})"),
        (right, numeric, numeric["feature"].str.removeprefix("numeric__").str.replace("_", " ").str.capitalize(),
         "Standardized numerical coefficients", f"Change per training standard deviation ({PRICE})"),
    ):
        ax.barh(labels, rows["coefficient"], color=np.where(rows["coefficient"].ge(0), TEAL, OCHRE))
        ax.axvline(0, color=SLATE, linewidth=1)
        ax.set(title=title, xlabel=xlabel)
    save(fig, directory, "08_linear_regression_coefficients.png")
