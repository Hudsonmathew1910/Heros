---
name: trend
description: How a measure changes over time: growth, best and worst periods, with a chart
files: table
---

# Trend

## Code
Find the date column (convert with `pd.to_datetime(..., errors='coerce')`) and the measure the user names; if they
name none, use the main numeric column and say so. Pick the period from the span: days under 2 months, weeks under
6 months, months under 3 years, else quarters or years. Compute the total per period, change versus the previous
period (% ), the best and worst period, and the overall growth from the first to the last full period. Leave out a
period that is only partly in the data and say so. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.
If there is no date column, say so in one sentence and stop; do not invent an order.

## Answer
1. The headline: "Sales grew 34 % from Jan to Jun 2024; May was the best month (₹4.2 L)."
2. A line chart of the measure per period.
3. 2-4 bullets: turning points, seasonality, the largest rise and fall with their numbers.
4. One sentence on what could explain it only if the data shows it; otherwise say what to check.
