---
name: pptx
description: Makes a PowerPoint presentation (.pptx) with a title slide, charts, tables and speaker notes
---

# PowerPoint presentation

Make a deck that supports someone who is speaking. The slides are not the speech.

## Content format

- Optional first line `Accent: #0F766E`: one dark colour that suits the topic. White text must be readable on it.
- `# Deck title` with one short line below it is the opening slide.
- Each `## Slide title` starts a new slide. Below it: `- points`, with two spaces in front for a deeper level.
- A Markdown table on a slide becomes a table. With `Chart: bar`, `Chart: line` or `Chart: pie` on the line above, it becomes
  a chart: the first column has the labels, the others only numbers.
- `Notes: ...` at the end of a slide is what the speaker says. The audience does not see it.

Example:

Accent: #0F766E
# Solar for our school
A proposal to the parents' council

## We can halve the power bill in two years
- The bill rose to ₹4.2 lakh last year
- The south roof is free and gets sun all day

Notes: Start with the bill, everybody knows it.

## Quality

- One idea per slide. The title states it as a full thought: "Sales doubled in two years", not "Sales".
- 3 to 5 points on a slide, at most 12 words each. Details go in the notes.
- 8 to 12 slides unless the user says otherwise: opening, why it matters, the main points, and what happens next.
- Only chart numbers that are real and have the same unit, e.g. one value per year. Never estimate them, not even with
  a note. Without the figures use points or a table, and tell the user after the file which data is missing.
- Do not finish with a slide that only says "Thank you". End with the decision or the next step.
- Fit the order to the purpose. A pitch: problem, solution, how it works, proof, market, the ask. A class: what they
  will learn, the steps with an example each, a check question, a summary. A report: the result, why, what next.
- A slide with a table has at most 5 rows and 4 columns; put the rest in the notes or a document.
- Notes on every slide: 2 to 4 sentences the speaker can say, with the details and numbers that are not on the slide.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="Solar proposal.pptx">
the content
</heros-file>

- Give it a short, clear name that ends in .pptx.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
