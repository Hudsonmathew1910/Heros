---
name: clean-check
description: Data quality check: missing values, duplicates, wrong types, odd values, with fixes
files: table
---

# Clean check

Find what would make an analysis of this file wrong, before anyone relies on it.

## Code
Check every column: missing values; exact duplicate rows and duplicates on ID-like columns; numbers stored as text;
dates stored as text; values outside a sensible range (negative prices, ratings above 5, percentages above 100);
the same category written differently ("Delhi", "delhi ", "DELHI"). Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
- A table of problems, worst first: column, problem, how many rows (count and %), an example value.
- For each problem the fix in one line, and what goes wrong without it ("averages of price are impossible while it is text").
- End with **Safe to use as is** and **Fix first**: the columns in each group.
- Never change or remove data yourself; only report.
