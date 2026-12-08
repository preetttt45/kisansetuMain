import os
import joblib
import duckdb
import numpy as np
import pandas as pd

from xgboost import XGBRegressor
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import OneHotEncoder
from sklearn.pipeline import Pipeline
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

DATA_PATH = "dataset/processed/haryana_price_training.parquet"
MODEL_PATH = "models/haryana_crop_price_model.joblib"

GROUP_COLS = [
    "Commodity", "District", "Market", "Variety", "Grade"
]

CAT_COLS = GROUP_COLS

NUM_COLS = [
    "year", "month", "day", "day_of_year",
    "month_sin", "month_cos",
    "lag_1", "lag_7", "lag_30",
    "rolling_7_mean", "rolling_30_mean",
    "rolling_7_min", "rolling_7_max",
    "price_change_7_pct",
    "crop_rolling_7_mean",
    "crop_rolling_30_mean",
    "market_rolling_7_mean",
    "market_rolling_30_mean"
]

print("Loading Haryana historical data...")

con = duckdb.connect()
df = con.execute(f"""
    SELECT *
    FROM read_parquet('{DATA_PATH}')
    ORDER BY Commodity, District, Market, Variety, Grade, Arrival_Date
""").fetchdf()
con.close()

df["Arrival_Date"] = pd.to_datetime(df["Arrival_Date"])

print("Creating historical price features...")

grouped = df.groupby(GROUP_COLS, sort=False)["Modal_Price"]

# Previous available prices
df["lag_1"] = grouped.shift(1)
df["lag_7"] = grouped.shift(7)
df["lag_30"] = grouped.shift(30)

# Historical rolling statistics (past observations only)
df["rolling_7_mean"] = grouped.transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).mean()
)

df["rolling_30_mean"] = grouped.transform(
    lambda s: s.shift(1).rolling(30, min_periods=1).mean()
)

df["rolling_7_min"] = grouped.transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).min()
)

df["rolling_7_max"] = grouped.transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).max()
)

# Price change compared with previous 7 available observations
df["price_change_7_pct"] = (
    (df["lag_1"] - df["lag_7"]) / df["lag_7"]
) * 100



df["year"] = df["Arrival_Date"].dt.year
df["month"] = df["Arrival_Date"].dt.month
df["day"] = df["Arrival_Date"].dt.day
df["day_of_year"] = df["Arrival_Date"].dt.dayofyear

df["month_sin"] = np.sin(2 * np.pi * df["month"] / 12)
df["month_cos"] = np.cos(2 * np.pi * df["month"] / 12)



# Crop-level daily price trends
crop_daily = (
    df.groupby(["Commodity", "Arrival_Date"], as_index=False)["Modal_Price"]
    .mean()
    .sort_values(["Commodity", "Arrival_Date"])
)

crop_grouped = crop_daily.groupby("Commodity")["Modal_Price"]

crop_daily["crop_rolling_7_mean"] = crop_grouped.transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).mean()
)

crop_daily["crop_rolling_30_mean"] = crop_grouped.transform(
    lambda s: s.shift(1).rolling(30, min_periods=1).mean()
)

df = df.merge(
    crop_daily[
        ["Commodity", "Arrival_Date",
         "crop_rolling_7_mean", "crop_rolling_30_mean"]
    ],
    on=["Commodity", "Arrival_Date"],
    how="left",
    validate="many_to_one"
)

# Market-level daily price trends
market_daily = (
    df.groupby(
        ["Commodity", "Market", "Arrival_Date"],
        as_index=False
    )["Modal_Price"]
    .mean()
    .sort_values(["Commodity", "Market", "Arrival_Date"])
)

market_grouped = market_daily.groupby(
    ["Commodity", "Market"]
)["Modal_Price"]

market_daily["market_rolling_7_mean"] = market_grouped.transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).mean()
)

market_daily["market_rolling_30_mean"] = market_grouped.transform(
    lambda s: s.shift(1).rolling(30, min_periods=1).mean()
)

df = df.merge(
    market_daily[
        ["Commodity", "Market", "Arrival_Date",
         "market_rolling_7_mean", "market_rolling_30_mean"]
    ],
    on=["Commodity", "Market", "Arrival_Date"],
    how="left",
    validate="many_to_one"
)

df = df.dropna(subset=["lag_1"]).copy()

print("Total usable records:", len(df))

# Chronological 80:20 split
dates = np.sort(df["Arrival_Date"].unique())
split_index = int(len(dates) * 0.80)
split_date = dates[split_index]

train = df[df["Arrival_Date"] < split_date]
test = df[df["Arrival_Date"] >= split_date]

X_train = train[CAT_COLS + NUM_COLS]
y_train = train["Modal_Price"]

X_test = test[CAT_COLS + NUM_COLS]
y_test = test["Modal_Price"]

print("Training records:", len(train))
print("Testing records:", len(test))
print("Test period starts:", split_date)

preprocessor = ColumnTransformer(
    transformers=[
        (
            "categories",
            OneHotEncoder(
                handle_unknown="ignore",
                min_frequency=10
            ),
            CAT_COLS
        ),
        ("numbers", "passthrough", NUM_COLS)
    ]
)

model = XGBRegressor(
    n_estimators=500,
    max_depth=5,
    learning_rate=0.03,
    subsample=0.85,
    colsample_bytree=0.85,
    min_child_weight=5,
    reg_alpha=0.1,
    reg_lambda=2,
    objective="reg:squarederror",
    tree_method="hist",
    n_jobs=-1,
    random_state=42
)

pipeline = Pipeline([
    ("preprocessor", preprocessor),
    ("model", model)
])

print("\nTraining XGBoost model...")

pipeline.fit(X_train, y_train)

print("Evaluating model...")

predictions = pipeline.predict(X_test)

mae = mean_absolute_error(y_test, predictions)
rmse = np.sqrt(mean_squared_error(y_test, predictions))
r2 = r2_score(y_test, predictions)

baseline_mae = mean_absolute_error(
    y_test, X_test["lag_1"]
)

moving_avg_mae = mean_absolute_error(
    y_test, X_test["rolling_7_mean"]
)

moving_avg_rmse = np.sqrt(
    mean_squared_error(y_test, X_test["rolling_7_mean"])
)

print("\n========== MODEL RESULTS ==========")
print(f"MAE: {mae:.2f}")
print(f"RMSE: {rmse:.2f}")
print(f"R2 Score: {r2:.4f}")
print(f"Previous-price baseline MAE: {baseline_mae:.2f}")
print(f"7-observation moving average MAE: {moving_avg_mae:.2f}")
print(f"7-observation moving average RMSE: {moving_avg_rmse:.2f}")

os.makedirs("models", exist_ok=True)

joblib.dump({
    "pipeline": pipeline,
    "group_columns": GROUP_COLS,
    "categorical_columns": CAT_COLS,
    "numeric_columns": NUM_COLS,
    "split_date": str(split_date),
    "test_mae": float(mae),
    "test_rmse": float(rmse),
    "test_r2": float(r2)
}, MODEL_PATH)

print("\nModel saved successfully!")
print("Location:", MODEL_PATH)
