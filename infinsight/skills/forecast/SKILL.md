---
name: forecast
description: Forecast the next periods with a simple trend line, and how far to trust it
files: table
---

# Forecast

## Code
Build a series per period as in a trend (month by default). Fit `LinearRegression` on the period number. Forecast
the next 3 periods (or the number the user asks, at most 12). Compute R² on the history and the average error (mean
absolute error) to show how well the line fits. Need at least 6 periods; with fewer, say so and stop. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
1. The forecast for each coming period, rounded sensibly, with a range of ± the average error.
2. A line chart: history and forecast as two datasets.
3. **How far to trust it**: the R² in plain words (above 0.7 good, 0.4-0.7 rough, below 0.4 weak), and that a straight
   line ignores seasons, promotions and sudden changes.
4. Never present the forecast as certain.
