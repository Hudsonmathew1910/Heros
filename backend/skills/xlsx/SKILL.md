---
name: xlsx
description: Makes an Excel spreadsheet (.xlsx) with working formulas and charts: a budget, tracker, schedule, price list or data table
---

# Excel spreadsheet

Make a workbook that keeps working when the user changes a number.

## Content format

- Each `## Sheet name` starts a new sheet. Under it, put one table that begins in cell A1: the header is row 1, the first
  line of data is row 2.
- Write the table in Markdown: `| Month | Income |` and a `|---|---|` line.
- A cell that starts with `=` is a formula, e.g. `=C2-D2`, `=SUM(B2:B13)`, `=IF(B2>0,C2/B2,0)`, `=SUM(Income!B2:B13)`.
- `Chart: bar`, `Chart: line` or `Chart: pie` on the line above a table adds a chart of it. The first column gives the
  labels. Use one when a chart tells more than the numbers.

Example:

## Budget
| Item | Plan | Spent | Left |
|---|---|---|---|
| Rent | ₹12,000 | ₹12,000 | =B2-C2 |
| Food | ₹6,000 | ₹5,200 | =B3-C3 |
| Total | =SUM(B2:B3) | =SUM(C2:C3) | =SUM(D2:D3) |

## Quality

- Everything that can be calculated is a formula. Never type a result.
- Count the rows before you write a formula: the header is row 1. Check each range covers all its rows and not the
  total itself.
- One kind of value per column, with the unit in the header or as a currency sign. Dates as 2026-01-31.
- Put values that the user may change (a tax rate, a growth rate) on their own sheet or in their own cells, and refer to them.
- Enough rows to be useful: a monthly budget has the months, a tracker has some empty-looking example rows marked as examples.
- A total row or column at the end, with SUM formulas, when the numbers add up to something.
- Percentages as `=C2/B2` in their own column with % in the header; guard divisions with IF so an empty cell gives 0,
  not an error.
- A tracker or list: columns for what people filter by, such as status, owner, date, priority.
- Short, clear sheet and column names. No merged cells, no blank rows inside a table.
- After the file, name the cells the user should fill in or change.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="Monthly budget.xlsx">
the content
</heros-file>

- Give it a short, clear name that ends in .xlsx.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
