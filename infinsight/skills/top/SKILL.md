---
name: top
description: Ranking: the top and bottom items by a measure, with their share of the total
files: table
---

# Top

## Code
Group by the item column the user names (product, category, customer …) and rank by the measure they name. Default
to the 10 highest; also compute the 5 lowest when the user asks for "worst" or "bottom". Give each item its value, its
share of the total (%) and the cumulative share, and the number of rows behind it, so a top item based on 1 row is
visible. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted. Long names: keep the first 60 characters.

## Answer
1. One sentence: who leads and by how much ("The top 3 categories make up 71 % of revenue").
2. A table: rank, item, value, share %, rows.
3. A bar chart of the top items.
4. One line on concentration (do a few items carry most of the total?) and one on any item with too few rows to trust.
