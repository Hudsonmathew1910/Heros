---
name: overview
description: First look at the data: size, columns, quality and the 3 things worth knowing
files: table
---

# Overview

Give someone who has never seen this file a clear picture in one answer.

## Code
Compute in one `result` dictionary: number of rows and columns; for every column its type, missing values (count
and %), number of distinct values; for numeric columns min, median, mean and max; for text columns with few distinct
values the 5 most common; duplicated rows. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
1. One sentence: what the file is about (from the column names and values), how many rows.
2. A table of the columns: name, type, missing %, example or range.
3. **Worth knowing**: exactly 3 findings with numbers (the biggest category, a skewed column, a quality problem).
4. **Good next questions**: 3 questions this data can answer, each naming the columns it would use.
