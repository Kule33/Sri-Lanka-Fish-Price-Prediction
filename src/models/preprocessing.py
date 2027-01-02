"""Validate the existing chronological inputs and define the baseline transformations."""

from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from src.preprocessing.feature_engineering import FEATURES, MODELLING_METADATA, TARGET
from src.preprocessing.split_dataset import BOUNDS


CATEGORICAL = "fish_type"
NUMERIC_FEATURES = FEATURES[1:]
PERIOD = "target_reporting_period"
PERIOD_PATTERN = r"[0-9]{4}-(0[1-9]|1[0-2])-W[1-4]"


def select_data(frame):
    """Return raw predictors, target and audit columns without changing row order."""
    return frame.loc[:, list(FEATURES)], frame[TARGET], frame.loc[:, list(MODELLING_METADATA)]


def validate_partition(frame, name):
    required = (*FEATURES, TARGET, *MODELLING_METADATA)
    missing = [column for column in required if column not in frame]
    if missing:
        raise ValueError(f"{name}: missing required columns: {', '.join(missing)}")
    if len(frame) < 2:
        raise ValueError(f"{name}: at least two observations are required")
    frame = frame.copy()
    missing = frame.loc[:, list(required)].isna().any()
    if missing.any():
        raise ValueError(f"{name}: missing values in {', '.join(missing.index[missing])}")
    if frame[CATEGORICAL].astype("string").str.strip().eq("").any():
        raise ValueError(f"{name}: blank fish type")
    for column in (*NUMERIC_FEATURES, TARGET):
        values = pd.to_numeric(frame[column], errors="coerce").astype(float)
        if not np.isfinite(values.to_numpy()).all():
            raise ValueError(f"{name}: {column} must contain finite numeric values")
        frame[column] = values
    if frame[TARGET].le(0).any():
        raise ValueError(f"{name}: target prices must be positive")
    for period in ("reporting_period", PERIOD):
        if not frame[period].astype("string").str.fullmatch(PERIOD_PATTERN).all():
            raise ValueError(f"{name}: invalid {period} labels")
        if frame.duplicated([CATEGORICAL, period]).any():
            raise ValueError(f"{name}: duplicate fish and {period} keys")
    if not frame[PERIOD].is_monotonic_increasing:
        raise ValueError(f"{name}: target periods must be ordered chronologically")
    return frame


def validate_partitions(train, validation):
    train = validate_partition(train, "train")
    validation = validate_partition(validation, "validation")
    if not set(train[PERIOD]).isdisjoint(validation[PERIOD]):
        raise ValueError("Training and validation target periods overlap")
    if train[PERIOD].max() >= validation[PERIOD].min():
        raise ValueError("Training target periods must precede validation periods")
    return train, validation


def load_partitions(split_dir):
    """Open only the two Phase 7 files and reject periods outside their Phase 6 ranges."""
    split_dir = Path(split_dir)
    train, validation = validate_partitions(
        pd.read_csv(split_dir / "train.csv"),
        pd.read_csv(split_dir / "validation.csv"),
    )
    for name, frame in (("train", train), ("validation", validation)):
        if not frame[PERIOD].between(*BOUNDS[name]).all():
            raise ValueError(f"{name}: target period is outside the Phase 6 partition range")
    return train, validation


def make_preprocessor():
    return ColumnTransformer([
        ("fish", OneHotEncoder(drop="first", handle_unknown="ignore", sparse_output=False), [CATEGORICAL]),
        ("numeric", StandardScaler(), list(NUMERIC_FEATURES)),
    ])
