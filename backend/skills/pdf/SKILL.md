---
name: pdf
description: Makes a PDF file: a finished report, handout, certificate text, invoice or guide to share or print
---

# PDF

For a finished document that people read or print and do not edit. If the user wants to change it later, mention that
Heros can make it as a Word file too.

## Content format

Markdown, with these parts:
- `# Title` once, on the first line. `## Section` and `### Subsection` below it.
- Paragraphs with an empty line between them, `**bold**`, `*italic*`, `[link](https://...)`.
- `- point` and `1. step` for lists; two spaces in front for a deeper level.
- Tables with `| A | B |` and a `|---|---|` line, at most 6 columns so that they fit the page.
- `> quote`, ``` for code, `[page break]` on its own line to start a new page.

## Quality

- The first lines tell the reader what this is and why it matters.
- An invoice has: seller, buyer, number, date, a table with each item, quantity, price and amount, then the total and
  how to pay. Calculate every amount twice.
- A guide has numbered steps, each with one action and what the reader should then see.
- Short sections. A page full of plain text is hard to read.
- A handout or cheat sheet: the most used things first, in tables or short lists, so it fits one or two pages.
- A certificate: the title, the name, what it is for, the date and who gives it. Nothing else.
- A report: the result first, then the evidence. Figures in tables, with units and the date they are from.
- Dates, amounts and names written the same way everywhere. Check every sum.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="Guide.pdf">
the content
</heros-file>

- Give it a short, clear name that ends in .pdf.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
