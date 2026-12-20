---
name: correlation
description: Which numeric columns move together, how strongly, and what that does not prove
files: table
---

# Correlation

## Code
Convert numeric-looking text columns first. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted. Compute the correlation matrix of the numeric columns (Pearson; also
Spearman when the user asks for "relationship" in general and the data is skewed). List the pairs with |r| ≥ 0.3,
strongest first, with the number of rows used. Leave out ID-like columns.
When the user names one target column, rank the other columns by their correlation with it.

## Answer
1. The strongest relationships in words ("Higher discount goes with a lower rating, r = -0.42, moderate").
   Strength: under 0.3 weak, 0.3-0.6 moderate, above 0.6 strong.
2. A table of the pairs.
3. Always say: a correlation is not a cause; name a third factor that could explain a strong pair when the columns suggest one.
