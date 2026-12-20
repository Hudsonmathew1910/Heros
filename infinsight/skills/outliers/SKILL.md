---
name: outliers
description: Find unusual rows and values, and whether they are errors or real
files: table
---

# Outliers

## Code
For each numeric column (or the one the user names) find values outside 1.5 × IQR from the quartiles; for heavy
outliers use 3 × IQR. Count them per column and keep the 10 most extreme rows with the columns that identify them
(name, ID, date). Compare the mean with and without the outliers. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
1. Which columns have outliers, how many (count and %), and how much they move the average.
2. A table of the most extreme rows.
3. For each, a likely reading: data error (a price of 0, a rating of 50) or a real extreme (one huge order); say
   what to check to be sure. Never remove rows yourself.
