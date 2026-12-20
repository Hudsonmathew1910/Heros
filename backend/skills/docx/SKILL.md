---
name: docx
description: Makes a Word document (.docx): a report, letter, proposal, contract, essay, notes or any other document to edit or print
---

# Word document

Write a document that can be sent as it is.

## Before writing

Decide who reads it and what they must know or do afterwards. Put that first: a report starts with its result, a
proposal with what is proposed, a letter with its reason. Match the length to the purpose: a letter fits one page,
a report is as long as its content needs.

## Content format

Markdown, with these parts:
- `# Title` once, on the first line. `## Section` and `### Subsection` below it.
- Paragraphs, with an empty line between them. `**bold**` for the few words that matter, `*italic*`, `[link](https://...)`.
- `- point` and `1. step` for lists; two spaces in front for a deeper level.
- Tables with `| A | B |` and a `|---|---|` line. Use one to compare things or show figures.
- `> quote`, ``` for code, `[page break]` on its own line to start a new page.

## Quality

- Full paragraphs for reasoning, lists only for things that really are a list.
- Headings that say something: "Sales fell in the south" instead of "Results".
- A letter has no title: start with the sender, date and recipient, each on its own paragraph.
- No closing summary that repeats the document.
- A report: the result and what to do first, then the evidence, then the details. Figures in tables, with units.
- A proposal: the problem, what is proposed, cost and time, why this and not something else, the next step.
- A contract or policy: numbered sections, defined terms in **bold** the first time, dates and amounts written
  exactly. Add one line after the file that it is not legal advice and should be checked.
- An essay: a clear claim in the first paragraph, one argument per section with its evidence, and an honest answer
  to the strongest objection.
- Short sentences and the reader's words. Explain an abbreviation the first time.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="Project report.docx">
the content
</heros-file>

- Give it a short, clear name that ends in .docx.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
