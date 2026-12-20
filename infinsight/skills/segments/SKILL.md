---
name: segments
description: Compare groups side by side: counts, averages, medians and the real differences
files: table
---

# Segments

## Code
Group by the column the user names (or the most useful category column with 2-15 values). For each group: rows,
total, mean and median of the measure, and its share of all rows. Compare each group with the overall mean in %.
Use the median as well as the mean when the measure is skewed (mean more than 1.5 × median). Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
1. The headline difference with numbers ("Electronics is rated 4.1 on average, 0.3 above the rest").
2. A table of the groups.
3. A bar chart of the measure per group.
4. Warn about groups with fewer than 30 rows: their averages can change a lot with a few more rows.
5. Differences are not causes: say what else differs between the groups when the data shows it.
