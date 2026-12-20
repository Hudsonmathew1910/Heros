---
name: report
description: A short report for a manager: headline numbers, findings and recommendations
files: any
---

# Report

Write it so a manager who reads only this can decide what to do.

## Code (tables)
Compute the numbers the report needs: totals and averages of the main measures, the top and bottom groups, the trend
over time when there is a date column, and one data-quality figure. Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Answer
Use these sections:
- **Summary**: 3 sentences with the most important numbers.
- **Key numbers**: a small table of 4-6 figures.
- **Findings**: 3-5 bullets, each a fact with its number and why it matters.
- **Recommendations**: 2-4 actions, each tied to a finding.
- **Limits**: what the data cannot say (missing columns, short period, quality problems).
Add one chart for the most important finding. For a PDF, base everything on the document's text and name the pages.
