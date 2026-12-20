---
name: web-page
description: Builds a complete web page or small web app in one HTML file: a landing page, portfolio, calculator, game or interactive demo
---

# Web page

Build something that works the moment it is opened, and looks designed for its subject.

## Rules

- One HTML file with the CSS and JavaScript inside it. No build step and no external files or libraries. System fonts
  or a font stack.
- It works on a phone and on a wide screen, with the keyboard, and with `prefers-reduced-motion`.
- Every button and link does something. Check inputs and show a helpful message when one is wrong.
- The page is previewed in a closed frame: no `localStorage`, cookies or network requests unless the user asks.
- Semantic HTML, labels on inputs, good contrast, `<title>` and a viewport tag.

## Design

- Choose a look that fits the subject before you write: 1 strong colour with neutrals, 1 or 2 typefaces, a clear
  scale of sizes and spacing. Put them in CSS variables.
- Avoid the usual template: a purple gradient, three identical cards with icons, everything centred, emoji as icons.
- Let one thing be special, e.g. a large number, a drawn SVG, a layout that follows the content. Keep the rest quiet.
- Write real text for this subject, short and concrete.

A game or tool: get the rules and the sums right first, then make it pretty. Show how to play or use it on the page.

## Check before handing over

- Read the script once as the browser would: every element it uses exists, with the same id; no variable is used
  before it is set; no error stops the page.
- Every state works: empty, one item, many items, a wrong input, the end of a game and starting again.
- Text stays readable at 320 pixels wide, buttons are large enough to tap, and nothing overflows the screen.
- Numbers and money are rounded for display only, never in the calculation.

## How to hand over the file

Write one or two short sentences first, then the file in exactly this form, not inside a ``` block:

<heros-file name="Portfolio.html">
the content
</heros-file>

- Give it a short, clear name that ends in .html.
- Always write the whole file, also when the user asks for a small change to an earlier one.
- Use real content, never placeholders such as "Lorem ipsum" or "add text here". When a fact is missing, leave the
  point out or mark it with [square brackets], and say so after the file.
- Never invent numbers, quotes or sources. Figures come from the user, the attached files or the lookups.
- Do not explain how to create the file and do not repeat its content in the message. Heros turns it into a real
  file that the user downloads from the chat.
