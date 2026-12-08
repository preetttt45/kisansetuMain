
import joblib
import duckdb
import numpy as np
import pandas as pd

MODEL_PATH = "models/haryana_crop_price_model.joblib"
DATA_PATH = "dataset/processed/haryana_price_training.parquet"

artifact = joblib.load(MODEL_PATH)

pipeline = artifact["pipeline"]
CAT_COLS = artifact["categorical_columns"]
NUM_COLS = artifact["numeric_columns"]


def get_crop_options():
    con = duckdb.connect()

    crops = con.execute(f"""
        SELECT DISTINCT Commodity
        FROM read_parquet('{DATA_PATH}')
        ORDER BY Commodity
    """).fetchdf()["Commodity"].tolist()

    con.close()
    return crops


def get_filter_options(commodity, district=None, market=None):
    con = duckdb.connect()

    query = f"""
        SELECT DISTINCT District, Market, Variety, Grade
        FROM read_parquet('{DATA_PATH}')
        WHERE Commodity = ?
    """
    params = [commodity]

    if district:
        query += " AND District = ?"
        params.append(district)

    if market:
        query += " AND Market = ?"
        params.append(market)

    query += " ORDER BY District, Market, Variety, Grade"

    result = con.execute(query, params).fetchdf()
    con.close()

    return result


def get_prediction(
    commodity,
    district,
    market,
    variety,
    grade,
    prediction_date
):
    target_date = pd.to_datetime(prediction_date)

    con = duckdb.connect()

    # Exact combination's historical prices
    history = con.execute(f"""
        SELECT
            CAST(Arrival_Date AS DATE) AS Arrival_Date,
            Modal_Price
        FROM read_parquet('{DATA_PATH}')
        WHERE Commodity = ?
          AND District = ?
          AND Market = ?
          AND Variety = ?
          AND Grade = ?
          AND Arrival_Date < ?
        ORDER BY Arrival_Date
    """, [
        commodity, district, market, variety, grade, target_date
    ]).fetchdf()

    if history.empty:
        con.close()
        raise ValueError(
            "No historical price records found for this selection."
        )

    prices = history["Modal_Price"].astype(float).to_numpy()

    # Exact combination features
    lag_1 = prices[-1]
    lag_7 = prices[-7] if len(prices) >= 7 else np.nan
    lag_30 = prices[-30] if len(prices) >= 30 else np.nan

    rolling_7 = prices[-7:].mean()
    rolling_30 = prices[-30:].mean()

    rolling_7_min = prices[-7:].min()
    rolling_7_max = prices[-7:].max()

    price_change_7 = (
        ((lag_1 - lag_7) / lag_7) * 100
        if not np.isnan(lag_7) and lag_7 != 0
        else np.nan
    )

    # Crop-level daily historical trend
    crop_daily = con.execute(f"""
        SELECT
            CAST(Arrival_Date AS DATE) AS Arrival_Date,
            AVG(Modal_Price) AS Modal_Price
        FROM read_parquet('{DATA_PATH}')
        WHERE Commodity = ?
          AND Arrival_Date < ?
        GROUP BY Arrival_Date
        ORDER BY Arrival_Date
    """, [commodity, target_date]).fetchdf()

    crop_prices = crop_daily["Modal_Price"].to_numpy()

    # Market-level daily historical trend
    market_daily = con.execute(f"""
        SELECT
            CAST(Arrival_Date AS DATE) AS Arrival_Date,
            AVG(Modal_Price) AS Modal_Price
        FROM read_parquet('{DATA_PATH}')
        WHERE Commodity = ?
          AND Market = ?
          AND Arrival_Date < ?
        GROUP BY Arrival_Date
        ORDER BY Arrival_Date
    """, [commodity, market, target_date]).fetchdf()

    con.close()

    if len(crop_prices) == 0 or len(market_daily) == 0:
        raise ValueError("Insufficient crop or market history.")

    market_prices = market_daily["Modal_Price"].to_numpy()

    # Calendar features
    month = target_date.month

    features = {
        "Commodity": commodity,
        "District": district,
        "Market": market,
        "Variety": variety,
        "Grade": grade,

        "year": target_date.year,
        "month": month,
        "day": target_date.day,
        "day_of_year": target_date.dayofyear,

        "month_sin": np.sin(2 * np.pi * month / 12),
        "month_cos": np.cos(2 * np.pi * month / 12),

        "lag_1": lag_1,
        "lag_7": lag_7,
        "lag_30": lag_30,

        "rolling_7_mean": rolling_7,
        "rolling_30_mean": rolling_30,
        "rolling_7_min": rolling_7_min,
        "rolling_7_max": rolling_7_max,

        "price_change_7_pct": price_change_7,

        "crop_rolling_7_mean": crop_prices[-7:].mean(),
        "crop_rolling_30_mean": crop_prices[-30:].mean(),

        "market_rolling_7_mean": market_prices[-7:].mean(),
        "market_rolling_30_mean": market_prices[-30:].mean()
    }

    input_df = pd.DataFrame([features])
    input_df = input_df[CAT_COLS + NUM_COLS]

    predicted_price = float(pipeline.predict(input_df)[0])

    return {
        "predicted_price": round(max(0, predicted_price), 2),
        "previous_price": round(float(lag_1), 2),
        "prediction_date": target_date.strftime("%d-%m-%Y")
    }

def get_latest_data_date():
    con = duckdb.connect()

    latest_date = con.execute(f"""
        SELECT MAX(Arrival_Date)
        FROM read_parquet('{DATA_PATH}')
    """).fetchone()[0]

    con.close()

    return pd.to_datetime(latest_date).date()






