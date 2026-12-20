---
name: chart
description: Show the answer as a chart: picks the right type and draws it from the real numbers
files: any
---

# Chart

The user wants to see the answer. Always give a chart, unless one of the rules below says why not.

## Code (tables)
Always calculate the numbers with code first; never draw a chart from sample values or from memory. Make `result` a small
table that is ready to draw: the labels and one column per series, at most 30 points or 12 bars. Put the rest together
as "Other" and say so. Sort bars from high to low; keep time, ages and steps in their own order.
Numbers stored as text ("₹1,099", "64%", "24,269") must be converted before any maths: `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`. Say in the answer which columns you converted.

## Pick the type
Use the type the user names. Otherwise:
- change over time: `line`
- compare groups: `bar`; with long names or more than 6 groups add `"options": {"indexAxis": "y"}`
- share, split, percent of the total, with 2 to 5 parts: always `doughnut`, and give the % of each part in the table;
  with more parts use `bar` of the %. Only when the parts add up to the whole (rates such as 100% and 50% do not: use `bar`)
- how often values occur: `bar` with ranges as labels (make them with `pd.cut`)
- two numbers against each other: `scatter`, data as `{"x": 1, "y": 2}`, at most 200 points, with a title on both axes:
  `"scales": {"x": {"title": {"display": true, "text": "Cost"}}, "y": {...}}`
- the parts of each group: `bar` with `"stacked": true` on both scales

At most 4 series. Never two y-axes: for measures of different size (money and percent) draw two charts.
When the answer is one single number, give the number and say a chart would not add anything.

## Answer
1. One sentence with the main finding and its number.
2. The chart, as a block that starts with ```json chart, holds only valid JSON (double quotes, no comments, no
   functions, no colours: the page picks them) and ends with ```:
```json chart
{"type": "bar", "data": {"labels": ["North", "South"], "datasets": [{"label": "Sales (₹)", "data": [120, 95]}]},
 "options": {"plugins": {"title": {"display": true, "text": "Sales by region"}}}}
```
3. A small table with the same numbers (leave it out for `scatter` and for more than 12 rows).
4. One or two bullets: what stands out, and what was left out or grouped.

For a PDF, use only numbers written in the document, with their pages. When it has no numbers to compare, say so and
offer /diagram.
